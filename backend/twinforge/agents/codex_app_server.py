"""One private Codex stdio process per turn. Never forward child output as diagnostics."""

import asyncio
import json
import os
import re
import time
import tomllib
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from twinforge import __version__
from twinforge.config import validate_model_id
from twinforge.connectors.images import EXTENSIONS, ImageError, write_private

from .acp import finish, spawn, stop_process
from .base import decode
from .probe import TEMPLATES

_DISABLED = (
    "apps",
    "plugins",
    "hooks",
    "multi_agent",
    "multi_agent_v2",
    "shell_tool",
    "unified_exec",
    "image_generation",
    "computer_use",
    "browser_use",
    "in_app_browser",
    "memories",
    "shell_snapshot",
    "unbounded_connection_retries",
    "mcp_connection_sharing",
    "external_agent_memory_import",
)


def _clean_env(tmp_dir, binary_path, env_passthrough):
    home = Path.home().resolve()
    paths = ["/usr/bin", "/bin", "/opt/homebrew/bin", "/usr/local/bin", str(Path(binary_path).parent)]
    return {
        **{key: os.environ[key] for key in ("SSL_CERT_FILE", *env_passthrough) if os.environ.get(key)},
        "HOME": str(home),
        "CODEX_HOME": os.getenv("CODEX_HOME") or str(home / ".codex"),
        "PATH": os.pathsep.join(dict.fromkeys(paths)),
        "LANG": os.getenv("LANG") or "en_US.UTF-8",
        "LC_ALL": os.getenv("LC_ALL") or "en_US.UTF-8",
        "TMPDIR": str(tmp_dir),
    }


def _mcp_names(home):
    path = Path(home) / "config.toml"
    try:
        if not path.is_file():
            return []
        with path.open("rb") as stream:
            data = stream.read(262145)
        if len(data) > 262144:
            raise RuntimeError("Codex 配置过大，无法确认工具隔离")
        servers = tomllib.loads(data.decode()).get("mcp_servers", {})
    except (FileNotFoundError, ValueError):
        return []
    if not isinstance(servers, dict) or any(
        not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", key) for key in servers
    ):
        raise RuntimeError("无法安全禁用 Codex 全局工具")
    return list(servers)


def _command(binary, tmp, env, effort, images, extra):
    args = [binary, *TEMPLATES["codex"]["app_server_command"], "--log-dir", str(tmp)]
    overrides = {
        "approval_policy": "never",
        "sandbox_mode": "read-only",
        "web_search": "disabled",
        "history.persistence": "none",
        "notify": [],
        "analytics.enabled": False,
        "sqlite_home": str(tmp),
    }
    if effort:
        overrides["model_reasoning_effort"] = effort
    for name in _mcp_names(env["CODEX_HOME"]):
        overrides[f"mcp_servers.{name}.enabled"] = False
    for key, value in overrides.items():
        args.extend(("-c", f"{key}={json.dumps(value)}"))
    for feature in _DISABLED + (() if images else ("view_image",)):
        args.extend(("--disable", feature))
    return [*args, "--enable", "skip_host_skill_discovery", *extra]


class _RequestError(RuntimeError):
    """A rejected request, distinct from malformed frames or isolation violations."""


