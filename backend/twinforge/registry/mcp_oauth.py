"""Reuse EC discovery, PKCE, dynamic registration and refresh with a private per-service store."""

import asyncio
import json
from weakref import WeakValueDictionary

from twinforge.knowledge.ec_oauth import ECOAuthManager, ECOAuthStoreData
from twinforge.storage import now_ms

from .files import read_bytes, write_bytes
from .mcp_secrets import MAX_BYTES, invalid

CALLBACK = "/api/registry/mcp/oauth/callback"
# Global registrations share the same file and refresh cycle across workspaces.
_locks = WeakValueDictionary()


class McpOAuthManager(ECOAuthManager):
    callback = CALLBACK

    def __init__(self, vault, uid, workspace, **options):
        super().__init__(vault.folder / "mcp_oauth", **options)
        self.path = self.folder / f"{uid}.json"
        self._refresh_lock = _locks.setdefault(self.path, asyncio.Lock())
        self.vault = vault
        self.context = ["oauth", uid]
        self.workspace = workspace
        self.owners = {}

    def _read(self):
        raw = read_bytes(self.path, private=True)
        if raw is None:
            return ECOAuthStoreData()
        try:
            payload = self.vault.open(self.context, json.loads(raw))
            self.owners = payload.pop("owners", {})
            return ECOAuthStoreData.model_validate(payload)
        except (ValueError, RecursionError):
            raise invalid("本机 OAuth 状态异常，请清除后重新授权") from None

    def _write(self, data):
        read_bytes(self.path, private=True)
        data.pending = [p for p in data.pending if p.expires_at_ms > now_ms()]
        if not (data.client or data.token or data.pending or data.last_error):
            self.path.unlink(missing_ok=True)
            return
        data.updated_at_ms = now_ms()
        owners = {p.state: self.owners.get(p.state, self.workspace) for p in data.pending}
        raw = json.dumps(
            self.vault.seal(self.context, {**data.model_dump(), "owners": owners})
        ).encode()
        if len(raw) > MAX_BYTES:
            raise invalid("OAuth 状态过大")
        write_bytes(self.path, raw)
