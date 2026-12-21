"""One lifecycle owner per Twin. Routing never falls back to another transport."""

import asyncio
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from twinforge.config import MA_BASE_URL, MA_TOKEN_ENV, AgentLinkInput, AgentSettings
from twinforge.storage import HostingError, TwinAgentAlreadyRunningError, now_ms

from .acp import ACPClient, finish, probe_acp_initialize
from .base import AgentBackend, MockBackend
from .ma_openapi import MA_ID, MAOpenAPIClient, resolve_ma_token, verify_ma_connection
from .probe import BINARIES, NAMES, TEMPLATES, CapabilityProbe, environment, executable
from .runtime import CLIBackend


@dataclass
class HostedHandle:
    transport: AgentBackend
    started_at_ms: int
    monitor_task: asyncio.Task | None = None
    requests: set = field(default_factory=set)
    stopping: bool = False


def _mode(link):
    if link.protocol == "mock":
        return "in_process"
    if link.protocol == "acp" or link.cli_mode == "stream_json_daemon":
        return "subprocess"
    return "logical"


def _ma_config(row):
    return {k: row["ma_" + k] for k in ("base_url", "workspace_id", "remote_agent_id", "token_env_var")}


def _runtime(row):
    return {
        "hosted_mode": row["hosted_mode"],
        "pid": row["pid"],
        "started_at_ms": row["started_at_ms"],
        "uptime_sec": max(0, (now_ms() - row["started_at_ms"]) // 1000) if row["started_at_ms"] else 0,
    }


class AgentHostManager:
    def __init__(self, store, connectors, publish, *, process_factory=None):
        self.store = store
        self.twin_id = store.twin_id
        self.connectors = connectors
        self.publish = publish
        self._lifecycle_lock = asyncio.Lock()
        self._handles: dict[str, HostedHandle] = {}
        self._process_factory = process_factory
        self.probe = CapabilityProbe(store.path.parent / "runtime", store, process_factory)

    async def startup(self, ws):
        defaults = TEMPLATES.get(ws.agents.primary, {}).get("env_passthrough_defaults", [])
        self.store.bootstrap_from_workspace(ws, defaults)
        activate = self.store.reconcile_on_startup()
        await self.probe.run()
        if activate:
            await self.start("mock")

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

    def _on_error(self, message):
        self.store.record_error(MA_ID, message)
        self._state_event(MA_ID)

    def active_agent(self):
        row = self.store.running()
        if not row:
            return None
        aid = row["agent_id"]
        return {
            "id": aid,
            "display_name": NAMES[aid],
            "status": "running",
            "protocol": row["protocol"],
            "cli_mode": row["cli_mode"],
            **_runtime(row),
            "token_configured": bool(resolve_ma_token(row["ma_token_env_var"]))
            if aid == MA_ID
            else None,
            "bound_connectors": self._bound(aid, self.store.bindings()),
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
            item["token_configured"] = bool(resolve_ma_token(row["ma_token_env_var"] or MA_TOKEN_ENV))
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
            config.update(**_ma_config(row), token_configured=item["token_configured"])
        return {
            **item,
            "status": row["status"],
            "linked": linked,
            "link_config": config,
            "ma_info": ma_info,
            "runtime": _runtime(row) if row["status"] == "running" else None,
            "bound_connectors": self._bound(aid, bindings),
        }

    def _binary(self, aid, path):
        if path:
            return executable(path)
        return executable(self.probe.results[aid].path) or executable(shutil.which(BINARIES[aid]))

    def _paths(self, aid, workdir):
        folder = self.probe.folder / aid / "im_reply"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        cwd = Path(workdir) if workdir else folder
        if not cwd.is_dir() or not os.access(cwd, os.X_OK):
            raise RuntimeError("工作目录不可用")
        return folder, cwd

    async def refresh(self):
        async with self._lifecycle_lock:
            await self.probe.run()

    async def verify(self, aid, link):
        response, _ = await self._verify(aid, link)
        return response

    async def _verify(self, aid, link):
        self._agent(aid)
        cap = self.probe.results[aid]
        allowed = {"mock": ["mock"], MA_ID: ["ma_openapi"]}.get(aid, ["acp", "cli"])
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
        if protocol == "mock":
            return response, None
        if protocol == "ma_openapi":
            result = await verify_ma_connection(
                link.base_url,
                link.workspace_id,
                link.remote_agent_id,
                link.token_env_var,
                link.timeout_sec,
            )
            if not result.ok:
                raise failed(
                    result.reason,
                    token_configured=result.token_configured,
                    upstream_code=result.upstream_code,
                    upstream_trace_id=result.upstream_trace_id,
                )
            version = result.handshake.get("remote_agent", {}).get("version")
            return {
                **response,
                "token_configured": True,
                "handshake": result.handshake,
                "version": str(version or ""),
                "latency_ms": result.latency_ms,
            }, None

        started = time.monotonic()
        try:
            binary = self._binary(aid, link.binary_path)
            if not binary:
                raise failed("未找到可执行文件", stderr_tail="")
            folder, cwd = self._paths(aid, link.workdir)
            env = environment(folder, link.env_passthrough)
            item = self.probe.item(aid, binary)
            ok, help_text, stderr = await self.probe.inspect(item, cwd, env)
            if protocol == "cli":
                if not ok:
                    raise failed("CLI 版本或帮助探测失败", stderr_tail=stderr)
                if link.cli_mode not in item.supported_cli_modes:
                    raise unsupported(item.supported_cli_modes)
            else:
                await self.probe.discover_acp(item, help_text, cwd, env)
                if not item.acp_command:
                    raise failed("未检测到 ACP 启动命令", stderr_tail=stderr)
                handshake = await probe_acp_initialize(
                    [*item.acp_command, *link.command_args],
                    cwd,
                    env,
                    timeout=8,
                    process_factory=self._process_factory,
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
        return response, item.recommend()

    async def link(self, aid, link: AgentLinkInput):
        async with self._lifecycle_lock:
            self._row(aid, stopped=True)
            if aid == MA_ID and link.protocol == "ma_openapi" and not link.remote_agent_id:
                raise HostingError(422, "INVALID_AGENT_CONFIG", "链接时必须指定远端 Agent ID")
            verified, inspected = await self._verify(aid, link)
            acp_meta = {}
            ma_meta = {}
            if link.protocol in ("acp", "cli"):
                link = link.model_copy(update={"binary_path": verified["binary_path"]})
                if link.protocol == "acp":
                    acp_meta = {**verified["handshake"], "command": verified["acp_command"]}
                cap = self.probe.results[aid]
                if cap.path != link.binary_path or not cap.available or link.protocol == "acp":
                    self.probe.results[aid] = inspected
                    self.store.save_snapshots([inspected])
            elif link.protocol == "ma_openapi":
                ma_meta = verified["handshake"]
            self.store.save_link(aid, link, _mode(link), acp_meta, ma_meta)
            self._state_event(aid)
            return {"agent": self.item(aid), "handshake": verified}

    async def unlink(self, aid, force=False):
        async with self._lifecycle_lock:
            self._row(aid, stopped=True)
            status = self.probe.results[aid].status
            removed = self.store.unlink(aid, status, force)
            for cid in removed:
                self._binding_event(cid, None, aid)
            self._state_event(aid)
            return {"ok": True, "agent_id": aid, "status": status, "unbound_connectors": removed}

    async def _launch(self, row):
        aid = row["agent_id"]
        if row["protocol"] == "mock":
            return MockBackend()
        if row["protocol"] == "ma_openapi":
            config = _ma_config(row)
            ready = await verify_ma_connection(**config, timeout_sec=row["timeout_sec"], readiness=True)
            if not ready.ok:
                raise RuntimeError(ready.reason)
            return MAOpenAPIClient(
                **config,
                max_turns=row["max_turns"],
                timeout_sec=row["timeout_sec"],
                on_action=self._on_action,
                on_error=self._on_error,
                use_sse=os.getenv("TWINFORGE_MA_SSE") == "1",
            )
        binary = self._binary(aid, row["binary_path"])
        if not binary:
            raise RuntimeError("未找到可执行文件")
        folder, cwd = self._paths(aid, row["workdir"])
        settings = AgentSettings(
            model=row["model"],
            effort=row["reasoning_effort"],
            max_turns=row["max_turns"],
            timeout_sec=row["timeout_sec"],
        )
        if row["protocol"] == "acp":
            args = row["acp_meta"].get("command") or self.probe.results[aid].acp_command
            if not args:
                raise RuntimeError("缺少 ACP 启动命令，请重新验证链接")
            transport = ACPClient(
                [binary, *args[1:], *row["command_args"]],
                cwd,
                environment(folder, row["env_passthrough"]),
                settings,
                name=aid,
                process_factory=self._process_factory,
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
                on_rotate=lambda pid: self._rotation(aid, pid),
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
            self.store.set_state(aid, "running", pid=pid, started_at_ms=handle.started_at_ms)
            self._state_event(aid)
        handle.monitor_task = asyncio.create_task(self._watch(aid, handle))

    async def _watch(self, aid, handle):
        transport = handle.transport
        proc = transport.worker
        code = await proc.wait() if proc else None
        async with self._lifecycle_lock:
            if (
                self._handles.get(aid) is not handle
                or handle.stopping
                or getattr(transport, "rotating", False)
                or (transport.worker and transport.worker is not proc)
            ):
                return
            await self._release(aid)
            self.store.set_state(aid, "error", error=f"托管进程意外退出（退出码 {code}）")
            self._state_event(aid)

    async def start(self, aid, switch=False):
        async with self._lifecycle_lock:
            row = self._row(aid, linked=True)
            running = self.store.running()
            previous = running["agent_id"] if running else None
            same = previous == aid
            if previous and not same:
                if not switch:
                    raise TwinAgentAlreadyRunningError(self.twin_id, previous, NAMES[previous], aid)
                await finish(self._stop(previous))
            if not same:
                transport = None
                try:
                    transport = await self._launch(row)
                    handle = HostedHandle(transport, now_ms())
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
                if pid:
                    handle.monitor_task = asyncio.create_task(self._watch(aid, handle))
                self._state_event(aid)
            return {
                "ok": True,
                "twin_id": self.twin_id,
                "already_running": same,
                "switched_from": previous if not same else None,
                "agent": self.item(aid),
            }

    async def _release(self, aid):
        handle = self._handles.pop(aid, None)
        if not handle:
            return
        handle.stopping = True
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
        async with self._lifecycle_lock:
            row = self._row(aid, linked=True)
            if row["status"] != "linked_stopped":
                await finish(self._stop(aid))
            return {"ok": True, "twin_id": self.twin_id, "agent": self.item(aid)}

    async def shutdown(self):
        async with self._lifecycle_lock:
            for aid in list(self._handles):
                await finish(self._stop(aid))

    async def generate(self, aid, request):
        handle = self._handles.get(aid)
        if not handle or handle.stopping or request.workspace_id != self.twin_id:
            raise RuntimeError("绑定 Agent 未运行")
        start = time.monotonic()
        task = asyncio.create_task(handle.transport.generate(request))
        handle.requests.add(task)
        try:
            result = await task
            if handle.stopping or (result.action == "reply" and not result.reply_text.strip()):
                raise RuntimeError("托管已停止或回复为空")
            result.latency_ms = round((time.monotonic() - start) * 1000)
            return result
        finally:
            handle.requests.discard(task)

    def resolve_route(self, cid, bindings=None):
        self._connector(cid)
        row = (bindings if bindings is not None else self.store.bindings()).get(cid, {})
        aid = row.get("agent_id")
        reason = None
        if not aid:
            reason = "UNBOUND_CONNECTOR"
        elif row["agent_status"] != "running" or aid not in self._handles:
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
        async with self._lifecycle_lock:
            return self._change_bindings(ids, aid, reassign, remove)
