"""One private, endpoint-bound MA credential per workspace and Agent instance."""

import os
from contextlib import contextmanager
from pathlib import Path

from pydantic import Field, SecretStr, TypeAdapter

from twinforge.config import Config, Slug
from twinforge.registry.files import open_target, read_bytes
from twinforge.registry.mcp_secrets import MAX_BYTES, Vault
from twinforge.storage import HostingError

MA_ID = "qwenwork-ma"


def invalid_token():
    return HostingError(422, "INVALID_MA_TOKEN", "无法读写本机 MA Token，请检查密钥、文件及权限")


class SavedToken(Config):
    base_url: str
    token: SecretStr = Field(repr=False, exclude=True)


class MATokenStore:
    def __init__(self, home: Path, folder: Path, agent_id: str = MA_ID):
        self.vault = Vault(home, folder)
        self.context = ["ma_token", agent_id]
        self.path = folder / "ma_tokens" / TypeAdapter(Slug).validate_python(agent_id) / "ma_token.enc"

    def read(self) -> SavedToken | None:
        try:
            raw = read_bytes(self.path, private=True)
            if raw is None:
                return None
            saved = SavedToken.model_validate(self.vault.open(self.context, raw))
            if not saved.token:
                raise invalid_token()
            return saved
        except (HostingError, ValueError, OSError):
            raise invalid_token() from None

    @contextmanager
    def change(self, token: SecretStr | None, base_url: str = ""):
        """Keep the previous ciphertext until the synchronous link transaction commits."""
        with open_target(self.path, create=token is not None, code="INVALID_MA_TOKEN") as target:
            before = target.read(MAX_BYTES, private=True) if target else None
            if token is None and before is None:
                yield
                return
            try:
                if token is None:
                    os.unlink(target.name, dir_fd=target.parent)
                else:
                    payload = {"base_url": base_url, "token": token.get_secret_value()}
                    ciphertext = self.vault.seal(self.context, payload).encode()
                    if len(ciphertext) > MAX_BYTES:
                        raise invalid_token()
                    target.write(ciphertext)
            except (HostingError, ValueError, OSError):
                raise invalid_token() from None
            try:
                yield
            except BaseException:
                if token is None:
                    target.write(before)
                else:
                    target.rollback(before)
                raise