class _Session:
    def __init__(self, proc, model, effort):
        self.proc, self.model, self.effort = proc, model, effort
        self.seq = 0
        self.latest = self.final = ""
        self.thread_id = self.turn_id = None
        self.completed = False

    async def send(self, frame):
        self.proc.stdin.write(json.dumps(frame, ensure_ascii=False).encode() + b"\n")
        await self.proc.stdin.drain()

    def check_settings(self, settings):
        if self.model and settings.get("model", self.model) != self.model:
            raise RuntimeError("Codex 返回的模型不匹配")
        if self.effort and settings.get("reasoningEffort", self.effort) != self.effort:
            raise RuntimeError("Codex 返回的思考档位不匹配")

    async def receive(self):
        line = await self.proc.stdout.readline()
        if not line:
            raise RuntimeError("Codex 会话意外结束")
        try:
            frame = json.loads(line)
        except ValueError:
            raise RuntimeError("Codex 协议格式错误") from None
        if not isinstance(frame, dict):
            raise TypeError("Codex 协议格式错误")
        method = frame.get("method")
        if not method:
            return frame
        if frame.get("id") is not None:
            await self.send(
                {
                    "id": frame["id"],
                    "error": {"code": -32601, "message": "只读会话禁止调用工具或请求审批"},
                }
            )
            return
        params = frame.get("params") or {}
        if not isinstance(params, dict):
            raise TypeError("Codex 通知格式错误")
        if self.thread_id and params.get("threadId", self.thread_id) != self.thread_id:
            return
        if self.turn_id and params.get("turnId", self.turn_id) != self.turn_id:
            return
        if method == "model/rerouted" and self.model:
            raise RuntimeError("Codex 拒绝模型重定向")
        if method == "thread/settings/updated":
            self.check_settings(params.get("settings", params))
        if not self.turn_id and method in ("item/completed", "turn/completed"):
            raise RuntimeError("Codex 在确认轮次前返回了生成结果")
        if method == "item/completed":
            item = params.get("item", {})
            if item.get("type") == "agentMessage" and isinstance(item.get("text"), str):
                self.latest = item["text"]
                if item.get("phase") == "final_answer":
                    self.final = self.latest
        if method == "turn/completed":
            turn = params.get("turn", {})
            if self.turn_id and turn.get("id", self.turn_id) != self.turn_id:
                return
            if turn.get("status") != "completed":
                raise RuntimeError("Codex 未成功完成本轮生成")
            self.completed = True
        if method == "error" and not params.get("willRetry"):
            raise RuntimeError("Codex 服务返回错误")

    async def request(self, method, params):
        self.seq += 1
        await self.send({"id": self.seq, "method": method, "params": params})
        while True:
            frame = await self.receive()
            if frame is None:
                continue
            if frame.get("id") != self.seq:
                raise RuntimeError("Codex 响应编号不匹配")
            if frame.get("error") is not None:
                raise _RequestError(f"Codex 拒绝 {method} 请求")
            if not isinstance(frame.get("result"), dict):
                raise TypeError("Codex 响应格式错误")
            return frame["result"]

    async def initialize(self):
        result = await self.request(
            "initialize",
            {
                "clientInfo": {"name": "twinforge", "version": __version__},
                "capabilities": {"experimentalApi": True},
            },
        )
        await self.send({"method": "initialized", "params": {}})
        # The full user agent can contain local identifiers. Only expose its version.
        version = re.search(r"\b\d{1,6}\.\d{1,6}\.\d{1,6}\b", str(result.get("userAgent", "")))
        self.server_version = version[0] if version else ""

    async def thread(self, cwd):
        params = {
            "ephemeral": True,
            "isolatedDynamicTools": True,
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "cwd": str(cwd),
            "dynamicTools": [],
            "environments": [],
            "allowProviderModelFallback": False,
            "baseInstructions": "严格按本轮输入格式作答。禁止调用工具、读写文件、执行命令或联网。",
        }
        if self.model:
            params["model"] = self.model
        result = await self.request("thread/start", params)
        sandbox = result.get("sandbox")
        if isinstance(sandbox, dict):
            if sandbox.get("networkAccess", False) is not False:
                raise RuntimeError("Codex 沙箱未禁用网络")
            sandbox = sandbox.get("type")
        if (
            sandbox not in ("readOnly", "read-only")
            or result.get("approvalPolicy") != "never"
            or result.get("networkAccess")
            or result.get("isolatedDynamicTools", True) is not True
            or result.get("instructionSources")
            or result.get("ephemeral", True) is not True
        ):
            raise RuntimeError("Codex 未确认只读隔离")
        self.check_settings(result)
        actual = result.get("model", "")
        if self.model and actual != self.model:
            raise RuntimeError("Codex 未确认指定模型")
        self.thread_id = result.get("thread", {}).get("id")
        if not self.thread_id:
            raise RuntimeError("Codex 未创建会话")
        if isinstance(actual, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/@+-]{0,119}", actual):
            return validate_model_id(actual)
        return ""

    async def turn(self, request, paths):
        params = {"threadId": self.thread_id}
        if self.model:
            params["model"] = self.model
        if self.effort:
            params["effort"] = self.effort
        while True:
            delivery = "acp_inline" if paths else "unavailable"
            params["input"] = [
                {"type": "text", "text": request.prompt(image_delivery=delivery)},
                *({"type": "localImage", "path": str(p)} for p in paths),
            ]
            try:
                response = await self.request("turn/start", params)
                break
            except _RequestError:
                if not paths or self.latest or self.completed:
                    raise
                paths = []
        self.turn_id = response.get("turn", {}).get("id")
        if not self.turn_id:
            raise RuntimeError("Codex 未创建轮次")
        while not self.completed:
            await self.receive()
        text = self.final or self.latest
        result = decode(json.dumps({"result": text}))
        if not result:
            raise RuntimeError("Codex 未返回有效回复")
        return result, "acp_inline" if paths else "degraded"


