"""Bounded reads and private atomic writes for registry and agent files."""

import json
import os
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile

from twinforge.storage import HostingError


def guard(path: Path, code="INVALID_MCP_CONFIG"):
    if ".." in path.parts or any(p.is_symlink() for p in (path, *path.parents)):
        raise HostingError(422, code, "文件或父目录不能包含符号链接或上级路径")


def read_bytes(path, limit=256 * 1024, *, private=False, code="INVALID_MCP_CONFIG"):
    guard(path, code)
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            info = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or (private and info.st_mode & 0o077)
            ):
                raise ValueError
            data = handle.read(limit + 1)
            if len(data) > limit:
                raise ValueError
            return data
    except FileNotFoundError:
        return None
    except (ValueError, OSError):
        raise HostingError(422, code, "文件大小、类型或权限异常，请检查本机配置") from None


def write_bytes(path, data):
    guard(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            name.replace(path)
        finally:
            name.unlink(missing_ok=True)


def encode(data):
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode()
