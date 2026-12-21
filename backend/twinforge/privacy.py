"""Minimise accidental credential disclosure at input and output boundaries."""

import re

# This is a secondary filter. Platform credentials themselves never enter user payloads.
_SENSITIVE = re.compile(
    r"(?i)\b(?:bearer\s+[^\s,;]+|(?:sk-|xox[bp]-)[a-z0-9_-]{8,}|"
    r"(?:cookie|(?:access[_-]?)?token|app[_-]?secret|api[_-]?key|password)[\"']?\s*[:=]\s*[\"']?[^\s,;\"']+)"
    r"|(?<!\d)1[3-9]\d{9}(?!\d)"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
)


def redact(text: str) -> str:
    return _SENSITIVE.sub("[已脱敏]", text)
