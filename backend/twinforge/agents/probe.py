import asyncio
import json
import os
import platform
import re
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from twinforge.config import AgentLifecycleStatus, CLIMode, ProtocolType
from twinforge.privacy import redact
from twinforge.storage import now_ms

from .acp import drain, probe_acp_initialize, sanitize, spawn, stop_process
from .ma_openapi import MA_ID, TokenSource, ma_token_status

TEMPLATES = yaml.safe_load(Path(__file__).with_name("templates.yaml").read_text())
BINARIES = {key: value["binary"] for key, value in TEMPLATES.items()}
NAMES = {key: value["display_name"] for key, value in TEMPLATES.items()} | {
    "mock": "Mock",
    MA_ID: "千问办公 MA",
}


def _base_environment(passthrough):
    allowed = {
        "PATH",
        "LANG",
        "LC_ALL",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "all_proxy",
        "SSL_CERT_FILE",
        *passthrough,
    }
    return {key: value for key, value in os.environ.items() if key in allowed}


def discovery_environment(passthrough=()):
    """Share the user's allowlisted profile between model queries and hosted agents."""
    profiles = {
        "HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "XDG_STATE_HOME",
        "CODEX_HOME",
        "CLAUDE_CONFIG_DIR",
        "HERMES_HOME",
        "OPENCODE_CONFIG",
        "OPENCODE_CONFIG_DIR",
    }
    return _base_environment(profiles.union(passthrough))


def environment(folder, passthrough=()):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return {
        **_base_environment(passthrough),
        "HOME": str(folder),
        "CODEX_HOME": str(folder / ".codex"),
        "XDG_CONFIG_HOME": str(folder / ".config"),
        "CLAUDE_CONFIG_DIR": str(folder / ".claude"),
        "HERMES_HOME": str(folder / ".hermes"),
    }


def executable(path):
    if path:
        candidate = Path(path).expanduser().absolute()
        if (
            candidate.is_file()
            and os.access(candidate, os.X_OK)
            and redact(str(candidate)) == str(candidate)
        ):
            return str(candidate)


async def inspect_command(argv, cwd, env, timeout=4.0, factory=None, *, stdout_only=False, limit=40000):
    """Bound retained output, keep draining both pipes even after reaching the cap."""
    output = bytearray()
    tail = bytearray()

    async def read():
        while part := await proc.stdout.read(8192):
            output.extend(part[: limit + 1 - len(output)])

    try:
        proc = await spawn(argv, cwd, env, stdin=asyncio.subprocess.DEVNULL, factory=factory)
    except OSError:
        return False, "", "无法执行命令"
    try:
        async with asyncio.timeout(timeout):
            await asyncio.gather(read(), drain(proc.stderr, tail), proc.wait())
        err = sanitize(tail.decode(errors="replace"), env)
        if stdout_only and len(output) > limit:
            return False, "", "命令输出超出限制"
        text = sanitize(output.decode(errors="replace"), env)
        return proc.returncode == 0, text if stdout_only else text + "\n" + err, err
    except TimeoutError:
        return False, "", "探测超时"
    finally:
        await stop_process(proc)


ProbeSource = Literal[
    "configured", "path", "openbot_runtime", "chatgpt_app", "common_dir", "builtin", "cloud", "none"
]
AgentAuthStatus = Literal["uninstalled", "broken", "unauthenticated", "available", "unknown"]


@dataclass(frozen=True)
class CandidateBinary:
    path: str
    probe_source: ProbeSource


def parse_semver(version):
    match = re.fullmatch(
        r"v?(\d{1,9})\.(\d{1,9})(?:\.(\d{1,9}))?(?:-([\w.-]+))?(?:\+[\w.-]+)?", version
    )
    if not match:
        return ()
    major, minor, patch, preview = match.groups()
    # Prefer a stable release to any preview. Compare numeric prerelease parts numerically.
    parts = tuple(
        (0, int(v)) if v.isascii() and v.isdigit() else (1, v) for v in (preview or "").split(".")
    )
    return (not preview, int(major), int(minor), int(patch or 0), parts)


