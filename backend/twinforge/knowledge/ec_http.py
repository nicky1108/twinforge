"""Credential-isolated, bounded HTTP for EC OAuth and MCP."""

import asyncio
import ipaddress
import json
import re
import socket
from contextlib import asynccontextmanager
from urllib.parse import urljoin, urlsplit

import httpx

from twinforge.config import validate_mcp_endpoint

INITIALIZE = {
    "protocolVersion": "2025-03-26",
    "capabilities": {},
    "clientInfo": {"name": "TwinForge", "version": "1.6"},
}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class ProtocolError(ValueError):
    pass


class UnsafeEndpoint(Exception):
    pass


async def _private_trace(event, info):
    # httpcore logs response headers (which can reflect secrets) and exception text at DEBUG.
    # Remove those trace fields on this request only, leaving the actual response untouched.
    if event.endswith((".complete", ".failed")):
        info.clear()


def _public(ip):
    address = ipaddress.ip_address(ip)
    if isinstance(address, ipaddress.IPv6Address) and (
        address.ipv4_mapped
        or address.sixtofour
        or address.teredo
        or address not in ipaddress.ip_network("2000::/3")
    ):
        return False
    return address.is_global and not (
        address.is_multicast or address.is_reserved or address.is_loopback or address.is_link_local
    )


async def _resolve(url: str):
    try:
        validate_mcp_endpoint(url)
        target = httpx.URL(url)
        host = target.raw_host.decode("ascii")
        if not host or host.lower() != urlsplit(url).hostname:
            raise UnsafeEndpoint
        if host in LOOPBACK:
            return "::1" if host == "::1" else "127.0.0.1"
        addresses = await asyncio.get_running_loop().getaddrinfo(
            host, target.port or 443, type=socket.SOCK_STREAM
        )
        if not addresses or not all(_public(row[4][0]) for row in addresses):
            raise UnsafeEndpoint
        return str(ipaddress.ip_address(addresses[0][4][0]))
    except (ValueError, httpx.InvalidURL, UnicodeError):
        raise UnsafeEndpoint from None


def _same_origin(base, value, *, session=False):
    if not value or len(value) > 2048 or re.search(r"[\s\\#\x00-\x1f]", value):
        raise UnsafeEndpoint
    try:
        dest = urljoin(base, value)
        path, sep, query = dest.partition("?")
        validate_mcp_endpoint(path)
        if sep and not (
            session and re.fullmatch(r"(?i)session(?:_?id)?=[A-Za-z0-9._~%+-]{1,512}", query)
        ):
            raise UnsafeEndpoint
        original = httpx.URL(base)
        url = httpx.URL(dest)
        if url.scheme != original.scheme or url.netloc != original.netloc:
            raise UnsafeEndpoint
        return dest
    except (ValueError, httpx.InvalidURL):
        raise UnsafeEndpoint from None


def safe_transport():
    return httpx.AsyncHTTPTransport(trust_env=False, verify=True)


@asynccontextmanager
async def pinned_request(transport, target, *, peer=None, headers=None, payload=None, form=None):
    # Only the MCP session reuses a peer, after checking the target is same-origin.
    peer = peer or await _resolve(target)
    url = httpx.URL(target)
    req = httpx.Request(
        "POST" if payload is not None or form is not None else "GET",
        url.copy_with(host=peer),
        headers={
            "Accept": "application/json",
            **(headers or {}),
            "Host": url.netloc.decode("ascii"),
            "Accept-Encoding": "identity",
        },
        json=payload,
        data=form,
        extensions={
            "sni_hostname": url.raw_host.decode("ascii"),
            "timeout": httpx.Timeout(8, connect=5).as_dict(),
            "trace": _private_trace,
        },
    )
    # Avoid ambient auth, cookies, proxy settings and request-URL logging.
    response = await transport.handle_async_request(req)
    try:
        if 300 <= response.status_code < 400:
            raise UnsafeEndpoint
        yield response
    finally:
        await response.aclose()


async def _chunks(response, limit):
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise ProtocolError
    if response.is_stream_consumed:  # In-memory transports may return pre-buffered responses.
        limit[0] -= len(response.content)
        if limit[0] < 0:
            raise ProtocolError
        yield response.content
        return
    async for chunk in response.aiter_raw():
        limit[0] -= len(chunk)
        if limit[0] < 0:
            raise ProtocolError
        yield chunk


async def _json(response, limit):
    data = bytearray()
    async for chunk in _chunks(response, limit):
        data.extend(chunk)
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ProtocolError
    return result


async def _events(response, limit):
    pending = bytearray()
    event, data = "", []
    async for chunk in _chunks(response, limit):
        pending.extend(chunk)
        lines = pending.split(b"\n")
        pending = lines.pop()
        for raw in lines:
            line = raw.rstrip(b"\r").decode("utf8")
            if not line:
                if data:
                    yield event, "\n".join(data)
                event, data = "", []
            else:
                field, _, value = line.partition(":")
                if field == "event":
                    event = value.lstrip(" ")
                elif field == "data":
                    data.append(value.lstrip(" "))


async def _event_reply(events, request_id):
    async for event, data in events:
        if event not in ("message", ""):
            continue
        response = json.loads(data)
        if isinstance(response, dict) and response.get("id") == request_id:
            return response
    raise ProtocolError
