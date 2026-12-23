"""Bounded reads and private atomic writes for registry and agent files."""

import json
import os
import secrets
import stat
from collections import deque
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from twinforge.storage import HostingError

MAX_AGENT_CONFIG = 8 * 1024 * 1024


def _check_hops(path: Path, root: Path, resolved: Path, original_root: Path):
    # resolve() alone hides hops that leave the root and re-enter it. On Python
    # 3.13 non-strict resolution can also leave a cyclic link unresolved.
    def from_root(node):
        # The trusted home itself can be an alias of its canonical location.
        if node.is_relative_to(original_root):
            return node.relative_to(original_root)
        return node.relative_to(root)

    remaining = deque(from_root(path.absolute()).parts)
    current = root
    hops = 0
    while remaining:
        part = remaining.popleft()
        if part == "..":  # Only possible inside a link's relative destination.
            if current == root:
                raise ValueError
            current = current.parent
            continue
        node = current / part
        if not node.is_symlink():
            current = node
            continue
        hops += 1
        if hops > 40:
            raise ValueError
        dest = node.readlink()
        if dest.is_absolute():
            dest = from_root(dest)
            current = root
        remaining.extendleft(reversed(dest.parts))
    if current != resolved:
        raise ValueError


def guard(
    path: Path,
    code="INVALID_MCP_CONFIG",
    *,
    allow_symlink_under: Path | None = None,
    excluded_roots: tuple[Path, ...] = (),
) -> Path:
    try:
        if ".." in path.parts:
            raise ValueError
        if allow_symlink_under is None:
            if any(p.is_symlink() for p in (path, *path.parents)):
                raise ValueError
            resolved = path
        else:
            if ".." in allow_symlink_under.parts:
                raise ValueError
            root = allow_symlink_under.resolve(strict=False)
            resolved = path.resolve(strict=False)
            if root == root.parent or resolved == root or not resolved.is_relative_to(root):
                raise ValueError
            guard(root, code)
            _check_hops(path, root, resolved, allow_symlink_under.absolute())
        if any(resolved.absolute().is_relative_to(folder.resolve()) for folder in excluded_roots):
            raise ValueError
        return resolved
    except (ValueError, RuntimeError, OSError):
        raise HostingError(422, code, "文件或父目录包含不安全的符号链接或路径") from None


def _open_parent(target: Path, create: bool) -> int:
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_PATH", os.O_RDONLY)
    parent = os.open(target.anchor, flags)
    try:
        for part in target.parts[1:-1]:
            try:
                child = os.open(part, flags, dir_fd=parent)
            except FileNotFoundError:
                if not create:
                    raise
                with suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=parent)
                child = os.open(part, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        return parent
    except BaseException:
        os.close(parent)
        raise


@contextmanager
def open_target(
    path, *, create=False, code="INVALID_MCP_CONFIG", allow_symlink_under=None, excluded_roots=()
):
    # Resolve permitted aliases once. Never follow links while opening that canonical
    # path, even when another process replaces a directory after guard() returns.
    target = guard(
        path, code, allow_symlink_under=allow_symlink_under, excluded_roots=excluded_roots
    ).absolute()
    try:
        parent = _open_parent(target, create)
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) and not create:
            yield None
            return
        raise HostingError(422, code, "目标文件的父目录异常") from None
    try:
        yield _Target(parent, target.name, code, allow_symlink_under is not None)
    finally:
        os.close(parent)


@dataclass
class _Target:
    parent: int
    name: str
    code: str
    agent_config: bool
    written: os.stat_result | None = None

    def read(self, limit, *, private=False):
        def opener(name, flags):
            return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.parent)

        try:
            with open(self.name, "rb", opener=opener) as handle:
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
            raise HostingError(422, self.code, "文件大小、类型或权限异常，请检查本机配置") from None

    def _stat(self):
        try:
            info = os.stat(self.name, dir_fd=self.parent, follow_symlinks=False)
        except FileNotFoundError:
            return None
        except OSError:
            raise HostingError(422, self.code, "无法检查目标文件") from None
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or (self.agent_config and info.st_size > MAX_AGENT_CONFIG)
        ):
            raise HostingError(422, self.code, "目标文件大小、类型或路径异常")
        return info

    def _replace(self, data):
        name = f".twinforge-{secrets.token_hex(16)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(name, flags, 0o600, dir_fd=self.parent)
        try:
            with os.fdopen(fd, "wb") as tmp:
                tmp.write(data)
                tmp.flush()
                os.fsync(tmp.fileno())
                installed = os.fstat(tmp.fileno())
            os.replace(name, self.name, src_dir_fd=self.parent, dst_dir_fd=self.parent)
            return installed
        except BaseException:
            with suppress(FileNotFoundError):
                os.unlink(name, dir_fd=self.parent)
            raise

    def write(self, data):
        self._stat()
        if self.agent_config and len(data) > MAX_AGENT_CONFIG:
            raise HostingError(422, self.code, "本机配置文件过大")
        try:
            self.written = self._replace(data)
        except OSError:
            raise HostingError(422, self.code, "无法写入目标文件") from None

    def verify(self, expected):
        current = self._stat()
        if not current or not os.path.samestat(current, expected):
            raise HostingError(422, self.code, "本机 MCP 配置目标已改变")

    def rollback(self, previous):
        # Only undo the file installed by this transaction, in its original directory.
        self.verify(self.written)
        if previous is None:
            os.unlink(self.name, dir_fd=self.parent)
        else:
            self.write(previous)


def read_bytes(
    path,
    limit=256 * 1024,
    *,
    private=False,
    code="INVALID_MCP_CONFIG",
    allow_symlink_under=None,
    excluded_roots=(),
):
    if private and allow_symlink_under is not None:
        raise HostingError(422, code, "私密文件不能允许符号链接")
    with open_target(
        path, code=code, allow_symlink_under=allow_symlink_under, excluded_roots=excluded_roots
    ) as target:
        return target.read(limit, private=private) if target else None


def write_bytes(path, data, *, allow_symlink_under=None, excluded_roots=()):
    with open_target(
        path, create=True, allow_symlink_under=allow_symlink_under, excluded_roots=excluded_roots
    ) as target:
        target.write(data)


def encode(data):
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode()
