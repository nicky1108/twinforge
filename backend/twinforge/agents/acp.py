"""ACP JSON-RPC over stdio and shared POSIX child process lifetime helpers."""

import asyncio
import base64
import json
import os
import re
import signal
import time
from contextlib import suppress
from dataclasses import asdict, dataclass, field

from twinforge.config import AgentSettings, digest
from twinforge.knowledge.enterprise_context import build_acp_mcp_servers, evaluate_acp_permission
from twinforge.privacy import redact

from .base import WorkerClosedError, decode

PIPE = asyncio.subprocess.PIPE

# A credential can span multiple words or cookie pairs. Keep only the
# diagnostic prefix before the first credential, even after partial redaction.
_DIAGNOSTIC_SECRET = re.compile(
    r"""\[已脱敏\]|\b[\w-]{0,64}(?:authorization|cookie|token|api[_-]?key|password|secret)["']?\s*[:=]"""
    r"|\b[a-z][\w+.-]{0,20}://[^\s/]*@",
    re.IGNORECASE,
)


class ACPMethodUnsupported(RuntimeError):
    pass


def model_config_option(payload):
    return next(
        (
            option
            for option in payload.get("configOptions") or []
            if isinstance(option, dict) and "model" in (option.get("category"), option.get("id"))
        ),
        None,
    )


def declares(capabilities, *keys):
    # ACP capabilities can be advertised by an empty object as well as true.
    return any(capabilities.get(key) is True or isinstance(capabilities.get(key), dict) for key in keys)


async def finish(coro):
    """Do not let request cancellation interrupt cleanup or leave a detached task."""
    task = asyncio.ensure_future(coro)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


async def spawn(argv, cwd, env, *, stdin=PIPE, stderr=PIPE, factory=None, private_files=False):
    create = factory or asyncio.create_subprocess_exec
    task = asyncio.create_task(
        create(
            *argv,
            cwd=cwd,
            env=env,
            stdin=stdin,
            stdout=PIPE,
            stderr=stderr,
            start_new_session=True,
            limit=2**20,
            **({"umask": 0o077} if private_files else {}),
        )
    )
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        proc = await task
        await stop_process(proc, graceful=False)
        raise


async def drain(reader, tail=None):
    while chunk := await reader.read(8192):
        if tail is not None:
            tail.extend(chunk)
            del tail[:-8192]


async def stop_process(proc, *, graceful=True, read_stderr=True):
    if proc is None:
        return

    async def reap():
        # Drain unread stdout even on a line-limit violation. The stderr reader may
        # still be collecting diagnostics in a separate task.
        readers = [
            asyncio.create_task(drain(s))
            for s in (proc.stdout, proc.stderr if read_stderr else None)
            if s and not s.at_eof()
        ]
        try:
            if proc.stdin:
                proc.stdin.close()
                if graceful and proc.returncode is None:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(proc.wait(), 1)
            try:
                # Descendants can survive their parent and keep its pipes open.
                os.killpg(proc.pid, signal.SIGTERM)
                async with asyncio.timeout(2):
                    await proc.wait()
                    while True:
                        os.killpg(proc.pid, 0)
                        await asyncio.sleep(0.03)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await proc.wait()
        finally:
            for t in readers:
                t.cancel()
            await asyncio.gather(*readers, return_exceptions=True)

    await finish(reap())


def sanitize(text, env):
    for key, value in env.items():
        if value and key not in {
            "PATH",
            "LANG",
            "LC_ALL",
            "TZ",
            "TMPDIR",
            "TEMP",
            "TMP",
            "XDG_RUNTIME_DIR",
            "USER",
            "LOGNAME",
            "NO_PROXY",
            "no_proxy",
            "DWS_CONFIG_DIR",
            "LARK_CLI_CONFIG_DIR",
            "HOME",
            "XDG_CONFIG_HOME",
            "CODEX_HOME",
            "HERMES_HOME",
            "CLAUDE_CONFIG_DIR",
        }:
            text = text.replace(value, "[已脱敏]")
    return redact(text)


def diagnostic_message(message, env):
    """Keep a single redacted line without any appended JSON or traceback."""
    if not isinstance(message, str):
        return ""
    text = sanitize(message, env)
    if credential := _DIAGNOSTIC_SECRET.search(text):
        text = text[: credential.start()] + "[已脱敏]"
    return re.split(r'[\r\n{]|\[\s*["\[]', text, maxsplit=1)[0].strip()[:300]


