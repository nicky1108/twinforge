"""Validate local graph roots before browsing, indexing, creating or writing them."""

import os
from pathlib import Path

from twinforge.config import sample_graph
from twinforge.connectors.cli_manager import real_user_home
from twinforge.privacy import credential_values, redact
from twinforge.storage import HostingError

from . import FOLDERS

VAULT_SKELETON_DIRS = (*FOLDERS, "graph")
FORBIDDEN_EXACT_DIRS = tuple(
    map(Path, ("/", "/Users", "/home", "/Volumes", "/tmp", "/private/tmp", "/var", "/private/var"))
)
FORBIDDEN_SYSTEM_SUBTREES = tuple(
    map(
        Path,
        (
            "/System",
            "/usr",
            "/bin",
            "/sbin",
            "/etc",
            "/private/etc",
            "/Library",
            "/Applications",
            "/proc",
            "/sys",
            "/dev",
            "/boot",
            "/root",
            "/run",
            "/lib",
            "/lib64",
            "/var/db",
            "/var/log",
            "/var/run",
            "/var/lib",
            "/var/root",
            "/private/var/db",
            "/private/var/log",
            "/private/var/run",
            "/private/var/lib",
            "/private/var/root",
        ),
    )
)
FORBIDDEN_HOME_SUBDIRS = (
    ".ssh",
    ".gnupg",
    ".aws",
    ".kube",
    ".docker",
    ".config",
    ".dws",
    ".lark-cli",
    ".twinforge",
    ".npm",
    ".cache",
    "Library",
)


def is_sample_graph(path: Path) -> bool:
    return path.resolve() == sample_graph().resolve()


def invalid(message="请选择安全的本地目录"):
    return HostingError(400, "INVALID_VAULT_PATH", message)


def _resolve(raw, settings_home):
    value = str(raw)
    if any(c in value for c in "\x00\n\r") or redact(value) != value:
        raise invalid()
    value = value.strip()
    if not value.startswith(("/", "~/")) and value != "~":
        raise invalid("请输入绝对路径或 ~/ 开头的目录")
    try:
        path = Path(value).expanduser()
        if not path.is_absolute() or ".." in path.parts:
            raise invalid()
        for part in (path, *path.parents):
            if part.is_symlink():
                # Standard macOS aliases are allowed as ancestors of temporary directories.
                if (
                    part != path
                    and part in (Path("/tmp"), Path("/var"))
                    and part.resolve() == Path("/private") / part.name
                ):
                    continue
                raise invalid("图谱目录不能为符号链接")
        root = path.resolve()
        home = real_user_home()
        blocked = (
            *FORBIDDEN_SYSTEM_SUBTREES,
            settings_home.resolve(),
            *(home / sub for sub in FORBIDDEN_HOME_SUBDIRS),
        )
        if (
            any(root.is_relative_to(sub) for sub in blocked)
            or redact(str(root)) != str(root)
            or any(secret in str(root) for secret in credential_values().values())
        ):
            raise invalid("系统目录、凭据目录与工作区数据目录不可访问")
        if root.exists() and (not root.is_dir() or not os.access(root, os.R_OK | os.X_OK)):
            raise invalid("目标路径不是可读目录")
        return root
    except (OSError, RuntimeError):
        raise invalid() from None


def validate_vault_path(raw, *, settings_home: Path, allow_sample=False, must_exist=False) -> Path:
    # Packaged sample data may live under a system Python installation.
    if allow_sample and str(raw) == str(sample_graph()):
        return sample_graph()
    root = _resolve(raw, settings_home)
    if root == real_user_home():
        raise invalid("不能直接选择用户主目录，请选择子目录")
    if root in FORBIDDEN_EXACT_DIRS:
        raise invalid("请在该目录下选择子目录")
    if root.is_relative_to(sample_graph().resolve()) and not (allow_sample and is_sample_graph(root)):
        raise invalid("内置示例图谱只读")
    if not root.exists():
        if must_exist:
            raise HostingError(400, "VAULT_PATH_NOT_FOUND", "图谱目录不存在")
        ancestor = next(p for p in root.parents if p.exists())
        if not ancestor.is_dir() or not os.access(ancestor, os.W_OK | os.X_OK):
            raise invalid("无法在该位置创建图谱目录")
    return root


def writable(path):
    return path.is_dir() and not is_sample_graph(path) and os.access(path, os.W_OK | os.X_OK)


def ensure_vault_skeleton(vault: Path, *, init_skeleton=True, settings_home=None):
    home = settings_home or Path(os.getenv("TWINFORGE_HOME", "~/.twinforge")).expanduser()
    vault = validate_vault_path(vault, settings_home=home)
    children = [vault / name for name in VAULT_SKELETON_DIRS] if init_skeleton else []
    for child in children:
        if child.is_symlink() or child.exists() and not child.is_dir():
            raise invalid("骨架目录包含符号链接或同名文件")
    try:
        vault.mkdir(mode=0o700, parents=True, exist_ok=True)
        for child in children:
            child.mkdir(mode=0o700, exist_ok=True)
    except OSError:
        raise HostingError(400, "VAULT_NOT_WRITABLE", "无法初始化图谱目录") from None


def browse_vault(path, *, settings_home, current_vault, show_hidden=False):
    home = real_user_home()
    root = _resolve(home if path is None else path, settings_home)
    if not root.is_dir():
        raise HostingError(400, "VAULT_PATH_NOT_FOUND", "图谱目录不存在")

    def blocked(folder):
        try:
            validate_vault_path(folder, settings_home=settings_home, must_exist=True, allow_sample=True)
        except HostingError as exc:
            return str(exc)
        return ""

    reason = blocked(root)
    entries = []
    try:
        children = sorted(root.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        raise invalid("无法读取此目录") from None
    for child in children:
        if child.name in FORBIDDEN_HOME_SUBDIRS or (not show_hidden and child.name.startswith(".")):
            continue
        try:
            if child.is_symlink() or not child.is_dir():
                continue
            child = _resolve(child, settings_home)
            if len(entries) == 200:
                truncated = True
                break
            block = blocked(child)
            entries.append(
                {
                    "name": child.name,
                    "path": str(child),
                    "is_vault_like": any(
                        not (child / name).is_symlink() and (child / name).exists()
                        for name in (*VAULT_SKELETON_DIRS, "FORMAT.md", "index.md")
                    ),
                    "selectable": not block,
                    "select_block_reason": block,
                    "writable": writable(child),
                }
            )
        except (OSError, HostingError):
            continue
    else:
        truncated = False
    return {
        "current_path": str(root),
        "parent_path": str(root.parent) if root != root.parent else None,
        "home_path": str(home),
        "current_vault_path": str(current_vault),
        "selectable": not reason,
        "select_block_reason": reason,
        "writable": writable(root),
        "entries": entries,
        "truncated": truncated,
    }
