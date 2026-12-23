"""Workspace-owned IM CLI transports. Credentials stay in the local CLI's key store."""

import asyncio
import json
import os
import re
import signal
import time
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Literal

from pydantic import Field, TypeAdapter, ValidationError

from twinforge.agents.acp import PIPE, diagnostic_message, finish, sanitize, spawn, stop_process
from twinforge.config import Config, DwsProfileId
from twinforge.privacy import credential_field, credential_values, redact
from twinforge.storage import HostingError, now_ms

from .base import EventEnvelope, timestamp

CLIPlatform = Literal["dingtalk", "feishu"]
CLIInstallStatus = Literal["idle", "installing", "installed", "failed"]
CLIAuthStatus = Literal["uninstalled", "authenticated", "needs_auth", "expired", "error"]
CLIConnectionStatus = Literal[
    "disconnected", "connecting", "connected", "reconnecting", "needs_auth", "error"
]

SYSTEM_CLI_BIN_DIRS = (Path("/opt/homebrew/bin"), Path("/usr/local/bin"))
PROXY_KEYS = {
    key for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY") for key in (name, name.lower())
}
DWS_INSTALL_CMD = (
    "/bin/sh",
    "-c",
    "curl -fsSL https://raw.githubusercontent.com/DingTalk-Real-AI/dingtalk-workspace-cli/main/scripts/install.sh | sh",
)
READY_TIMEOUT_SEC = 20.0
TERMINATE_TIMEOUT_SEC = 5.0
RECONNECT_DELAYS = (2, 4, 8, 16, 32)
AUTH_FAILURE = re.compile(
    r"unauthorized|token expired|not logged in|login required|\b401\b|unauthenticated|no active|"
    r"no config|not[ _-]+configured|未登录|请先登录",
    re.IGNORECASE,
)
EXPIRED = re.compile(r"\bexpired\b|已过期", re.IGNORECASE)
PROFILE = TypeAdapter(DwsProfileId)
BINARIES = {"dingtalk": "dws", "feishu": "lark-cli"}
MODES = {"dingtalk": "dws", "feishu": "cli"}


class CLIProfileInfo(Config):
    profile: DwsProfileId
    user_name: str = ""
    corp_name: str = ""
    status: str = "unknown"
    is_current: bool = False
    is_primary: bool = False
    expires_at: str = ""
    refresh_exp_at: str = ""


class CLIConnectorStatus(Config):
    platform: CLIPlatform
    binary: Literal["dws", "lark-cli"]
    installed: bool = False
    binary_path: str | None = None
    version: str = ""
    install_status: CLIInstallStatus = "idle"
    install_error: str = ""
    install_log_tail: list[str] = Field(default_factory=list)
    auth_status: CLIAuthStatus = "uninstalled"
    auth_command: str = ""
    auth_hint: str = ""
    auth_identities: list[str] = Field(default_factory=list)
    account_name: str = ""
    profiles: list[CLIProfileInfo] = Field(default_factory=list)
    current_profile: str | None = None
    selected_profile: str | None = None
    connection_status: CLIConnectionStatus = "disconnected"
    pid: int | None = None
    connected_at_ms: int | None = None
    events_received: int = 0
    last_event_at_ms: int | None = None
    reconnect_attempt: int = 0
    max_reconnect_attempts: int = 5
    next_retry_at_ms: int | None = None
    last_error: str = ""
    probed_at_ms: int = Field(default_factory=now_ms)


def real_user_home() -> Path:
    if home := os.environ.get("HOME"):
        return Path(home).expanduser().resolve()
    try:
        import pwd

        return Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    except (ImportError, KeyError, OSError, AttributeError):
        return Path.home().resolve()