def _metadata(value, env):
    if isinstance(value, dict):
        return {
            sanitize(k, env): _metadata(v, env)
            for k, v in value.items()
            if k.lower() not in {"token", "password", "secret", "apikey", "api_key", "access_token"}
        }
    if isinstance(value, list):
        return [_metadata(v, env) for v in value]
    return sanitize(value, env) if isinstance(value, str) else value


@dataclass
class ACPHandshakeResult:
    ok: bool = False
    protocol_version: int | None = None
    agent_info: dict = field(default_factory=dict)
    agent_capabilities: dict = field(default_factory=dict)
    auth_methods: list = field(default_factory=list)
    latency_ms: int = 0
    error: str = ""
    stderr_tail: str = ""

    def info(self):
        if not self.ok:
            return {"error": self.error}
        return {
            key: value
            for key, value in asdict(self).items()
            if key not in ("ok", "error", "stderr_tail")
        }


class ACPClient:
    def __init__(
        self,
        argv,
        cwd,
        env,
        settings=None,
        *,
        name="",
        process_factory=None,
        on_worker_failure=None,
        mcp_policy_provider=None,
    ):
        self.argv, self.cwd, self.env = argv, cwd, env
        self.settings = settings or AgentSettings()
        self.name = name
        self.factory = process_factory
        self.on_worker_failure = on_worker_failure
        self.mcp_policy_provider = mcp_policy_provider
        self._reset_mcp_turn()
        self.worker = None
        self.lock = asyncio.Lock()
        self.tail = bytearray()
        self.stderr_task = None
        self.sequence = 0
        self.session = self.session_id = None
        self.turns = 0
        self.capabilities = {}
        self.initial_models = {}
        self.session_models = {}

    @property
    def pid(self):
        return self.worker.pid if self.worker else None

    async def wait_exit(self):
        return await self.worker.wait()

    async def close(self):
        proc, self.worker = self.worker, None
        if proc:
            await stop_process(proc, read_stderr=False)
            await self.stderr_task

    async def start(self, timeout=8.0):
        start = time.monotonic()
        self.worker = await spawn(self.argv, self.cwd, self.env, factory=self.factory)
        self.stderr_task = asyncio.create_task(drain(self.worker.stderr, self.tail))
        try:
            async with asyncio.timeout(timeout):
                data = await self._call(
                    "initialize",
                    {
                        "protocolVersion": 1,
                        "clientCapabilities": {},
                        "clientInfo": {"name": "twinforge", "version": "0.1.0"},
                    },
                )
            if not any(k in data for k in ("protocolVersion", "agentCapabilities", "agentInfo")):
                raise RuntimeError("ACP initialize 缺少协议信息")
            data = _metadata(data, self.env)
            self.capabilities = data.get("agentCapabilities") or {}
            self.initial_models = {
                k: data[k]
                for k in ("models", "availableModels", "currentModelId", "configOptions")
                if k in data
            }
            return ACPHandshakeResult(
                ok=True,
                protocol_version=data.get("protocolVersion"),
                agent_info=data.get("agentInfo") or {},
                agent_capabilities=self.capabilities,
                auth_methods=data.get("authMethods") or [],
                latency_ms=int((time.monotonic() - start) * 1000),
            )
        except BaseException:
            await self.close()
            raise

    async def _write(self, **frame):
        writer = self.worker.stdin
        writer.write((json.dumps({"jsonrpc": "2.0", **frame}, ensure_ascii=False) + "\n").encode())
        await writer.drain()

    async def _call(self, method, params, chunks=None):
        self.sequence += 1
        await self._write(id=self.sequence, method=method, params=params)
        return await self._response(self.sequence, chunks)

    def _reset_mcp_turn(self):
        self._private_prompt = False
        self._turn_mcp_policy = None
        self._turn_mcp_calls = self._turn_mcp_denied = 0
        self._turn_mcp_servers = set()

    def _permission(self, params, prompting):
        policy = self._turn_mcp_policy if prompting else None
        if (self.mcp_policy_provider and policy != self.mcp_policy_provider()) or (
            isinstance(params, dict) and params.get("sessionId", self.session_id) != self.session_id
        ):
            policy = None
        outcome, granted = evaluate_acp_permission(params, policy, self._turn_mcp_calls)
        if granted:
            self._turn_mcp_calls += 1
            self._turn_mcp_servers.add(granted)
        elif prompting:
            self._turn_mcp_denied += 1
        return outcome

    async def _response(self, expected, chunks=None):
        banners = 0
        size = 0
        while line := await self.worker.stdout.readline():
            try:
                frame = json.loads(line)
            except ValueError:
                banners += 1
                if banners > 64:
                    raise RuntimeError("ACP 非协议输出过多") from None
                continue
            if not isinstance(frame, dict) or frame.get("jsonrpc", "2.0") != "2.0":
                continue
            if method := frame.get("method"):
                if "id" in frame:
                    if method == "session/request_permission":
                        outcome = self._permission(frame.get("params"), chunks is not None)
                        await self._write(id=frame["id"], result=outcome)
                    else:
                        await self._write(
                            id=frame["id"],
                            error={"code": -32601, "message": "Method not supported by TwinForge host"},
                        )
                elif method == "session/update" and chunks is not None:
                    params = frame.get("params", {})
                    if params.get("sessionId", self.session_id) != self.session_id:
                        continue
                    update = params.get("update", {})
                    if (update.get("sessionUpdate") or update.get("type")) == "agent_message_chunk":
                        text = update.get("content", {}).get("text", "")
                        size += len(text)
                        if size > 2**20:
                            raise RuntimeError("ACP 回复过长")
                        chunks.append(text)
                continue
            if frame.get("id", 1 if expected == 1 else None) != expected:
                continue
            if "error" in frame:
                error = frame["error"]
                if not isinstance(error, dict):
                    raise RuntimeError("ACP 错误响应格式异常")
                if error.get("code") == -32601:
                    raise ACPMethodUnsupported("ACP 不支持该方法")
                if chunks is not None and self._private_prompt:
                    # A provider can echo document text or links in a plain-text error.
                    raise RuntimeError("ACP 代回请求失败，请检查底座与检索权限")
                detail = diagnostic_message(error.get("message"), self.env)
                raise RuntimeError("ACP 请求失败 · " + (detail or "协议错误"))
            if isinstance(frame.get("result"), dict):
                return frame["result"]
            raise RuntimeError("ACP 响应格式错误")
        raise BrokenPipeError("ACP 进程退出")

    async def new_session(self, mcp_servers=None):
        result = await self._call(
            "session/new", {"cwd": str(self.cwd), "mcpServers": mcp_servers or []}
        )
        self.session_models = _metadata(
            {
                k: result[k]
                for k in (
                    "models",
                    "availableModels",
                    "currentModelId",
                    "configOptions",
                    "agentCapabilities",
                    "sessionCapabilities",
                )
                if k in result
            },
            self.env,
        )
        return result.get("sessionId")

    async def list_models(self):
        return _metadata(await self._call("models/list", {}), self.env)

    async def _set_model(self, model):
        caps = (
            self.capabilities,
            self.capabilities.get("sessionCapabilities") or {},
            self.session_models.get("sessionCapabilities") or {},
        )
        option = next(
            (
                opt
                for data in (self.session_models, self.initial_models, self.capabilities)
                if (opt := model_config_option(data))
            ),
            None,
        )
        params = {"sessionId": self.session_id}
        with suppress(ACPMethodUnsupported):
            if option or any(
                declares(c, "setConfigOption", "set_config_option", "session/set_config_option")
                for c in caps
            ):
                await self._call(
                    "session/set_config_option",
                    {**params, "configId": (option or {}).get("id") or "model", "value": model},
                )
            elif any(declares(c, "setModel", "set_model", "session/set_model") for c in caps):
                await self._call("session/set_model", {**params, "modelId": model})

    async def _session(self, key, mcp_servers):
        if self.session_id and self.session == key and self.turns < self.settings.max_turns:
            return
        if self.session_id and self.capabilities.get("sessionCapabilities", {}).get("close"):
            await self._call("session/close", {"sessionId": self.session_id})
        self.session = None
        self.session_id = None
        self.session_id = await self.new_session(mcp_servers)
        if not self.session_id:
            raise RuntimeError("ACP 未返回会话 ID")
        if key[1]:
            await self._set_model(key[1])
        self.session = key
        self.turns = 0

    async def _cancel(self):
        try:
            async with asyncio.timeout(2):
                await self._write(method="session/cancel", params={"sessionId": self.session_id})
                await self._response(self.sequence)
        except (OSError, TimeoutError, RuntimeError, ValueError, TypeError, AttributeError, KeyError):
            await self.close()
        self.session = None

    @property
    def supports_image_prompt(self):
        prompts = self.capabilities.get("promptCapabilities")
        return isinstance(prompts, dict) and declares(prompts, "image")

    async def _prompt(self, request, model, chunks):
        params = {"sessionId": self.session_id, **({"model": model} if model else {})}
        if request.has_images and request.images and self.supports_image_prompt:
            try:
                images = [
                    {
                        "type": "image",
                        "data": base64.b64encode(img.read()).decode("ascii"),
                        "mimeType": img.mime_type,
                    }
                    for img in request.images
                ]
            except (OSError, ValueError):
                images = []
            if images:
                prompt = [
                    {"type": "text", "text": request.prompt(image_delivery="acp_inline")},
                    *images,
                ]
                try:
                    result = await self._call("session/prompt", {**params, "prompt": prompt}, chunks)
                    return result, "acp_inline"
                except RuntimeError as exc:
                    if (
                        chunks
                        or isinstance(exc, WorkerClosedError)
                        or self.worker.returncode is not None
                    ):
                        raise
                    # One text-only retry on rejection. Preserve the same MCP turn budget.
        prompt = [{"type": "text", "text": request.prompt(image_delivery="unavailable")}]
        return await self._call("session/prompt", {**params, "prompt": prompt}, chunks), "degraded"

    async def generate(self, request):
        model = request.effective_model(self.settings.model)
        async with self.lock:
            if self.worker is None or self.worker.returncode is not None:
                raise WorkerClosedError("ACP 托管进程已关闭")
            if self.mcp_policy_provider:
                request = request.restrict_mcp(self.mcp_policy_provider())
            policy = request.effective_mcp_policy
            mcp_key = digest(policy.model_dump_json()) if policy else ""
            servers = build_acp_mcp_servers(policy)
            chunks = []
            prompting = False
            try:
                async with asyncio.timeout(self.settings.timeout_sec):
                    try:
                        await self._session((request.session, model, mcp_key), servers)
                    except RuntimeError:
                        if not servers:
                            raise
                        # A server rejected at session creation must not prevent a tool-free reply.
                        policy = None
                        request = request.restrict_mcp(None)
                        await self._session((request.session, model, ""), [])
                    self._turn_mcp_policy = policy
                    self._private_prompt = (
                        request.has_images
                        or policy is not None
                        or any(block.get("layer") == "live_kb" for block in request.context_blocks)
                    )
                    prompting = True
                    response, delivery = await self._prompt(request, model, chunks)
                    stats = {
                        "mcp_calls_allowed": self._turn_mcp_calls,
                        "mcp_calls_denied": self._turn_mcp_denied,
                        "mcp_servers_used": sorted(self._turn_mcp_servers),
                    }
            except (TimeoutError, asyncio.CancelledError) as exc:
                if prompting:
                    await finish(self._cancel())
                else:
                    await self.close()
                if isinstance(exc, TimeoutError) and self.worker is None and self.on_worker_failure:
                    self.on_worker_failure(exc)
                raise
            finally:
                self._reset_mcp_turn()
            if response.get("stopReason", "end_turn") != "end_turn":
                raise RuntimeError("ACP 轮次未正常结束")
            self.turns += 1
            text = "".join(chunks).strip().removeprefix("```json").removesuffix("```").strip()
            result = decode(text)
            if not result:
                raise ValueError("缺少结构化结果")
            result.record_model(request, self.name, "acp", model)
            result.record_images(request, delivery)
            result.diagnostics.update(stats)
            return result


async def probe_acp_initialize(argv, cwd, env, timeout=5.0, process_factory=None, *, on_ready=None):
    client = ACPClient(argv, cwd, env, process_factory=process_factory)
    try:
        handshake = await client.start(timeout)
    except (
        OSError,
        TimeoutError,
        RuntimeError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
    ) as exc:
        reason = (
            "ACP 握手超时"
            if isinstance(exc, TimeoutError)
            else str(exc)
            if isinstance(exc, RuntimeError)
            else "ACP 握手失败"
        )
        return ACPHandshakeResult(
            error=sanitize(reason, env)[:400],
            stderr_tail=sanitize(client.tail.decode(errors="replace"), env)[-8192:],
        )
    else:
        if on_ready:
            await on_ready(client)
        return handshake
    finally:
        await client.close()
