"""One lifecycle owner per Twin. Routing never falls back to another transport."""

import asyncio
import os
import time
from collections.abc import Callable
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from twinforge.config import (
    MA_BASE_URL,
    MA_TOKEN_ENV,
    AgentLinkInput,
    AgentSettings,
    EnterpriseContextConfig,
    ModelRole,
    digest,
)
from twinforge.storage import HostingError, now_ms

from .acp import ACPClient, diagnostic_message, finish, probe_acp_initialize
from .base import AgentBackend, AgentRequest, MockBackend, WorkerClosedError, model_slot
from .codex_app_server import CodexAppServerBackend, probe_codex_app_server
from .ma_openapi import (
    MA_ID,
    MAOpenAPIClient,
    MAOpenAPIError,
    ma_token_status,
    resolve_ma_credentials,
    verify_ma_connection,
)
from .ma_tokens import MATokenStore
from .models import ModelCatalogResult, discover_models, unavailable
from .probe import (
    BINARIES,
    NAMES,
    TEMPLATES,
    CapabilityProbe,
    discover_candidates,
    discovery_environment,
    environment,
    executable,
)
from .runtime import CLIBackend


@dataclass
class HostedHandle:
    transport: AgentBackend
    started_at_ms: int
    reply_model: str
    graph_model: str
    monitor_task: asyncio.Task | None = None
    requests: set = field(default_factory=set)
    stopping: bool = False
    last_error: str = ""
    exit_error: str = ""


def _generation_error(exc, transport):
    # Validation exceptions can quote the entire agent response, including user input.
    if isinstance(exc, TimeoutError):
        reason = "Agent 生成超时"
    elif isinstance(exc, (BrokenPipeError, ConnectionResetError)):
        reason = "与托管进程的连接已断开"
    elif isinstance(exc, OSError):
        reason = "无法启动或访问托管进程"
    elif isinstance(exc, RuntimeError):
        env = (
            discovery_environment(transport.env_names)
            if isinstance(transport, CLIBackend)
            else getattr(transport, "env", {})
        )
        reason = diagnostic_message(exc.args[0], env) if len(exc.args) == 1 else ""
    elif isinstance(exc, (ValueError, TypeError, KeyError, AttributeError)):
        reason = "Agent 未返回有效的结构化结果"
    else:
        reason = "Agent 生成失败"
    return f"{type(exc).__name__} · {reason or 'Agent 生成失败'}"[:400]


def _mode(link):
    if link.protocol == "mock":
        return "in_process"
    if link.protocol == "acp" or link.cli_mode == "stream_json_daemon":
        return "subprocess"
    return "logical"


def _ma_config(row):
    return {k: row["ma_" + k] for k in ("base_url", "workspace_id", "remote_agent_id", "token_env_var")}


def resolve_model_for_role(row, model_role: ModelRole):
    if model_role == "graph":
        return row["graph_model"]
    return row["reply_model"] or row["model"]


def _slots(row):
    return {"reply_model": resolve_model_for_role(row, "reply"), "graph_model": row["graph_model"]}


def _catalog_summary(snapshot):
    if not snapshot:
        return None
    fields = dict(snapshot)
    fields["available_models_count"] = len(fields.pop("available_models", []))
    return fields