@asynccontextmanager
async def _session(binary, cwd, args, passthrough, factory, *, model="", effort="", images=()):
    with TemporaryDirectory(prefix="twinforge-codex-") as folder:
        tmp = Path(folder)
        env = _clean_env(tmp, binary, passthrough)
        try:
            paths = [write_private(tmp, image.read(), EXTENSIONS[image.mime_type]) for image in images]
        except (OSError, ImageError):
            paths = []
        argv = _command(binary, tmp, env, effort, paths, args)
        proc = await spawn(
            argv, cwd, env, stderr=asyncio.subprocess.DEVNULL, factory=factory, private_files=True
        )
        normal = False
        try:
            rpc = _Session(proc, model, effort)
            await rpc.initialize()
            yield rpc, paths
            normal = True
        finally:
            await finish(stop_process(proc, graceful=normal))


async def probe_codex_app_server(
    binary_path, cwd, command_args=(), env_passthrough=(), process_factory=None, timeout=8.0
):
    start = time.monotonic()
    async with asyncio.timeout(timeout):
        async with _session(binary_path, cwd, command_args, env_passthrough, process_factory) as (
            rpc,
            _,
        ):
            return {
                "protocol": "app_server",
                "initialized": True,
                "server_version": rpc.server_version,
                "latency_ms": round((time.monotonic() - start) * 1000),
            }


class CodexAppServerBackend:
    supports_image_prompt = True

    def __init__(
        self, binary_path, settings, cwd, command_args=(), env_passthrough=(), process_factory=None
    ):
        self.binary_path = binary_path
        self.settings = settings
        self.cwd = cwd
        self.command_args = command_args
        self.env_passthrough = env_passthrough
        self.process_factory = process_factory
        self.lock = asyncio.Lock()
        self.closed = False

    async def generate(self, request):
        model = request.effective_model(self.settings.model)
        async with asyncio.timeout(self.settings.timeout_sec), self.lock:
            if self.closed:
                raise RuntimeError("Codex 托管已停止")
            async with _session(
                self.binary_path,
                self.cwd,
                self.command_args,
                self.env_passthrough,
                self.process_factory,
                model=model,
                effort=self.settings.effort,
                images=request.images if request.has_images else (),
            ) as (rpc, paths):
                actual = await rpc.thread(self.cwd)
                result, delivery = await rpc.turn(request.restrict_mcp(None), paths)
                return result.record_model(request, "codex", "app_server", model, actual).record_images(
                    request, delivery
                )

    async def close(self):
        self.closed = True
