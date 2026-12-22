"""Short-lived, read-only enterprise lookups. No EC credentials enter an agent session."""

import asyncio
import json
import re
from dataclasses import dataclass, field

from twinforge.privacy import redact_credentials
from twinforge.storage import HostingError

from .ec_oauth import NETWORK_ERRORS
from .ec_probe import AuthRequired, run_session
from .ec_secrets import EnterpriseContextUpdate, merge_config
from .enterprise_context import classify_tool_policy
from .guard import is_sensitive_hr_topic
from .live_space import _CHAT, _clean


@dataclass(frozen=True)
class ECPrefetchResult:
    status: str
    block: str = field(default="", repr=False)


def ec_query(text):
    if is_sensitive_hr_topic(text):
        return ""
    query = " ".join(_clean(redact_credentials(text)).split())
    compact = re.sub(r"[\W_]+", "", query)
    if len(compact) < 2 or _CHAT.fullmatch(compact):
        return ""
    return query[:2000]


def _arguments(name, schema, query, nested):
    if not isinstance(schema, dict):
        return None
    props = schema.get("properties", {})
    required = schema.get("required", [])
    if not isinstance(props, dict) or not isinstance(required, list):
        return None
    if name == "context_graph_ask" or (nested and "payload" in props):
        payload = props.get("payload", {})
        if not isinstance(payload, dict) or payload.get("type", "object") != "object":
            return None
        fields = payload.get("required", [])
        if not isinstance(fields, list) or any(k not in ("query", "force_phase2") for k in fields):
            return None
        args = {"payload": {"query": query, "force_phase2": False}}
    else:
        args = {}
        for key in ("query", "q", "question", "keyword", "text", "input"):
            if (
                isinstance(props.get(key), dict)
                and props[key].get("type", "string") == "string"
                and all(k == key for k in required)
            ):
                args[key] = query
                break
    if not args or any(not isinstance(k, str) or k not in args for k in required):
        return None
    return args


def _result_text(result, hidden):
    if result.get("isError"):
        return ""
    content = result.get("content")
    parts = []
    if isinstance(content, list):
        parts = [
            c["text"]
            for c in content
            if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str)
        ]
    if isinstance(result.get("structuredContent"), dict):
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    text = "\n".join(parts).strip()
    if not text or is_sensitive_hr_topic(text):
        return ""
    text = redact_credentials(redact_credentials(text, sorted(hidden, key=len, reverse=True)))
    text = re.sub(r"[\x00-\x09\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", " ", text).strip()
    if not text or is_sensitive_hr_topic(text):
        return ""
    return ("【企业上下文检索命中】\n" + text)[:4500]


class ECMCPClient:
    def __init__(self, policy, secrets, oauth, *, current=lambda: True):
        self.policy = policy
        self.secrets = secrets
        self.oauth = oauth
        self.current = current
        self.calls_used = 0

    def _allowed(self, query):
        policy = self.policy
        return (
            self.current()
            and policy.enabled
            and bool(policy.server_url)
            and bool(query)
            and self.calls_used < min(5, policy.max_calls_per_reply)
            and policy.server_name in policy.allowed_mcp_servers
            and policy.server_name not in policy.denied_mcp_servers
            and policy.server_name.lower() != "contextui"
            and not is_sensitive_hr_topic(query)
        )

    async def prefetch(self, text):
        query = ec_query(text)
        policy = self.policy
        if not self._allowed(query):
            return ECPrefetchResult("skipped")
        if policy.auth_type == "api_key" and not self.secrets.outbound(policy):
            return ECPrefetchResult("not_configured")

        async def retrieve(session, tools):
            hidden = session.hidden | self.secrets.private_values()
            cleaned = redact_credentials(query, sorted(hidden, key=len, reverse=True))
            for tool in sorted(tools, key=lambda tool: tool["name"] != policy.preferred_tool):
                name = tool["name"]
                if not self._allowed(cleaned):
                    break
                if (
                    classify_tool_policy(name, policy, server=policy.server_name)["policy_status"]
                    != "allowed"
                ):
                    continue
                args = _arguments(
                    name, session.schemas.get(name), cleaned, policy.require_nested_payload_query
                )
                if not args:
                    continue
                self.calls_used += 1
                result = await session.rpc(
                    "tools/call", {"name": name, "arguments": args}, session.next_id
                )
                session.next_id += 1
                block = _result_text(result, hidden)
                if block and self.current():
                    return ECPrefetchResult("hit", block)
            return ECPrefetchResult("empty")

        try:
            async with asyncio.timeout(6):
                return await run_session(policy, self.secrets, self.oauth, retrieve=retrieve)
        except AuthRequired:
            return ECPrefetchResult("needs_reauth")
        except (*NETWORK_ERRORS, HostingError):
            return ECPrefetchResult("unreachable")


class ECContextService:
    def __init__(self, ws, secrets, oauth):
        self.ws = ws
        self.secrets = secrets
        self.oauth = oauth

    async def prefetch(self, text, *, policy, zone):
        generation = self.oauth.generation

        def current():
            return self.ws.enterprise_context == policy and self.oauth.generation == generation

        if not current() or not policy.enabled or not policy.server_url or not ec_query(text):
            return ECPrefetchResult("skipped")
        try:
            # Recheck the API key/header binding even if the workspace was edited outside the UI.
            _, values = merge_config(policy, EnterpriseContextUpdate(), self.secrets.read())
        except (HostingError, ValueError):
            return ECPrefetchResult("not_configured")
        return await ECMCPClient(policy, values, self.oauth, current=current).prefetch(text)