def candidate_bin_dirs(home: Path, search_dirs: Sequence[Path] | None = None) -> list[Path]:
    if search_dirs is not None:
        return list(dict.fromkeys(map(Path, search_dirs)))
    paths = [Path(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    system = not paths or Path("/bin") in paths or Path("/usr/bin") in paths
    paths.extend(
        home / d for d in (".local/bin", ".npm-global/bin", ".volta/bin", ".asdf/shims", "bin")
    )
    versions = home / ".nvm/versions/node"
    with suppress(OSError):
        nodes = [
            p
            for p in versions.iterdir()
            if re.fullmatch(r"v?\d+(?:\.\d+)*", p.name) and (p / "bin").is_dir()
        ]
        if nodes:
            paths.append(
                max(nodes, key=lambda p: tuple(map(int, p.name.lstrip("v").split(".")))) / "bin"
            )
    if system and os.environ.get("TWINFORGE_CLI_DISABLE_SYSTEM_DIRS") != "1":
        paths.extend(SYSTEM_CLI_BIN_DIRS)
    return list(dict.fromkeys(paths))


def resolve_cli_binary(
    binary: str, *, home: Path | None = None, search_dirs: Sequence[Path] | None = None
) -> str | None:
    for folder in candidate_bin_dirs(home or real_user_home(), search_dirs):
        candidate = (folder / binary).absolute()
        if (
            candidate.is_file()
            and os.access(candidate, os.X_OK)
            and redact(str(candidate)) == str(candidate)
        ):
            return str(candidate)
    return None


def cli_subprocess_env(home: Path, *, extra_path_dirs: Sequence[Path] = ()) -> dict[str, str]:
    allowed = {
        "LANG",
        "LC_ALL",
        "TZ",
        # dws looks for the macOS event bus socket under the session's TMPDIR.
        "TMPDIR",
        "TEMP",
        "TMP",
        "XDG_RUNTIME_DIR",
        "USER",
        "LOGNAME",
        "SSL_CERT_FILE",
        "NODE_EXTRA_CA_CERTS",
        "DWS_CONFIG_DIR",
        "LARK_CLI_CONFIG_DIR",
        "NO_PROXY",
        "no_proxy",
        *PROXY_KEYS,
    }
    dirs = dict.fromkeys([*extra_path_dirs, *candidate_bin_dirs(home)])
    if not os.environ.get("PATH") and os.environ.get("TWINFORGE_CLI_DISABLE_SYSTEM_DIRS") != "1":
        dirs.update(dict.fromkeys(map(Path, os.defpath.split(os.pathsep))))
    return {
        **{k: v for k, v in os.environ.items() if k in allowed},
        "HOME": str(home),
        "PATH": os.pathsep.join(map(str, dirs)),
    }


async def _bounded(reader, limit):
    buf = bytearray()
    while chunk := await reader.read(8192):
        if len(buf) < limit:
            buf.extend(chunk[: limit - len(buf)])
    return buf.decode(errors="replace")


async def _run(argv, env, *, timeout=8, cwd=None, limit=65536, error_limit=65536):
    # Downloads can materialize intermediate files and ledgers before we inspect them.
    proc = await spawn(argv, cwd, env, stdin=asyncio.subprocess.DEVNULL, private_files=cwd is not None)
    try:
        async with asyncio.timeout(timeout):
            out, err, code = await asyncio.gather(
                _bounded(proc.stdout, limit), _bounded(proc.stderr, error_limit), proc.wait()
            )
        return code, out, err
    except BaseException:
        await stop_process(proc, graceful=False)
        raise


def _cli_filters(env):
    filters = {k: v for k, v in env.items() if k in PROXY_KEYS}
    filters.update(credential_values())
    return filters


class UnsupportedCardKey(RuntimeError):
    """The CLI rejected the A2UI key locally before starting delivery."""


async def run_cli_json(argv, env, *, timeout, cwd=None):
    code, out, err = await _run(argv, env, timeout=timeout, cwd=cwd, limit=2**22, error_limit=4096)
    if cwd is not None and (AUTH_FAILURE.search(err) or (code and AUTH_FAILURE.search(out))):
        # Map structured CLI failures before redaction drops the JSON and nested status.
        raise RuntimeError("未登录")
    if code:
        if code == 3 and "--a2ui-messages" in argv and "--idempotency-key" in argv:
            with suppress(ValueError, RecursionError):
                details = json.loads(err)
                error = details.get("error") if isinstance(details, dict) else None
                if (
                    isinstance(error, dict)
                    and error.get("category") == "validation"
                    and error.get("message")
                    == "A2UI requestId 是链路追踪，不支持 --uuid/--idempotency-key"
                ):
                    raise UnsupportedCardKey
        raise RuntimeError(diagnostic_message(err, _cli_filters(env)) or "CLI 请求失败")
    return json.loads(out)


def download_auth_failed(result):
    """Some CLIs return a structured authentication failure with exit code zero."""
    return isinstance(result, dict) and any(
        AUTH_FAILURE.search(str(part.get(key, "")))
        for part in (result, result.get("data"))
        if isinstance(part, dict)
        for key in ("error", "msg", "message", "code", "status")
    )


def _projection_filter(data, env):
    # A name in an otherwise allowed field may echo a credential from another field.
    filters = _cli_filters(env)
    pending = [data]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(node)
        elif isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, str) and value and credential_field(key):
                    filters[f"private_{len(filters)}"] = value
                elif isinstance(value, (dict, list)):
                    pending.append(value)
    return filters


def _field(value, env):
    return sanitize(str(value), env).strip()[:120] if isinstance(value, (str, int)) else ""


def _hint(s):
    if s.platform == "dingtalk":
        s.auth_command = "dws auth login"
        s.auth_hint = (
            "请先安装 dws，并" if not s.installed else "请"
        ) + "在本机终端执行 dws auth login 完成扫码授权。"
    else:
        s.auth_command = "lark-cli auth login --recommend"
        if s.auth_status != "expired":
            s.auth_command = "lark-cli config init --new && " + s.auth_command
        s.auth_hint = "请在本机终端初始化飞书 CLI 并完成授权登录后点击刷新。"
    if s.auth_status == "authenticated":
        s.auth_hint = ""


def _ding_auth(s, code, out, err, env, configured):
    if code or not out.lstrip().startswith(("[", "{")):
        s.auth_status = (
            "needs_auth"
            if AUTH_FAILURE.search(out + err)
            else "expired"
            if EXPIRED.search(out + err)
            else "error"
        )
        return
    rows = json.loads(out)
    env = _projection_filter(rows, env)
    current_profile = None
    if isinstance(rows, dict):
        current_profile = rows.get("currentProfile")
        rows = rows.get("data", rows)
    if isinstance(rows, dict):
        current_profile = current_profile or rows.get("currentProfile")
        rows = rows.get("profiles")
    if not isinstance(rows, list):
        if AUTH_FAILURE.search(out + err):
            s.auth_status = "needs_auth"
            return
        raise TypeError
    rows = [row for row in rows if isinstance(row, dict)]
    # Each organization can have its own current account. Only legacy lists lack global flags.
    current_keys = ("isCurrent", "is_current")
    if not current_profile and not any(key in row for row in rows for key in current_keys):
        current_keys = ("isOrgCurrent",)
    for row in rows:
        try:
            profile = PROFILE.validate_python(row.get("profile"))
        except ValidationError:
            continue
        if sanitize(profile, env) != profile:
            continue
        status = str(row.get("status", "")).lower()
        refresh_exp_at = row.get("refreshExpAt", row.get("refresh_exp_at"))
        # Listing profiles doesn't refresh access tokens. Event consumption does.
        if status == "expired" and timestamp(refresh_exp_at, 0) > now_ms():
            status = "active"
        s.profiles.append(
            CLIProfileInfo(
                profile=profile,
                user_name=_field(row.get("userName") or row.get("user_name"), env),
                corp_name=_field(row.get("corpName") or row.get("corp_name"), env),
                status=status if status in ("active", "expired") else "unknown",
                is_current=profile == current_profile
                if current_profile
                else any(row.get(key) is True for key in current_keys),
                is_primary=row.get("isPrimary", row.get("is_primary")) is True,
                expires_at=_field(row.get("expiresAt") or row.get("expires_at"), env),
                refresh_exp_at=_field(refresh_exp_at, env),
            )
        )
    current = [p.profile for p in s.profiles if p.is_current]
    if len(current) == 1:
        s.current_profile = current[0]
    _ding_selection(s, configured)


def _ding_selection(s, configured):
    by_id = {p.profile: p for p in s.profiles}
    s.selected_profile = configured if configured in by_id else s.current_profile
    active = [p for p in s.profiles if p.status == "active"]
    selected = by_id.get(s.selected_profile)
    if selected or len(active) == 1:
        selected = selected or active[0]
        s.account_name = " · ".join(filter(None, (selected.user_name, selected.corp_name)))
    if not s.profiles:
        s.auth_status = "needs_auth"
    elif not active or (selected and selected.status != "active"):
        s.auth_status = "expired"
    else:
        s.auth_status = "authenticated"


def _lark_identity_map(data, identities):
    # A missing user can still have a name and an expired token next to a ready bot.
    entries = {key: identities[key] for key in ("bot", "user") if isinstance(identities.get(key), dict)}
    available = {
        key: entry
        for key, entry in entries.items()
        if entry.get("available") is True
        or entry.get("status") in ("ready", "active", "valid", "authenticated")
    }
    if available:
        return available, "authenticated"
    expired = any(d.get("tokenStatus") == "expired" for d in (data, *entries.values()))
    return available, "expired" if expired else "needs_auth"


def _lark_auth(s, code, out, err, env, *, whoami=False):
    try:
        data = json.loads(err if code and err.strip() else out.strip() or err)
    except ValueError:
        data = None
    if isinstance(data, dict):
        if data.get("ok") is False or data.get("error"):
            if not whoami:
                error = data.get("error") or data
                missing = isinstance(error, dict) and error.get("type") == "config"
                s.auth_status = "needs_auth" if missing or AUTH_FAILURE.search(str(error)) else "error"
            return
        env = _projection_filter(data, env)
        if isinstance(data.get("data"), dict):
            data = data["data"]
        profile = data.get("profile")
        info = profile if isinstance(profile, dict) else {}
        identities = data.get("identities", info.get("identities"))
        sources = [data, info]
        if isinstance(identities, dict):
            available, status = _lark_identity_map(data, identities)
            sources.extend(available.values())
            if not whoami or not s.auth_identities:
                s.auth_identities = list(available)
            if not whoami:
                s.auth_status = "error" if code else status
        elif (
            whoami
            and s.auth_identities
            and data.get("identity") in ("bot", "user")
            and data["identity"] not in s.auth_identities
        ):
            return
        names = ("userName", "user_name", "name", "appName", "app_name")
        name = next((d[k] for d in sources for k in names if d.get(k)), "")
        fallback = next((d[k] for d in sources for k in ("brand", "appId") if d.get(k)), "")
        s.account_name = _field(name or profile, env) or _field(fallback, env) or s.account_name
        if isinstance(identities, dict):
            return
        identities = [d.get(k) for d in (data, info) for k in ("identities", "auth_type", "identity")]
        text = str(data.get("status", "")).lower().replace("_", " ")
        if not text and AUTH_FAILURE.search(err):
            text = "unauthenticated"
        flag = next(
            (
                data[k]
                for k in ("authenticated", "logged_in", "loggedIn")
                if isinstance(data.get(k), bool)
            ),
            None,
        )
        expires = data.get("expires_at")
        expired = data.get("expired") is True or bool(expires and timestamp(expires) < now_ms())
    else:
        text = out + "\n" + err
        identities = [text]
        flag = None
        expired = False
    if not s.auth_identities:
        s.auth_identities = [
            identity
            for identity in ("bot", "user")
            if re.search(rf"\b{identity}\b", str(identities), re.IGNORECASE)
        ]
    if whoami:
        return
    if expired or EXPIRED.search(text):
        s.auth_status = "expired"
    elif (
        flag is False
        or AUTH_FAILURE.search(text)
        or re.search(r"\b(invalid|inactive|not authenticated|logged out)\b", text, re.IGNORECASE)
    ):
        s.auth_status = "needs_auth"
    elif not code and (
        flag or re.search(r"\b(authenticated|logged in|valid|active|ok)\b", text, re.IGNORECASE)
    ):
        s.auth_status = "authenticated"
    else:
        s.auth_status = "error"


class CLIConnectorManager:
    def __init__(self, runtime):
        self.runtime = runtime
        self._statuses = {p: CLIConnectorStatus(platform=p, binary=b) for p, b in BINARIES.items()}
        for status in self._statuses.values():
            _hint(status)
        self._install_locks = {p: asyncio.Lock() for p in BINARIES}
        self._conn_locks = {p: asyncio.Lock() for p in BINARIES}
        self._probe_locks = {p: asyncio.Lock() for p in BINARIES}
        self._stop_events = {p: asyncio.Event() for p in BINARIES}
        self._install_tasks = dict.fromkeys(BINARIES)
        self._listener_tasks = dict.fromkeys(BINARIES)
        self._procs = dict.fromkeys(BINARIES)
        self._initial = dict.fromkeys(BINARIES)
        self._commands = dict.fromkeys(BINARIES)
        self._startup_tasks = set()

    def status(self, platform):
        return self._statuses.get(platform)

    def _publish(self, s):
        self.runtime.publish(
            {
                "type": "cli_connector_status",
                "twin_id": self.runtime.ws.workspace_id,
                "platform": s.platform,
                "status": s.model_dump(),
            }
        )

    async def probe_all(self):
        return await asyncio.gather(*(self.probe(p) for p in BINARIES))

    async def probe(self, platform):
        async with self._probe_locks[platform]:
            s = self.status(platform)
            # Build the projection off to the side. A concurrent status read sees a complete snapshot.
            data = CLIConnectorStatus(platform=platform, binary=s.binary)
            env = cli_subprocess_env(real_user_home())
            binary = resolve_cli_binary(s.binary)
            if binary:
                data.installed = True
                data.binary_path = binary
                with suppress(OSError, ValueError):
                    _, out, err = await _run([binary, "--version"], env)
                    version = re.search(
                        r"\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z.-]+)?",
                        sanitize(out + err, _cli_filters(env)),
                    )
                    if version:
                        data.version = version[0][:64]
                try:
                    if platform == "dingtalk":
                        result = await _run([binary, "profile", "list", "-f", "json"], env)
                        _ding_auth(data, *result, env, self.runtime.ws.dingtalk.cli_profile)
                    else:
                        argv = [binary, "auth", "status"]
                        result = await _run([*argv, "--json"], env)
                        if re.search(
                            r"(unknown|unrecognized|unsupported|unexpected).*--json",
                            result[1] + result[2],
                            re.IGNORECASE,
                        ):
                            result = await _run(argv, env)
                        _lark_auth(data, *result, env)
                        if data.auth_status == "authenticated" and (
                            not data.auth_identities or not data.account_name
                        ):
                            with suppress(OSError, ValueError):
                                who = await _run([binary, "whoami"], env)
                                if not who[0]:
                                    _lark_auth(data, *who, env, whoami=True)
                except (OSError, ValueError, TypeError, RecursionError):
                    data.auth_status = "error"
            _hint(data)
            for name in (
                "installed",
                "binary_path",
                "version",
                "profiles",
                "current_profile",
                "selected_profile",
                "auth_status",
                "auth_command",
                "auth_hint",
                "auth_identities",
                "account_name",
            ):
                setattr(s, name, getattr(data, name))
            s.probed_at_ms = now_ms()
            if s.install_status != "installing":
                if binary:
                    s.install_status, s.install_error = "installed", ""
                elif s.install_status != "failed":
                    s.install_status = "idle"
            if s.auth_status == "error":
                s.last_error = "无法读取 CLI 登录状态，请在本机检查配置并重新检测"
            elif s.connection_status == "needs_auth" and s.auth_status == "authenticated":
                s.connection_status, s.last_error = "disconnected", ""
            elif s.connection_status == "disconnected":
                s.last_error = ""
            self._publish(s)
            return s

    async def start_install(self, platform):
        async with self._install_locks[platform]:
            s = self.status(platform)
            if s.install_status == "installing":
                raise HostingError(409, "CLI_INSTALL_IN_PROGRESS", "该 CLI 正在安装中，请勿重复触发")
            s.install_status, s.install_error, s.install_log_tail = "installing", "", []
            self._publish(s)
            self._install_tasks[platform] = asyncio.create_task(self._run_install(platform))
            return s

    async def _installer(self, s, argv, env):
        proc = await spawn(
            argv, None, env, stdin=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.STDOUT
        )
        filters = _cli_filters(env)
        permissions = False
        last = 0
        try:
            async with asyncio.timeout(180):
                async for raw in proc.stdout:
                    line = raw.decode(errors="replace")
                    if re.search("EACCES|EPERM|permission denied|read-only", line, re.IGNORECASE):
                        permissions = True
                    if msg := diagnostic_message(line, filters):
                        s.install_log_tail = [*s.install_log_tail[-29:], msg[:240]]
                    if time.monotonic() - last >= 1:
                        last = time.monotonic()
                        self._publish(s)
                return await proc.wait(), permissions
        except BaseException:
            await stop_process(proc, graceful=False)
            raise

    async def _run_install(self, platform):
        s = self.status(platform)
        home = real_user_home()
        env = cli_subprocess_env(home)
        try:
            if platform == "dingtalk":
                code, _ = await self._installer(s, DWS_INSTALL_CMD, env)
            else:
                npm = resolve_cli_binary("npm")
                if not npm:
                    s.install_error = "未检测到 npm，请先安装 Node.js (>=18) 后重试"
                    return
                argv = [npm, "install", "-g"]
                code, denied = await self._installer(s, [*argv, "@larksuite/cli"], env)
                if code and denied:
                    code, _ = await self._installer(
                        s, [*argv, "--prefix", str(home / ".local"), "@larksuite/cli"], env
                    )
            if code:
                s.install_error = f"安装进程退出（{code}），请检查安装日志"
            elif (await self.probe(platform)).installed:
                s.install_status = "installed"
            else:
                s.install_error = "安装完成后仍未检测到可执行文件，请检查本机 PATH"
        except TimeoutError:
            s.install_error = "安装超时，请检查网络"
        except (OSError, ValueError):
            s.install_error = "无法完成安装，请检查系统环境"
        finally:
            if s.install_status == "installing":
                s.install_status = "failed"
            self._publish(s)

    def _select_profile(self, s, profile):
        chosen = profile or self.runtime.ws.dingtalk.cli_profile or s.current_profile
        if chosen:
            selected = next((p for p in s.profiles if p.profile == chosen), None)
            if selected is None:
                if profile or s.profiles:
                    raise HostingError(400, "INVALID_PROFILE", "指定的 Profile 不存在，请重新选择")
                return None
            if selected.status != "active":
                raise HostingError(409, "CLI_PROFILE_EXPIRED", "指定的 Profile 已失效，请重新授权")
            return chosen
        active = [p.profile for p in s.profiles if p.status == "active"]
        if len(active) > 1:
            raise HostingError(400, "PROFILE_REQUIRED", "请明确选择一个活跃的 Profile")
        return active[0] if active else None

    def _auth_error(self, s):
        return HostingError(
            409,
            "CLI_NEEDS_AUTH",
            "请在本机完成 CLI 授权后重试",
            auth_command=s.auth_command,
            auth_hint=s.auth_hint,
        )

    async def connect(self, platform, *, profile=None, identity=None):
        async with self._conn_locks[platform]:
            s = await self.probe(platform)
            if not s.installed:
                raise HostingError(409, "CLI_NOT_INSTALLED", "请先安装 CLI")
            if platform == "dingtalk":
                profile = self._select_profile(s, profile)
                authorized = profile is not None
                argv = [s.binary_path]
                if profile:
                    argv += ["--profile", profile]
                argv += [
                    "event",
                    "consume",
                    "user_im_message_receive_o2o_all",
                    "user_im_message_receive_at",
                    "user_im_message_receive_group_all",
                    "user_card_action_triggered",
                    "--flatten",
                    "-f",
                    "ndjson",
                ]
            else:
                authorized = s.auth_status == "authenticated"
                identity = identity or ("bot" if "bot" in s.auth_identities else "auto")
                argv = [s.binary_path, "event", "consume", "im.message.receive_v1", "--as", identity]
            if not authorized:
                await self._stop_listener(platform)
                s.connection_status = "needs_auth"
                self._publish(s)
                raise self._auth_error(s)
            task = self._listener_tasks[platform]
            if task and not task.done() and argv == self._commands[platform]:
                if s.connection_status != "connecting":
                    return s
            else:
                await self._stop_listener(platform)
                env = cli_subprocess_env(real_user_home())
                self._commands[platform] = argv
                self._stop_events[platform].clear()
                s.connection_status, s.last_error, s.reconnect_attempt = "connecting", "", 0
                self._publish(s)
                self._initial[platform] = asyncio.get_running_loop().create_future()
                self._listener_tasks[platform] = asyncio.create_task(
                    self._listen(s, argv, env, profile, identity)
                )
            initial = self._initial[platform]
        # A disconnect can interrupt the ready wait even if the CLI never emits a line.
        error = await asyncio.shield(initial)
        if error:
            raise error
        return s

    async def _activate(self, s, binary, env, profile, identity):
        # Keep the previous transport live until ready and the atomic save both succeed.
        platform, ws = s.platform, self.runtime.ws
        conn = self.runtime.connectors.get(platform)
        previous = getattr(ws, platform)
        config = previous.model_copy(update={"enabled": True, "mode": MODES[platform]})
        if platform == "dingtalk":
            config.cli_profile = profile
        self.runtime.save_workspace(**{platform: config})
        setattr(ws, platform, config)
        conn.config = config
        self.runtime.scheduler.cancel_connector(platform)
        conn.signals.clear()
        if platform == "dingtalk":
            _ding_selection(s, profile)
            _hint(s)
            conn.set_cli_runtime(binary, env)
        else:
            conn.set_cli_runtime(binary, env, s.auth_identities, identity=identity)
        if previous.mode == "ws":
            await conn.shutdown()

    async def _read_stdout(self, s, stream, accepting):
        conn = self.runtime.connectors.get(s.platform)
        parse = conn.parse_dws if s.platform == "dingtalk" else conn.parse_cli
        skipped = 0
        while True:
            try:
                line = await stream.readline()
                if not line:
                    return
                await accepting.wait()
                if self._stop_events[s.platform].is_set() or not conn.connected:
                    return
                event = parse(line)
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                skipped += 1
                s.last_error = f"已跳过 {skipped} 条格式异常的事件"
                continue
            if isinstance(event, EventEnvelope):
                s.events_received += 1
                s.last_event_at_ms = now_ms()
                await self.runtime.ingest_event(event)
                self._publish(s)

    async def _read_stderr(self, s, stream, ready, auth, env):
        filters = _cli_filters(env)
        async for line in stream:
            text = line.decode(errors="replace")
            if AUTH_FAILURE.search(text):
                auth.set()
            elif re.search(r"\[event\]\s+ready\b", text):
                ready.set()
            elif re.search(r"\berror\b", text, re.IGNORECASE):
                s.last_error = diagnostic_message(text, filters)

    async def _terminate(self, proc, readers):
        if proc.stdin:
            proc.stdin.close()
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.terminate()
        try:
            async with asyncio.timeout(TERMINATE_TIMEOUT_SEC):
                await proc.wait()
                # A child can outlive its parent while still owning the pipes.
                await asyncio.gather(*readers, return_exceptions=True)
        except TimeoutError:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            # asyncio's process waiter can also wait for EOF on inherited pipes.
            with suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), 1)

    async def _consume(self, s, argv, env, profile, identity):
        platform = s.platform
        stop = self._stop_events[platform]
        proc = await spawn(argv, None, env, stdin=PIPE)
        self._procs[platform] = proc
        ready, auth, accepting = asyncio.Event(), asyncio.Event(), asyncio.Event()
        readers = [
            asyncio.create_task(self._read_stdout(s, proc.stdout, accepting)),
            asyncio.create_task(self._read_stderr(s, proc.stderr, ready, auth, env)),
        ]
        watchers = [asyncio.create_task(f()) for f in (stop.wait, auth.wait, proc.wait)]
        started = asyncio.create_task(ready.wait())
        try:
            done, _ = await asyncio.wait(
                [started, *watchers, *readers],
                timeout=READY_TIMEOUT_SEC,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                s.last_error = "等待 CLI 就绪超时"
            elif ready.is_set() and not (auth.is_set() or stop.is_set()) and proc.returncode is None:
                if not self._initial[platform].done():
                    await self._activate(s, argv[0], env, profile, identity)
                s.connection_status, s.connected_at_ms, s.pid = "connected", now_ms(), proc.pid
                s.last_error, s.next_retry_at_ms = "", None
                self.runtime.connectors.get(platform).connected = True
                accepting.set()
                self._publish(s)
                if not self._initial[platform].done():
                    self._initial[platform].set_result(None)
                running = [*watchers, *readers]
                if s.reconnect_attempt:
                    done, _ = await asyncio.wait(
                        running, timeout=30, return_when=asyncio.FIRST_COMPLETED
                    )
                    if not done:
                        s.reconnect_attempt = 0
                        self._publish(s)
                await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if accepting.is_set():
                self.runtime.connectors.get(platform).connected = False
                self.runtime.scheduler.cancel_connector(platform)
            else:
                # Never dispatch a buffered CLI event on the previous transport.
                readers[0].cancel()
            s.pid, s.connected_at_ms = None, None
            try:
                await self._terminate(proc, readers)
            finally:
                self._procs[platform] = None
                tasks = [started, *watchers, *readers]
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        if auth.is_set():
            s.auth_status, s.connection_status = "needs_auth", "needs_auth"
            _hint(s)
            s.last_error = s.auth_hint
        elif not s.last_error:
            s.last_error = "CLI 监听进程已退出"

    async def _listen(self, s, argv, env, profile, identity):
        stop, initial = self._stop_events[s.platform], self._initial[s.platform]
        try:
            while not stop.is_set():
                try:
                    await self._consume(s, argv, env, profile, identity)
                except (OSError, ValueError):
                    s.last_error = "无法启动 CLI 监听进程，请重新检测"
                    break
                if stop.is_set() or s.connection_status == "needs_auth" or not initial.done():
                    break
                if s.reconnect_attempt >= s.max_reconnect_attempts or not os.access(argv[0], os.X_OK):
                    break
                delay = RECONNECT_DELAYS[min(s.reconnect_attempt, len(RECONNECT_DELAYS) - 1)]
                s.reconnect_attempt += 1
                s.connection_status = "reconnecting"
                s.next_retry_at_ms = now_ms() + int(delay * 1000)
                self._publish(s)
                with suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), delay)
                s.next_retry_at_ms = None
        finally:
            if stop.is_set():
                s.connection_status, s.last_error = "disconnected", ""
            elif s.connection_status != "needs_auth":
                s.connection_status = "error"
            self._publish(s)
            if not initial.done():
                initial.set_result(
                    self._auth_error(s)
                    if s.connection_status == "needs_auth"
                    else HostingError(
                        502, "CLI_CONNECT_FAILED", s.last_error or "监听已取消", last_error=s.last_error
                    )
                )

    async def _stop_listener(self, platform):
        self._stop_events[platform].set()
        if task := self._listener_tasks[platform]:
            if getattr(self.runtime.ws, platform).mode == MODES[platform]:
                self.runtime.scheduler.cancel_connector(platform)
            await finish(task)
            self._listener_tasks[platform] = None

    async def disconnect(self, platform, *, persist=True):
        async with self._conn_locks[platform]:
            await self._stop_listener(platform)
            s = self.status(platform)
            s.connection_status, s.pid, s.next_retry_at_ms, s.last_error = (
                "disconnected",
                None,
                None,
                "",
            )
            config = getattr(self.runtime.ws, platform)
            if config.mode == MODES[platform]:
                self.runtime.connectors.get(platform).connected = False
                if persist:
                    config.enabled = False
                    self.runtime.save_workspace()
            self._publish(s)
            return s

    async def startup(self):
        async def resume(platform):
            try:
                await self.connect(platform)
            except HostingError as exc:
                s = self.status(platform)
                if s.connection_status == "disconnected":
                    s.last_error = str(exc)
                    s.connection_status = (
                        "needs_auth" if s.auth_status in ("expired", "needs_auth") else "error"
                    )
                    self._publish(s)

        probes = []
        for p in BINARIES:
            config = getattr(self.runtime.ws, p)
            if config.enabled and config.mode == MODES[p]:
                task = asyncio.create_task(resume(p))
                self._startup_tasks.add(task)
                task.add_done_callback(self._startup_tasks.discard)
            else:
                probes.append(self.probe(p))
        await asyncio.gather(*probes)

    async def shutdown(self):
        tasks = [t for t in [*self._startup_tasks, *self._install_tasks.values()] if t and not t.done()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(*(self.disconnect(p, persist=False) for p in BINARIES))
