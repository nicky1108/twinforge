"""Encrypted, scope- and endpoint-bound private MCP values."""

import json
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from pydantic import Field

from twinforge.config import digest
from twinforge.knowledge.ec_secrets import ECSecrets
from twinforge.storage import HostingError

from .files import encode, read_bytes, write_bytes

MAX_BYTES = 256 * 1024


def invalid(message="请检查 MCP 配置、鉴权信息及本机文件权限"):
    return HostingError(422, "INVALID_MCP_CONFIG", message)


class McpSecrets(ECSecrets):
    bearer_token: str = Field("", repr=False)

    def private_values(self):
        return super().private_values() | ({self.bearer_token} if self.bearer_token else set())

    def outbound(self, policy):
        values = super().outbound(policy)
        if policy.auth_type == "bearer" and self.bearer_token:
            values["Authorization"] = "Bearer " + self.bearer_token
        return values


def binding(entry):
    return digest(entry.url, entry.auth_type, entry.api_key_header.lower())


class Vault:
    def __init__(self, home: Path, folder: Path):
        self.key = home / "mcp_secrets.key"
        self.folder = folder
        self.path = folder / "mcp_secrets.enc.json"
        self.namespace = str(folder.relative_to(home))

    def cipher(self, create=False):
        data = read_bytes(self.key, private=True)
        if data is None and create:
            try:
                with os.fdopen(
                    os.open(self.key, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb"
                ) as f:
                    f.write(Fernet.generate_key())
            except FileExistsError:
                pass
            data = read_bytes(self.key, private=True)
        if not data:
            raise invalid("本机加密密钥缺失")
        try:
            return Fernet(data)
        except ValueError:
            raise invalid() from None

    def seal(self, context, data):
        token = self.cipher(True).encrypt(encode([self.namespace, context, data])).decode()
        return token

    def open(self, context, token):
        try:
            namespace, saved, payload = json.loads(self.cipher().decrypt(token))
            if saved != context or namespace != self.namespace:
                raise invalid()
            return payload
        except (InvalidToken, TypeError, ValueError, RecursionError):
            raise invalid("本机凭据损坏或绑定不匹配，请重新配置") from None

    def records(self):
        raw = read_bytes(self.path, private=True)
        if raw is None:
            return {}
        try:
            data = json.loads(raw)
            if data["version"] == 1 and isinstance(data["entries"], dict):
                return data["entries"]
        except (KeyError, ValueError, TypeError, RecursionError):
            pass
        raise invalid()

    def read(self, entry):
        item = self.records().get(entry.id)
        if item is None and not (entry.secret_configured or entry.headers):
            return McpSecrets()
        if not isinstance(item, dict) or item.get("binding") != binding(entry):
            raise invalid("凭据与当前服务地址或鉴权方式不匹配")
        values = self.open([entry.id, binding(entry)], item.get("ciphertext"))
        return McpSecrets.model_validate(values)

    def write(self, uid, entry=None, values=None):
        records = self.records()
        if values and values.private_values():
            key = binding(entry)
            if uid in records and self.read(entry) == values:
                return
            records[uid] = {
                "binding": key,
                "ciphertext": self.seal([uid, key], values.model_dump(exclude={"binding", "version"})),
            }
        elif records.pop(uid, None) is None:
            return
        raw = encode({"version": 1, "entries": records})
        if len(raw) > MAX_BYTES:
            raise invalid("本机凭据总量超限")
        write_bytes(self.path, raw)