def _openbot_binaries(home):
    override = os.getenv("TWINFORGE_OPENBOT_RUNTIMES_DIR")
    if override:
        root = Path(override).expanduser()
        bases = [root / "codex" if (root / "codex").is_dir() else root]
    else:
        xdg = Path(os.getenv("XDG_DATA_HOME") or home / ".local/share")
        bases = [
            root / "OpenBot/provider-runtimes/codex"
            for root in (home / "Library/Application Support", xdg)
        ]
        if sys.platform != "darwin":
            bases.reverse()
    arch = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(arch, arch)
    current = f"{sys.platform}-{arch}"
    for base in bases:
        for target in sorted(base.glob("*/"), key=lambda p: (p.name != current, p.name)):
            for version in sorted(target.glob("*/"), key=lambda p: parse_semver(p.name), reverse=True):
                if not parse_semver(version.name):
                    continue
                with suppress(OSError, ValueError, TypeError, AttributeError, RuntimeError):
                    if not version.resolve().is_relative_to(base.resolve()):
                        continue
                    manifest = version / "codex-package.json"
                    entry = "bin/codex"
                    if manifest.exists():
                        if manifest.is_symlink() or manifest.stat().st_size > 262144:
                            continue
                        entry = json.loads(manifest.read_text()).get("entrypoint", entry)
                    binary = version / entry
                    if binary.resolve().is_relative_to(version.resolve()):
                        yield binary


def discover_candidates(name: str, binary: str, configured_path: str | None = None):
    from twinforge.connectors.cli_manager import SYSTEM_CLI_BIN_DIRS, candidate_bin_dirs, real_user_home

    home = real_user_home()
    paths = [Path(p) for p in os.getenv("PATH", "").split(os.pathsep) if p]
    system = (
        bool({Path("/bin"), Path("/usr/bin")}.intersection(paths))
        and os.getenv("TWINFORGE_AGENT_DISABLE_SYSTEM_DIRS") != "1"
    )
    candidates, checked, seen = [], [], set()

    def add(path, source):
        with suppress(OSError, ValueError, RuntimeError):
            exe = executable(path)
            if (
                exe
                and (resolved := Path(exe).resolve()) not in seen
                and redact(str(resolved)) == str(resolved)
            ):
                seen.add(resolved)
                candidates.append(CandidateBinary(exe, source))

    if configured_path:
        checked.append("手动路径")
        add(configured_path, "configured")
    checked.append("PATH")
    for folder in paths:
        if system or folder not in SYSTEM_CLI_BIN_DIRS:
            add(folder / binary, "path")
    if name == "codex":
        checked.append("OpenBot 运行时")
        for path in _openbot_binaries(home):
            add(path, "openbot_runtime")
        checked.append("ChatGPT.app")
        if override := os.getenv("TWINFORGE_CHATGPT_CODEX_PATH"):
            add(override, "chatgpt_app")
        else:
            relative = "Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
            if system:
                add(Path("/") / relative, "chatgpt_app")
            add(home / relative, "chatgpt_app")
    checked.append("常见目录")
    for folder in [*candidate_bin_dirs(home), home / ".bun/bin"]:
        if system or folder not in SYSTEM_CLI_BIN_DIRS:
            add(folder / binary, "common_dir")
    return candidates, checked


