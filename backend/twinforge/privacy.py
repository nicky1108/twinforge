"""Minimise accidental credential disclosure at input and output boundaries."""

import os
import re

PRIVATE_CONFIG_FILES = frozenset(
    {
        "reply_grants.json",
        "reply_emotions.json",
        "mcp_secrets.enc.json",
        "mcp_secrets.key",
        "ma_token.enc",
        "ec_oauth.json",
        "ec_secrets.json",
        "mcp_config.json",
        "mcp_oauth_tokens.json",
    }
)

# This is a secondary filter. Platform credentials themselves never enter user payloads.
_SECRET_NAME = r"[a-z0-9_-]{0,64}(?:token|secret|cookie|api[_-]?key|password|authorization)"
_SENSITIVE = re.compile(
    r"(?i)\b(?:bearer\s+[^\s,;]+|(?:sk-|xox[bp]-)[a-z0-9_-]{8,}|"
    r"(?:gh[pousr]_|github_pat_)[a-z0-9_]{12,}|eyJ[\w-]+\.[\w-]+\.[\w-]+|"
    + _SECRET_NAME
    + r"""["']?\s*[:=]\s*(?:"[^"\r\n]*"|'[^'\r\n]*'|(?:bearer\s+|basic\s+)?[^\s,;"']+))"""
    r"|(?<!\d)1[3-9]\d{9}(?!\d)"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
)
_CREDENTIAL = re.compile(_SECRET_NAME, re.IGNORECASE)


def redact(text: str) -> str:
    return _SENSITIVE.sub("[已脱敏]", text)


def credential_values():
    """For filtering echoes only. Never pass these values to a subprocess."""
    return {k: v for k, v in os.environ.items() if len(v) >= 6 and _CREDENTIAL.fullmatch(k)}


def credential_field(key):
    return bool(_CREDENTIAL.fullmatch(key))


def redact_credentials(text: str, secrets=None) -> str:
    for secret in credential_values().values() if secrets is None else secrets:
        text = text.replace(secret, "[已脱敏]")
    return redact(text)


def scopes(zone):
    if zone == "owner_self":
        return ("owner_only", "workspace_internal", "external_safe")
    if zone in ("internal_dm", "internal_group"):
        return ("workspace_internal", "external_safe", None)
    return ("external_safe", None, None)
