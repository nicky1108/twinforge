"""Generic MCP discovery. No tool execution or EC-specific tool policy."""

import asyncio
import json
import os
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import httpx

from twinforge.agents.acp import sanitize, spawn, stop_process
from twinforge.config import resolve
from twinforge.knowledge.ec_http import ProtocolError, UnsafeEndpoint
from twinforge.knowledge.ec_probe import AuthRequired, Discovery, run_session
from twinforge.storage import HostingError, now_ms

STDIO_TIMEOUT = 8


def policy(entry):
    return SimpleNamespace(
        server_url=entry.url,
        transport=entry.transport.replace("-", "_"),
        auth_type=entry.auth_type,
        api_key_header=entry.api_key_header,
    )


class McpDiscovery(Discovery):
    discover_auth_on_rejection = True

    def tool_policy(self, name):
        return {}

    def __init__(self, transport, policy, secrets):
        super().__init__(transport, policy, secrets)
        self.hidden.update(secrets.private_values())


class StdioDiscovery(McpDiscovery):
    def __init__(self, proc, values):
        self.proc = proc
        self.values = values
        self.events = True
        self.hidden = set(filter(None, values.values()))
        self.schemas = {}
        self.remaining = 256 * 1024
        self.buffer = bytearray()

    def clean(self, text):
        return super().clean(sanitize(text, self.values))

    async def rpc(self, method, params, request_id=None):
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if request_id is not None:
            payload["id"] = request_id
        self.proc.stdin.write(json.dumps(payload).encode() + b"\n")
        await self.proc.stdin.drain()
        if request_id is None:
            return
        while True:
            while b"\n" not in self.buffer:
                chunk = await self.proc.stdout.read(min(8192, self.remaining + 1))
                self.remaining -= len(chunk)
                if not chunk or self.remaining < 0:
                    raise ProtocolError
                self.buffer.extend(chunk)
            line, _, self.buffer = self.buffer.partition(b"\n")
            reply = json.loads(line)
            if not isinstance(reply, dict):
                raise ProtocolError
            if "id" not in reply and "method" in reply:
                continue
            if (
                reply.get("id") != request_id
                or "error" in reply
                or not isinstance(reply.get("result"), dict)
            ):
                raise ProtocolError
            return reply["result"]


async def stdio(entry):
    values = {k: resolve(v) for k, v in entry.env_refs.items()}
    with TemporaryDirectory(prefix="twinforge-mcp-") as folder:
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TZ")}
        env.update(values, HOME=folder, TMPDIR=folder)
        proc = await spawn(
            [entry.command, *entry.args],
            folder,
            env,
            stderr=asyncio.subprocess.DEVNULL,
            private_files=True,
        )
        try:
            return await StdioDiscovery(proc, values).tools()
        finally:
            await stop_process(proc, graceful=False)


async def probe(entry, values, oauth=None):
    start = time.monotonic()
    result = {"ok": False, "tools": []}
    try:
        local = entry.transport == "stdio"
        async with asyncio.timeout(STDIO_TIMEOUT if local else 12):
            items = (
                await stdio(entry)
                if local
                else await run_session(policy(entry), values, oauth, discovery=McpDiscovery)
            )
        result.update(ok=True, tools=items)
        status, message = "connected", f"连接成功，发现 {len(items)} 个工具"
    except AuthRequired as auth:
        result.update(oauth_discovery=auth.discovery)
        status, message = (
            ("needs_reauth", "请先完成 OAuth 授权")
            if entry.auth_type == "oauth"
            else ("auth_failed", "服务拒绝了鉴权信息，请检查鉴权方式及请求头")
        )
    except UnsafeEndpoint:
        status, message = "unsafe_endpoint", "已拦截不安全的地址、域名解析或跳转"
    except (TimeoutError, httpx.TimeoutException):
        status, message = "unreachable", "检测超时，请检查服务状态"
    except (OSError, httpx.HTTPError, HostingError):
        status, message = "unreachable", "连接失败，请检查命令、服务地址或本机授权状态"
    except (ValueError, RecursionError, httpx.InvalidURL):
        status, message = "protocol_error", "响应无效或超出限制，请检查传输方式"
    return {
        **result,
        "message": message,
        "probe_status": status,
        "latency_ms": int(1000 * (time.monotonic() - start)),
        "checked_at_ms": now_ms(),
    }