class Capability(BaseModel):
    id: str
    binary: str
    display_name: str = ""
    path: str | None = None
    probe_source: ProbeSource = "none"
    auth_status: AgentAuthStatus = "unknown"
    auth_detail: str = ""
    checked_locations: list[str] = []
    app_server_command: list[str] = []
    installed: bool = False
    available: bool = False
    linked: bool = False
    token_configured: bool = False
    token_source: TokenSource = "none"
    status: AgentLifecycleStatus = "uninstalled"
    version: str = ""
    protocol: str = "oneshot_exec"
    template: bool = False
    reason: str = ""
    supports_json: bool = False
    supports_sandbox: bool = False
    supported_protocols: list[ProtocolType] = []
    supported_cli_modes: list[CLIMode] = []
    recommended_protocol: ProtocolType | None = None
    recommended_cli_mode: CLIMode | None = None
    acp_command: list[str] = []
    acp_info: dict = {}
    probed_at_ms: int = Field(default_factory=now_ms)
    env_passthrough_defaults: list[str] = []

    def recommend(self):
        self.status = "detected" if self.installed else "uninstalled"
        self.available = bool(self.supported_protocols)
        self.recommended_protocol = next(iter(self.supported_protocols), None)
        self.recommended_cli_mode = next(iter(self.supported_cli_modes), None)
        if self.recommended_protocol == "mock":
            self.protocol = "in_process"
        elif self.recommended_protocol in ("acp", "app_server", "ma_openapi"):
            self.protocol = self.recommended_protocol
        else:
            self.protocol = self.recommended_cli_mode or "oneshot_exec"
        return self