def _runtime(row):
    return {
        "hosted_mode": row["hosted_mode"],
        "pid": row["pid"],
        "started_at_ms": row["started_at_ms"],
        "uptime_sec": max(0, (now_ms() - row["started_at_ms"]) // 1000) if row["started_at_ms"] else 0,
    }


class AgentHostManager:
    def __init__(
        self,
        store,
        connectors,
        publish,
        *,
        process_factory=None,
        on_agent_started: Callable[[str], None] | None = None,
        ma_tokens: MATokenStore | None = None,
    ):
        self.on_agent_started = on_agent_started
        self.store = store
        self.twin_id = store.twin_id
        self.connectors = connectors
        self.publish = publish
        self._agent_locks = {aid: asyncio.Lock() for aid in sorted(NAMES)}
        self._binding_lock = asyncio.Lock()
        self._global_lock = asyncio.Lock()
        self.ws = None
        self._handles: dict[str, HostedHandle] = {}
        self._last_invocations: dict[str, dict[ModelRole, dict]] = {}
        self._model_catalog_cache: dict[str, tuple[str, int, ModelCatalogResult]] = {}
        self._catalog_locks = {aid: asyncio.Lock() for aid in NAMES}
        self._process_factory = process_factory
        self.enterprise_context = EnterpriseContextConfig()
        folder = store.path.parent
        self.ma_tokens = ma_tokens or MATokenStore(folder, folder)
        self.probe = CapabilityProbe(
            folder / "runtime", store, process_factory, ma_tokens=self.ma_tokens
        )

    def _agent_lock(self, aid):
        self._agent(aid)
        return self._agent_locks[aid]

    @asynccontextmanager
    async def _all_agents(self):
        # Global operations always take locks in the same order. A normal
        # lifecycle operation never waits for the global or another agent's lock.
        async with self._global_lock, AsyncExitStack() as stack:
            for lock in self._agent_locks.values():
                await stack.enter_async_context(lock)
            yield

    async def startup(self, ws):
        self.ws = ws
        self.enterprise_context = ws.enterprise_context
        defaults = TEMPLATES.get(ws.agents.primary, {}).get("env_passthrough_defaults", [])
        self.store.bootstrap_from_workspace(ws, defaults)
        activate = self.store.reconcile_on_startup()
        await self.probe.run()
        if activate:
            await self.start("mock")

    async def set_enterprise_context(self, policy: EnterpriseContextConfig, *, force_refresh=False):
        async with self._all_agents():
            if not force_refresh and policy == self.enterprise_context:
                return
            self.enterprise_context = policy
            for aid, handle in list(self._handles.items()):
                transport = handle.transport
                if isinstance(transport, ACPClient):
                    # Permissions consult the live policy, even during an existing turn.
                    transport.session = None
                elif isinstance(transport, CLIBackend):
                    try:
                        await transport.sync_mcp_policy(policy)
                    except (OSError, RuntimeError, ValueError):
                        reason = "EC 策略已保存，CLI 进程轮换失败，请检查配置后重新启动"
                        await self._release(aid, error=reason)
                        self.store.set_state(aid, "error", error=reason)
                        self._state_event(aid)

    def _agent(self, aid):
        if aid not in NAMES:
            raise HostingError(404, "UNKNOWN_AGENT", "未知 Agent", resource_id=aid)

    def _connector(self, cid):
        if cid not in self.connectors.items:
            raise HostingError(404, "UNKNOWN_CONNECTOR", "未知连接器", resource_id=cid)

    def _row(self, aid, *, linked=False, stopped=False):
        self._agent(aid)
        row = self.store.configs()[aid]
        context = {"twin_id": self.twin_id, "agent_id": aid, "status": row["status"]}
        if linked and row["linked_at"] is None:
            raise HostingError(409, "AGENT_NOT_LINKED", "请先链接 Agent", **context)
        if stopped and row["status"] == "running":
            raise HostingError(409, "AGENT_RUNNING_MUST_STOP", "请先停止运行中的 Agent", **context)
        return row

    def _event(self, kind, **data):
        self.publish({"type": kind, "twin_id": self.twin_id, **data})

    def _state_event(self, aid):
        row = self._row(aid)
        self._event(
            "agent_state",
            agent_id=aid,
            status=row["status"],
            protocol=row["protocol"],
            pid=row["pid"],
            last_error=row["last_error"],
        )

    def _on_action(self, action, trace_id):
        self.store.record_action(MA_ID, action)
        self._event("agent_action_required", agent_id=MA_ID, trace_id=trace_id, **action)

    def _set_error(self, aid, message):
        handle = self._handles.get(aid)
        if handle and handle.last_error != message:
            self.store.record_error(aid, message)
            handle.last_error = message
            self._state_event(aid)

    def is_running(self, aid):
        return aid in self._handles and not self._handles[aid].stopping

    def running_agent_ids(self):
        return sorted(self._handles)

    def running_agents(self):
        bindings = self.store.bindings()
        return [
            self._summary(row, bindings)
            for row in self.store.running_agents()
            if self.is_running(row["agent_id"])
        ]

    def active_agent(self):
        return next(iter(self.running_agents()), None)

    def _summary(self, row, bindings):
        aid = row["agent_id"]
        return {
            **self.probe.results[aid].model_dump(
                include={
                    "path",
                    "version",
                    "probe_source",
                    "auth_status",
                    "auth_detail",
                    "checked_locations",
                    "app_server_command",
                }
            ),
            "id": aid,
            "display_name": NAMES[aid],
            "status": "running",
            "protocol": row["protocol"],
            "cli_mode": row["cli_mode"],
            **_runtime(row),
            **_slots(row),
            "last_models_used": self._last_invocations.get(aid, {}).copy(),
            "last_error": row["last_error"],
            **(
                ma_token_status(row, self.ma_tokens)
                if aid == MA_ID
                else {"token_configured": False, "token_source": "none"}
            ),
            "bound_connectors": self._bound(aid, bindings),
        }

    @staticmethod
    def _bound(aid, bindings):
        return [cid for cid, binding in bindings.items() if binding["agent_id"] == aid]

    def items(self):
        bindings = self.store.bindings()
        configs = self.store.configs()
        return [self._item(aid, configs[aid], bindings) for aid in self.probe.results]

    def item(self, aid):
        return self._item(aid, self._row(aid), self.store.bindings())

    def _item(self, aid, row, bindings):
        item = self.probe.results[aid].model_dump()
        linked = row["linked_at"] is not None
        ma_info = {}
        if aid == MA_ID:
            item.update({"reason": "", **ma_token_status(row, self.ma_tokens)})
            ma_info = (
                row["ma_meta"]
                if linked
                else {"default_base_url": MA_BASE_URL, "default_token_env_var": MA_TOKEN_ENV}
            )
        config = None
        if linked:
            config = {
                key: row[key]
                for key in (
                    "protocol",
                    "cli_mode",
                    "binary_path",
                    "command_args",
                    "model",
                    "reply_model",
                    "graph_model",
                    "reasoning_effort",
                    "workdir",
                    "env_passthrough",
                    "max_turns",
                    "timeout_sec",
                    "linked_at",
                    "last_probe_at",
                    "last_error",
                )
            }
            config.update(
                **_ma_config(row),
                token_configured=item["token_configured"],
                token_source=item["token_source"],
            )
        return {
            **item,
            "status": row["status"],
            "linked": linked,
            **_slots(row),
            "last_models_used": self._last_invocations.get(aid, {}).copy(),
            "model_catalog": _catalog_summary(row["model_catalog"]),
            "link_config": config,
            "ma_info": ma_info,
            "runtime": _runtime(row) if row["status"] == "running" else None,
            "bound_connectors": self._bound(aid, bindings),
        }

    def _binary(self, aid, path):
        cap = self.probe.results[aid]
        if path:
            return executable(path)
        if binary := executable(cap.path):
            return binary
        candidates, _ = discover_candidates(aid, BINARIES[aid])
        return candidates[0].path if candidates and cap.auth_status != "broken" else None

    def _paths(self, aid, workdir):
        folder = self.probe.folder / aid / "im_reply"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        cwd = Path(workdir) if workdir else folder
        if not cwd.is_dir() or not os.access(cwd, os.X_OK):
            raise RuntimeError("工作目录不可用")
        return folder, cwd

    async def refresh(self):
        async with self._all_agents():
            await self.probe.run()
            self._model_catalog_cache.clear()

    def _ma_credentials(self, config, override=None):
        return resolve_ma_credentials(
            config.get("token_env_var") or MA_TOKEN_ENV,
            base_url=config.get("base_url") or MA_BASE_URL,
            store=self.ma_tokens,
            override=override,
        )

    def _protected_ma_values(self):
        """Guard other Agents' public fields without requiring a working MA vault."""
        try:
            saved = self.ma_tokens.read()
        except HostingError:
            return ()
        return (saved.token.get_secret_value(),) if saved else ()

    def _fingerprint(self, aid, row):
        cap = self.probe.results[aid]
        config = _ma_config(row)
        credentials = self._ma_credentials(config) if aid == MA_ID else None
        return digest(
            row["protocol"] or cap.recommended_protocol or "cli",
            row["binary_path"] or cap.path or "",
            *config.values(),
            str(row["linked_at"]),
            str(row["last_probe_at"]),
            credentials.source if credentials else "",
            credentials.token if credentials else "",
        )

    async def _discover(self, aid, config, acp_command, verified=None, credentials=None):
        protocol = config["protocol"]
        if verified and "model_catalog" in verified:
            return verified["model_catalog"]
        if aid == "mock":
            return await discover_models(aid, protocol)
        if aid == MA_ID:
            keys = ("base_url", "workspace_id", "remote_agent_id", "token_env_var", "timeout_sec")
            return await discover_models(
                aid,
                protocol,
                ma_config={
                    **{k: config[k] for k in keys if config.get(k)},
                    "credentials": credentials or self._ma_credentials(config),
                },
                verified_mode=verified["handshake"].get("remote_agent", {}).get("model_mode")
                if verified
                else None,
            )
        try:
            binary = self._binary(aid, config["binary_path"])
            _, cwd = self._paths(aid, config["workdir"])
            env = discovery_environment(config["env_passthrough"])
        except (RuntimeError, OSError):
            return unavailable("无法访问可执行文件或工作目录")
        return await discover_models(
            aid,
            protocol,
            binary=binary,
            cwd=cwd,
            env=env,
            acp_command=[binary, *acp_command[1:], *config["command_args"]] if acp_command else [],
            process_factory=self._process_factory,
        )

    async def get_models(self, aid, refresh=False, *, verified=None, credentials=None):
        self._agent(aid)
        # Slow filesystem / network probes must not block stop or model changes.
        async with self._catalog_locks[aid]:
            row = self._row(aid)
            fingerprint = self._fingerprint(aid, row)
            cached = self._model_catalog_cache.get(aid)
            hit = bool(
                not refresh and cached and cached[0] == fingerprint and now_ms() - cached[1] < 300_000
            )
            if hit:
                result = cached[2]
            else:
                self._model_catalog_cache.pop(aid, None)
                cap = self.probe.results[aid]
                config = {**row, **_ma_config(row)}
                if row["linked_at"] is None:
                    config.update(
                        protocol=cap.recommended_protocol or "cli",
                        env_passthrough=cap.env_passthrough_defaults,
                    )
                command = row["acp_meta"].get("command") or cap.acp_command
                result = await self._discover(aid, config, command, verified, credentials)
                row = self._row(aid)
                if self._fingerprint(aid, row) != fingerprint:
                    result = unavailable("连接配置已变化，请重新获取")
                else:
                    if row["linked_at"] is not None:
                        self.store.save_model_catalog(aid, result)
                    self._model_catalog_cache[aid] = (fingerprint, now_ms(), result)
            return {
                "twin_id": self.twin_id,
                "agent_id": aid,
                **_slots(row),
                **result.model_dump(),
                "cached": hit,
            }

    async def verify(self, aid, link):
        response, _, credentials = await self._verify(aid, link)
        catalog = await self._discover(
            aid,
            {**link.model_dump(), "binary_path": response["binary_path"]},
            response.get("acp_command", []),
            response,
            credentials,
        )
        response["model_catalog"] = catalog.model_dump()
        return response

    async def _verify(self, aid, link):
        self._agent(aid)
        self._check_models(
            {"ma_token_env_var": link.token_env_var, "env_passthrough": link.env_passthrough},
            link.reply_model,
            link.graph_model,
        )
        cap = self.probe.results[aid]
        allowed = {"mock": ["mock"], MA_ID: ["ma_openapi"], "codex": ["app_server", "acp", "cli"]}.get(
            aid, ["acp", "cli"]
        )
        protocol = link.protocol
        response = {
            "ok": True,
            "agent_id": aid,
            "protocol": protocol,
            "cli_mode": link.cli_mode,
            "binary_path": "",
            "latency_ms": 0,
            "version": cap.version,
            "handshake": {},
        }

        def unsupported(modes=None):
            return HostingError(
                400,
                "UNSUPPORTED_PROTOCOL",
                "该 Agent 不支持所选协议或模式",
                agent_id=aid,
                protocol=protocol,
                supported_protocols=cap.supported_protocols,
                supported_cli_modes=cap.supported_cli_modes if modes is None else modes,
            )

        def failed(reason, **details):
            return HostingError(
                400,
                "HANDSHAKE_FAILED",
                reason,
                agent_id=aid,
                protocol=protocol,
                reason=reason,
                **details,
            )

        if protocol not in allowed:
            raise unsupported()
        credentials = (
            self._ma_credentials(link.model_dump(), link.ma_token) if protocol == "ma_openapi" else None
        )
        protected = credentials.private_values if credentials else self._protected_ma_values()
        try:
            link.reject_literal_credentials(*protected)
        except ValueError:
            raise HostingError(422, "INVALID_AGENT_CONFIG", "公开配置不能包含凭据") from None
        if protocol == "mock":
            return response, None, None
        if protocol == "ma_openapi":
            result = await verify_ma_connection(
                link.base_url,
                link.workspace_id,
                link.remote_agent_id,
                link.token_env_var,
                link.timeout_sec,
                credentials=credentials,
            )
            if not result.ok:
                raise failed(
                    result.reason,
                    token_configured=result.token_configured,
                    token_source=result.token_source,
                    upstream_code=result.upstream_code,
                    upstream_trace_id=result.upstream_trace_id,
                )
            version = result.handshake.get("remote_agent", {}).get("version")
            return (
                {
                    **response,
                    **credentials.status(),
                    "handshake": result.handshake,
                    "version": str(version or ""),
                    "latency_ms": result.latency_ms,
                },
                None,
                credentials,
            )

        started = time.monotonic()
        try:
            if aid == "codex" and not link.binary_path and not executable(cap.path):
                # The CLI may have been installed since startup. Validate all candidates in order.
                cap = await self.probe.probe(aid, BINARIES[aid], passthrough=link.env_passthrough)
                binary = cap.path
            else:
                binary = self._binary(aid, link.binary_path)
            if not binary:
                raise failed("未找到可执行文件", stderr_tail="")
            folder, cwd = self._paths(aid, link.workdir)
            env = environment(folder, link.env_passthrough)
            item = self.probe.item(aid, binary)
            if link.binary_path:
                item.probe_source = "configured"
                item.checked_locations = list(dict.fromkeys(["手动路径", *cap.checked_locations]))
            elif cap.path == binary:
                item.probe_source = cap.probe_source
                item.checked_locations = cap.checked_locations
            else:
                candidates, item.checked_locations = discover_candidates(aid, BINARIES[aid])
                item.probe_source = next(
                    (c.probe_source for c in candidates if c.path == binary), "none"
                )
            ok, help_text, stderr = await self.probe.inspect(item, cwd, env)
            if item.reason:
                raise failed("CLI 版本或帮助探测失败", stderr_tail="")
            await self.probe.login_status(item, cwd, link.env_passthrough)
            if protocol == "app_server":
                if not item.app_server_command:
                    raise unsupported()
                try:
                    response["handshake"] = await probe_codex_app_server(
                        binary, cwd, link.command_args, link.env_passthrough, self._process_factory
                    )
                except (OSError, ValueError, RuntimeError, TypeError):
                    raise failed("Codex App Server 握手超时或失败") from None
            elif protocol == "cli":
                if not ok:
                    raise failed("CLI 版本或帮助探测失败", stderr_tail=stderr)
                if link.cli_mode not in item.supported_cli_modes:
                    raise unsupported(item.supported_cli_modes)
            else:
                await self.probe.discover_acp(item, help_text, cwd, env)
                if not item.acp_command:
                    raise failed("未检测到 ACP 启动命令", stderr_tail=stderr)

                # This temporary process also serves the model query after initialize.
                model_env = discovery_environment(link.env_passthrough)

                async def read_models(client):
                    response["model_catalog"] = await discover_models(
                        aid,
                        protocol,
                        binary=binary,
                        cwd=cwd,
                        env=model_env,
                        acp_client=client,
                        process_factory=self._process_factory,
                    )

                handshake = await probe_acp_initialize(
                    [*item.acp_command, *link.command_args],
                    cwd,
                    model_env,
                    timeout=8,
                    process_factory=self._process_factory,
                    on_ready=read_models,
                )
                if not handshake.ok:
                    raise failed(handshake.error, stderr_tail=handshake.stderr_tail)
                response["handshake"] = handshake.info()
                response["acp_command"] = item.acp_command
                item.supported_protocols.insert(0, "acp")
                item.acp_info = handshake.info()
            response.update(
                binary_path=binary,
                version=item.version,
                latency_ms=round((time.monotonic() - started) * 1000),
            )
        except (OSError, RuntimeError):
            raise failed("无法访问可执行文件或工作目录", stderr_tail="") from None
        return response, item.recommend(), None

    async def link(self, aid, link: AgentLinkInput):
        async with self._agent_lock(aid):
            self._row(aid, stopped=True)
            if aid == MA_ID and link.protocol == "ma_openapi" and not link.remote_agent_id:
                raise HostingError(422, "INVALID_AGENT_CONFIG", "链接时必须指定远端 Agent ID")
            verified, inspected, credentials = await self._verify(aid, link)
            acp_meta = {}
            ma_meta = {}
            if link.protocol in ("acp", "cli", "app_server"):
                # Keep automatic App Server discovery dynamic across runtime upgrades.
                if link.protocol != "app_server" or link.binary_path:
                    link = link.model_copy(update={"binary_path": verified["binary_path"]})
                if link.protocol == "acp":
                    acp_meta = {**verified["handshake"], "command": verified["acp_command"]}
                cap = self.probe.results[aid]
                if (
                    cap.path != link.binary_path
                    or not cap.available
                    or aid == "codex"
                    or link.protocol == "acp"
                ):
                    self.probe.results[aid] = inspected
                    self.store.save_snapshots([inspected])
            elif link.protocol == "ma_openapi":
                ma_meta = verified["handshake"]
            change = (
                self.ma_tokens.change(link.ma_token, link.base_url) if link.ma_token else nullcontext()
            )
            with change:
                self.store.save_link(aid, link, _mode(link), acp_meta, ma_meta)
            if link.ma_token:
                verified.update(token_configured=True, token_source="local_encrypted")
            catalog = await self.get_models(
                aid, refresh=True, verified=verified, credentials=credentials
            )
            verified.pop("model_catalog", None)
            self._state_event(aid)
            return {"agent": self.item(aid), "handshake": verified, "model_catalog": catalog}

    async def smoke_test(self, aid):
        row = self._row(aid, linked=True)
        cap = self.probe.results[aid]
        started = time.monotonic()
        result = {
            "ok": False,
            "twin_id": self.twin_id,
            "agent_id": aid,
            "protocol": row["protocol"],
            "model_used": "",
            "reply_preview": "",
            "auth_status": cap.auth_status,
            "probe_source": cap.probe_source,
            "error": "",
        }
        handle = self._handles.get(aid)
        transport = None
        try:
            async with asyncio.timeout(min(row["timeout_sec"], 30.0)):
                if aid == "codex" and cap.auth_status == "unauthenticated":
                    raise RuntimeError("Codex 未登录，请在终端执行 codex login")
                transport = handle.transport if handle else await self._launch(row, temporary=True)
                request = AgentRequest(
                    trace_id=f"smoke-{uuid4().hex[:12]}",
                    workspace_id=self.twin_id,
                    agent_id=aid,
                    role="im_reply",
                    model_role="reply",
                    model_override=resolve_model_for_role(row, "reply"),
                    user_payload="请用一句简短中文回复：连接正常。",
                    context_blocks=[],
                    tool_policy="none",
                    mcp_policy=None,
                )
                task = asyncio.create_task(transport.generate(request))
                if handle:
                    handle.requests.add(task)
                try:
                    reply = await task
                finally:
                    if handle:
                        handle.requests.discard(task)
                if reply.action != "reply" or not reply.reply_text.strip():
                    raise RuntimeError("Agent 未返回有效回复")
                env = discovery_environment([*row["env_passthrough"], row["ma_token_env_var"]])
                result.update(
                    ok=True,
                    reply_preview=diagnostic_message(reply.reply_text, env)[:120],
                    model_used=diagnostic_message(reply.model_used, env)[:120],
                )
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError) as exc:
            result["error"] = _generation_error(exc, transport)
        finally:
            if not handle and transport:
                await finish(transport.close())
        return {
            **result,
            "checked_at_ms": now_ms(),
            "latency_ms": round((time.monotonic() - started) * 1000),
        }

    async def clear_ma_token(self, aid):
        if aid != MA_ID:
            raise HostingError(404, "UNKNOWN_AGENT", "该底座不支持 MA Token")
        async with self._agent_lock(aid):
            self._row(aid, stopped=True)
            with self.ma_tokens.change(None):
                self.store.save_model_catalog(aid, None)
            self._model_catalog_cache.pop(aid, None)
            self._state_event(aid)
            return self.item(aid)

    async def unlink(self, aid, force=False):
        async with self._agent_lock(aid), self._binding_lock:
            self._row(aid, stopped=True)
            status = self.probe.results[aid].status
            with self.ma_tokens.change(None) if aid == MA_ID else nullcontext():
                removed = self.store.unlink(aid, status, force)
            self._model_catalog_cache.pop(aid, None)
            for cid in removed:
                self._binding_event(cid, None, aid)
            self._state_event(aid)
            return {"ok": True, "agent_id": aid, "status": status, "unbound_connectors": removed}

    async def _launch(self, row, *, temporary=False):
        aid = row["agent_id"]
        if row["protocol"] == "mock":
            return MockBackend()
        if row["protocol"] == "ma_openapi":
            config = _ma_config(row)
            credentials = self._ma_credentials(config)
            ready = await verify_ma_connection(
                **config,
                timeout_sec=row["timeout_sec"],
                readiness=True,
                credentials=credentials,
            )
            if not ready.ok:
                raise RuntimeError(ready.reason)
            return MAOpenAPIClient(
                **config,
                token_store=self.ma_tokens,
                # A stopped Agent can be edited while a smoke test is in flight.
                credentials=credentials if temporary else None,
                max_turns=row["max_turns"],
                timeout_sec=row["timeout_sec"],
                on_action=None if temporary else self._on_action,
                on_error=None if temporary else lambda message: self._set_error(aid, message),
                use_sse=os.getenv("TWINFORGE_MA_SSE") == "1",
            )
        binary = self._binary(aid, row["binary_path"])
        if aid == "codex":
            cap = self.probe.results[aid]
            if not binary or cap.path != binary:
                cap = await self.probe.probe(
                    aid, BINARIES[aid], row["binary_path"], row["env_passthrough"]
                )
                if not temporary:
                    self.probe.results[aid] = cap
                    self.store.save_snapshots([cap])
                binary = cap.path
            if row["protocol"] == "app_server" and not cap.app_server_command:
                raise RuntimeError("未找到可用的 Codex App Server")
        if not binary:
            raise RuntimeError("未找到可执行文件")
        folder, cwd = self._paths(aid, row["workdir"])
        settings = AgentSettings(
            model=resolve_model_for_role(row, "reply"),
            effort=row["reasoning_effort"],
            max_turns=row["max_turns"],
            timeout_sec=row["timeout_sec"],
        )

        def worker_failed(exc):
            # Only the turn that closed the worker can supply its exit cause.
            # Other turns (including independent CLI children) can fail concurrently.
            if handle := self._handles.get(aid):
                handle.exit_error = _generation_error(exc, handle.transport)
                self._set_error(aid, handle.exit_error)

        if row["protocol"] == "app_server":
            return CodexAppServerBackend(
                binary,
                settings,
                cwd,
                row["command_args"],
                row["env_passthrough"],
                self._process_factory,
            )
        if row["protocol"] == "acp":
            args = row["acp_meta"].get("command") or self.probe.results[aid].acp_command
            if not args:
                raise RuntimeError("缺少 ACP 启动命令，请重新验证链接")
            transport = ACPClient(
                [binary, *args[1:], *row["command_args"]],
                cwd,
                discovery_environment(row["env_passthrough"]),
                settings,
                name=aid,
                mcp_policy_provider=lambda: self.enterprise_context,
                process_factory=self._process_factory,
                on_worker_failure=None if temporary else worker_failed,
            )
        else:
            transport = CLIBackend(
                aid,
                settings,
                folder,
                row["cli_mode"] == "stream_json_daemon",
                binary_path=binary,
                command_args=row["command_args"],
                workdir=cwd,
                env_passthrough=row["env_passthrough"],
                process_factory=self._process_factory,
                on_rotate=None if temporary else lambda pid: self._rotation(aid, pid),
                mcp_policy_provider=lambda: self.enterprise_context,
                on_worker_failure=None if temporary else worker_failed,
            )
        await transport.start()
        return transport

    def _rotation(self, aid, pid):
        handle = self._handles.get(aid)
        if not handle or handle.stopping:
            return
        if handle.monitor_task:
            handle.monitor_task.cancel()
        if pid:
            handle.exit_error = ""
            self.store.set_state(
                aid, "running", pid=pid, started_at_ms=handle.started_at_ms, error=handle.last_error
            )
            self._state_event(aid)
        handle.monitor_task = asyncio.create_task(self._watch(aid, handle))

    async def _watch(self, aid, handle):
        transport = handle.transport
        proc = transport.worker
        code = await proc.wait() if proc else None
        # A failed turn can close its own worker while still holding the transport lock.
        # Let it report the failure before releasing the handle and cancelling other turns.
        reason = f"托管进程意外退出（退出码 {code}）"
        if transport.worker is None and not getattr(transport, "rotating", False):
            async with transport.lock:
                reason = handle.exit_error or reason
        async with self._agent_lock(aid):
            if (
                self._handles.get(aid) is not handle
                or handle.stopping
                or getattr(transport, "rotating", False)
                or (transport.worker and transport.worker is not proc)
            ):
                return
            await self._release(aid, error=reason)
            self.store.set_state(aid, "error", error=reason)
            self._state_event(aid)

    async def start(self, aid, switch=False):
        async with self._all_agents() if switch else self._agent_lock(aid):
            row = self._row(aid, linked=True)
            stopped = []
            if switch:
                for other in list(self._handles):
                    if other != aid:
                        await finish(self._stop(other))
                        stopped.append(other)
            previous = stopped[0] if stopped else None
            same = self.is_running(aid)
            if not same:
                transport = None
                try:
                    transport = await self._launch(row)
                    handle = HostedHandle(transport, now_ms(), **_slots(row))
                    pid = getattr(transport, "pid", None)
                    self.store.set_state(aid, "running", pid=pid, started_at_ms=handle.started_at_ms)
                except BaseException as exc:
                    if transport:
                        await finish(transport.close())
                    if isinstance(exc, (HostingError, asyncio.CancelledError)) or not isinstance(
                        exc, Exception
                    ):
                        raise
                    reason = str(exc) if isinstance(exc, RuntimeError) else "启动托管失败，请检查配置"
                    self.store.set_state(aid, "error", error=reason)
                    self._state_event(aid)
                    raise HostingError(
                        502,
                        "AGENT_START_FAILED",
                        reason,
                        reason=reason,
                        twin_id=self.twin_id,
                        agent_id=aid,
                        agent_status="error",
                        previous_agent_id=previous,
                        previous_agent_status="linked_stopped" if previous else None,
                    ) from None
                self._handles[aid] = handle
                self._last_invocations[aid] = {}
                if pid:
                    handle.monitor_task = asyncio.create_task(self._watch(aid, handle))
                self._state_event(aid)
            result = {
                "ok": True,
                "twin_id": self.twin_id,
                "already_running": same,
                "switched_from": previous,
                "stopped_agents": stopped,
                "running_agents": self.running_agents(),
                "agent": self.item(aid),
            }
        if not same and self.on_agent_started:
            self.on_agent_started(aid)
        return result

    async def _release(self, aid, *, error=""):
        handle = self._handles.pop(aid, None)
        if not handle:
            return
        handle.stopping = True
        handle.exit_error = error
        if isinstance(handle.transport, CLIBackend):
            handle.transport.stopping = True
        if handle.monitor_task and handle.monitor_task is not asyncio.current_task():
            handle.monitor_task.cancel()
            await asyncio.gather(handle.monitor_task, return_exceptions=True)
        tasks = list(handle.requests)
        if aid == MA_ID:
            await handle.transport.close()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if aid != MA_ID:
            await handle.transport.close()

    async def _stop(self, aid):
        await self._release(aid)
        self.store.set_state(aid, "linked_stopped")
        self._state_event(aid)

    async def stop(self, aid):
        async with self._agent_lock(aid):
            row = self._row(aid, linked=True)
            if row["status"] != "linked_stopped":
                await finish(self._stop(aid))
            return {
                "ok": True,
                "twin_id": self.twin_id,
                "agent": self.item(aid),
                "running_agents": self.running_agents(),
            }

    async def shutdown(self):
        async with self._all_agents():
            await asyncio.gather(*(finish(self._stop(aid)) for aid in list(self._handles)))

    async def _apply_models(self, aid, reply_model, graph_model):
        handle = self._handles.get(aid)
        if handle:
            handle.reply_model, handle.graph_model = reply_model, graph_model
            if (
                isinstance(handle.transport, CLIBackend)
                and handle.transport.settings.model != reply_model
            ):
                try:
                    await handle.transport.set_reply_model(reply_model)
                except (OSError, RuntimeError, ValueError):
                    reason = "模型已保存，CLI 进程轮换失败，请检查模型后重新启动"
                    await self._release(aid, error=reason)
                    self.store.set_state(aid, "error", error=reason)
                    self._state_event(aid)
                    raise HostingError(
                        502,
                        "AGENT_START_FAILED",
                        reason,
                        agent_id=aid,
                        twin_id=self.twin_id,
                        agent_status="error",
                    ) from None
        data = {
            "agent_id": aid,
            "reply_model": reply_model,
            "graph_model": graph_model,
            "synced_to_runtime": bool(handle),
        }
        self._event("agent_models_updated", **data)
        return {"ok": True, "twin_id": self.twin_id, **data, "agent": self.item(aid)}

    def _check_models(self, row, *models, effort=""):
        if "agent_id" in row:
            protected = (
                self._ma_credentials(_ma_config(row)).private_values
                if row["agent_id"] == MA_ID
                else self._protected_ma_values()
            )
            if any(value in field for value in protected for field in (*models, effort)):
                raise HostingError(422, "INVALID_AGENT_CONFIG", "模型配置不能包含凭据")
        for name in [row["ma_token_env_var"] or MA_TOKEN_ENV, *row["env_passthrough"]]:
            value = os.environ.get(name, "").strip()
            if value and any(value in model for model in models):
                raise HostingError(422, "INVALID_AGENT_CONFIG", "模型 ID 不能包含凭据")

    async def update_models(self, aid, reply_model=None, graph_model=None):
        async with self._agent_lock(aid):
            row = self._row(aid, linked=True)
            if reply_model is None:
                reply_model = resolve_model_for_role(row, "reply")
            if graph_model is None:
                graph_model = row["graph_model"]
            self._check_models(row, reply_model, graph_model)
            self.store.update_models(aid, reply_model, graph_model)
            return await finish(self._apply_models(aid, reply_model, graph_model))

    async def sync_profiles(self, profiles):
        async with self._all_agents():
            rows = self.store.configs()
            for aid, profile in profiles.items():
                self._check_models(rows[aid], profile.model, effort=profile.effort)
            self.store.sync_profiles(profiles)
            for aid, profile in profiles.items():
                row = rows[aid]
                if row["linked_at"] is not None and row["reply_model"] != profile.model:
                    await finish(self._apply_models(aid, profile.model, row["graph_model"]))

    def role_agent(self, role: ModelRole):
        primary = self.ws.agents.primary if self.ws else None
        candidates = [
            row["agent_id"] for row in self.store.running_agents() if self.is_running(row["agent_id"])
        ]

        def priority(aid):
            configured = bool(getattr(self._handles[aid], model_slot(role)))
            return (not configured, aid != primary, aid == "mock")

        return min(candidates, key=priority, default=None)

    async def generate_for_role(self, role: ModelRole, request, *, agent_id=None):
        if agent_id is not None:
            self._agent(agent_id)
        else:
            agent_id = self.role_agent(role)
        if not self.is_running(agent_id):
            raise HostingError(
                409,
                "NO_RUNNING_AGENT",
                "目标 Agent 未运行，请先启动已链接的 Agent",
                twin_id=self.twin_id,
                model_role=role,
            )
        try:
            return await self.generate(
                agent_id, request.model_copy(update={"model_role": role}), fail_on_release=True
            )
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
            raise HostingError(
                502,
                "AGENT_GENERATION_FAILED",
                "Agent 处理失败，请检查底座与模型配置",
                twin_id=self.twin_id,
                model_role=role,
                agent_id=agent_id,
            ) from None

    async def generate(self, aid, request, *, fail_on_release=False):
        handle = self._handles.get(aid)
        if not handle or handle.stopping or request.workspace_id != self.twin_id:
            raise RuntimeError("绑定 Agent 未运行")
        start = time.monotonic()
        role = request.effective_role
        request = request.model_copy(
            update={
                "agent_id": aid,
                "model_role": role,
                "model_override": getattr(handle, model_slot(role)),
            }
        )
        task = asyncio.create_task(self._run_turn(aid, handle, request))
        handle.requests.add(task)
        try:
            result = await task
            if handle.stopping:
                raise RuntimeError("托管已停止")
            result.latency_ms = round((time.monotonic() - start) * 1000)
            result.diagnostics["latency_ms"] = result.latency_ms
            self._last_invocations[aid][role] = result.diagnostics.copy()
            return result
        except asyncio.CancelledError:
            # A release cancels the inner task. Keep real caller cancellation
            # (including human takeover) and intentional IM stops cancellable.
            if (
                handle.stopping
                and (handle.exit_error or fail_on_release)
                and not asyncio.current_task().cancelling()
            ):
                raise WorkerClosedError("Agent 托管已结束") from None
            raise
        finally:
            handle.requests.discard(task)

    async def _run_turn(self, aid, handle, request):
        # Record the cause in the worker task before the watchdog can release its handle.
        try:
            result = await handle.transport.generate(request)
            if result.action == "reply" and not result.reply_text.strip():
                raise RuntimeError("Agent 返回了空回复")
        except WorkerClosedError:
            # A queued turn must not replace the failure that closed the worker.
            raise
        except Exception as exc:
            # MA reports these before cleanup, which may issue a more important warning.
            if aid == MA_ID and isinstance(exc, (MAOpenAPIError, TimeoutError)):
                raise
            if not handle.stopping and not handle.exit_error:
                self._set_error(aid, _generation_error(exc, handle.transport))
            raise
        if not handle.exit_error and (aid != MA_ID or not result.reason_code):
            self._set_error(aid, "")
        return result

    def supports_image_prompt(self, aid):
        handle = self._handles.get(aid)
        return bool(handle and getattr(handle.transport, "supports_image_prompt", False))

    def resolve_route(self, cid, bindings=None):
        self._connector(cid)
        row = (bindings if bindings is not None else self.store.bindings()).get(cid, {})
        aid = row.get("agent_id")
        reason = None
        if not aid:
            reason = "UNBOUND_CONNECTOR"
        elif row["agent_status"] != "running" or not self.is_running(aid):
            reason = "BOUND_AGENT_NOT_RUNNING"
        return {
            "connector_id": cid,
            "agent_id": aid,
            "agent_name": row.get("agent_name"),
            "agent_protocol": row.get("agent_protocol"),
            "agent_status": row.get("agent_status"),
            "bound_at_ms": row.get("bound_at_ms"),
            "routable": not reason,
            "route_block_reason": reason,
        }

    def managed_connectors(self, aid=None):
        if aid is not None:
            self._agent(aid)
        bindings = self.store.bindings()
        return [
            {**self.resolve_route(cid, bindings), "available": conn.health_check()}
            for cid, conn in self.connectors.items.items()
            if aid is None or bindings.get(cid, {}).get("agent_id") == aid
        ]

    def _binding_event(self, cid, owner, previous):
        self._event("connector_binding", connector_id=cid, agent_id=owner, previous_agent_id=previous)

    def _change_bindings(self, ids, aid, reassign=False, remove=False):
        if aid is not None:
            self._agent(aid)
        for cid in ids:
            self._connector(cid)
        previous = self.store.bind(ids, aid, reassign, remove=remove)
        for cid, old in previous.items():
            owner = None if remove else aid
            if owner != old:
                self._binding_event(cid, owner, old)
        return previous

    def bind_connector(self, cid, aid, reassign=False):
        """Synchronous setup on the owning loop. API writes use update_bindings."""
        return self._change_bindings([cid], aid, reassign)

    async def update_bindings(self, ids, aid=None, *, reassign=False, remove=False):
        async with self._binding_lock:
            return self._change_bindings(ids, aid, reassign, remove)