class CapabilityProbe:
    def __init__(self, folder, store=None, process_factory=None, *, ma_tokens=None):
        self.folder = folder
        self.store = store
        self.ma_tokens = ma_tokens
        self.factory = process_factory
        self.results = {}
        if store:
            for row in store.snapshots():
                cap = self.item(row["agent_id"], row["binary_path"])
                self.results[cap.id] = Capability.model_validate(
                    {**cap.model_dump(), **row}
                ).recommend()

    def item(self, name, path=None):
        template = TEMPLATES.get(name, {})
        if name == MA_ID:
            return Capability(
                id=name,
                binary="云端 OpenAPI",
                probe_source="cloud",
                display_name=NAMES[name],
                installed=True,
                supports_json=True,
                supported_protocols=["ma_openapi"],
            ).recommend()
        return Capability(
            id=name,
            binary=BINARIES.get(name, "内置"),
            display_name=NAMES[name],
            path=path,
            probe_source="builtin" if name == "mock" else "none",
            installed=bool(path) or name == "mock",
            template="command" in template,
            env_passthrough_defaults=template.get("env_passthrough_defaults", []),
        )

    async def inspect(self, item, cwd, env):
        exe = item.path
        version = await inspect_command([exe, "--version"], cwd, env, factory=self.factory)
        match = re.search(r"\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z.-]+)?", version[1])
        item.version = match.group() if match else ""
        if (
            not version[0]
            or not match
            or re.search(
                "Missing optional dependency|Cannot find module|ERR_MODULE_NOT_FOUND",
                version[1],
                re.IGNORECASE,
            )
        ):
            item.reason = "版本探测失败"
            return False, "", version[2]
        ok, help_text, stderr = await inspect_command([exe, "--help"], cwd, env, factory=self.factory)
        item.supports_json = "json" in help_text.lower()
        item.supports_sandbox = "--sandbox" in help_text or "--tools" in help_text
        if (
            "stream_json_daemon" in TEMPLATES[item.id]["cli_modes"]
            and "stream-json" in help_text
            and "--input-format" in help_text
            and (item.id != "claude-code" or "--output-format" in help_text)
        ):
            item.supported_cli_modes.append("stream_json_daemon")
        item.supported_cli_modes.append("oneshot_exec")
        item.supported_protocols.append("cli")
        if item.id == "codex" and re.search(r"(?m)^\s*app-server(?:\s|$)", help_text):
            server_ok, options, _ = await inspect_command(
                [exe, "app-server", "--help"], cwd, env, 3, self.factory
            )
            if server_ok and not re.search(
                "unknown (?:command|subcommand)|unrecognized subcommand", options, re.IGNORECASE
            ):
                item.supported_protocols.insert(0, "app_server")
                item.app_server_command = [exe, *TEMPLATES["codex"]["app_server_command"]]
                item.supports_sandbox = True
        return ok, help_text, version[2] or stderr

    async def discover_acp(self, item, help_text, cwd, env):
        sub, flag = TEMPLATES[item.id]["acp_candidates"]
        if re.search(r"(?m)^\s*acp(?:\s|$)", help_text) or (
            re.search(r"(?<![-\w])acp\b", help_text)
            and re.search(
                "Agent Client Protocol|Commands|Available subcommands", help_text, re.IGNORECASE
            )
        ):
            _, options, _ = await inspect_command(
                [item.path, sub[0], "--help"], cwd, env, 3, self.factory
            )
            item.acp_command = [item.path, sub[0], *(x for x in sub[1:] if x in options)]
            item.supports_sandbox |= "--sandbox" in item.acp_command
        elif re.search(r"(?:^|\s)--acp(?:\s|,|=|$)", help_text):
            item.acp_command = [item.path, *flag]

    async def login_status(self, item, cwd, passthrough=()):
        if item.id != "codex":
            return
        ok, text, _ = await inspect_command(
            [item.path, *TEMPLATES["codex"]["login_status_command"]],
            cwd,
            discovery_environment(passthrough),
            factory=self.factory,
        )
        if re.search(
            r"\b(?:not\s+logged\s+in|logged\s+out|unauthenticated|login\s+required|no\s+credentials)\b|未登录",
            text,
            re.IGNORECASE,
        ):
            item.auth_status = "unauthenticated"
            item.auth_detail = "未登录，请在终端执行 codex login"
        elif ok and re.search(
            r"\b(?:logged\s+in|authenticated|signed\s+in)\b|已登录", text, re.IGNORECASE
        ):
            item.auth_status = "available"
            # Never retain a partial key or an account identifier printed by the CLI.
            item.auth_detail = "Logged in using ChatGPT" if "chatgpt" in text.lower() else "已登录"

    async def probe(self, name, binary, path=None, passthrough=()):
        candidates, checked = discover_candidates(name, binary, path)
        directory = self.folder / name / "probe"
        for candidate in candidates:
            item = self.item(name, candidate.path)
            item.probe_source = candidate.probe_source
            item.checked_locations = checked
            try:
                env = environment(directory)
                _, help_text, _ = await self.inspect(item, directory, env)
                if item.reason:
                    continue
                await self.login_status(item, directory, passthrough)
                await self.discover_acp(item, help_text, directory, env)
                if item.acp_command:
                    handshake = await probe_acp_initialize(
                        item.acp_command, directory, env, process_factory=self.factory
                    )
                    item.acp_info = handshake.info()
                    if handshake.ok:
                        item.supported_protocols.insert(0 if not item.app_server_command else 2, "acp")
                return item.recommend()
            except (TimeoutError, OSError):
                continue
        item = self.item(name)
        item.checked_locations = checked
        item.auth_status = "broken" if candidates else "uninstalled"
        item.reason = "未安装"
        if candidates:
            item.auth_detail = "检测到损坏的可执行文件（可能缺少平台依赖）"
            item.reason = f"检测到损坏的 {item.display_name} 安装，请修复或指定可用路径"
        return item.recommend()

    async def run(self):
        configs = self.store.configs() if self.store else {}
        items = await asyncio.gather(
            *(
                self.probe(
                    k,
                    v,
                    configs.get(k, {}).get("binary_path"),
                    configs.get(k, {}).get("env_passthrough", ()),
                )
                for k, v in BINARIES.items()
            )
        )
        mock = self.item("mock")
        mock.version = "1.0"
        mock.supported_protocols = ["mock"]
        items.append(mock.recommend())
        status = ma_token_status(configs.get(MA_ID, {}), self.ma_tokens)
        items.append(self.item(MA_ID).model_copy(update=status))
        if self.store:
            self.store.save_snapshots(items)
        self.results = {item.id: item for item in items}
        return self.results
