import asyncio
import os
import re
import shutil
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from twinforge.config import MA_TOKEN_ENV, AgentLifecycleStatus, CLIMode, ProtocolType
from twinforge.storage import now_ms

from .acp import drain, probe_acp_initialize, sanitize, spawn, stop_process

TEMPLATES = yaml.safe_load(Path(__file__).with_name("templates.yaml").read_text())
BINARIES = {key: value["binary"] for key, value in TEMPLATES.items()}
NAMES = {key: value["display_name"] for key, value in TEMPLATES.items()} | {
    "mock": "Mock",
    "qwenwork-ma": "千问办公 MA",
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
        if candidate.is_file() and os.access(candidate, os.X_OK):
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


class Capability(BaseModel):
    id: str
    binary: str
    display_name: str = ""
    path: str | None = None
    installed: bool = False
    available: bool = False
    linked: bool = False
    token_configured: bool | None = None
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
        elif self.recommended_protocol in ("acp", "ma_openapi"):
            self.protocol = self.recommended_protocol
        else:
            self.protocol = self.recommended_cli_mode or "oneshot_exec"
        return self


class CapabilityProbe:
    def __init__(self, folder, store=None, process_factory=None):
        self.folder = folder
        self.store = store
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
        if name == "qwenwork-ma":
            return Capability(
                id=name,
                binary="云端 OpenAPI",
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
            installed=bool(path) or name == "mock",
            template="command" in template,
            env_passthrough_defaults=template.get("env_passthrough_defaults", []),
        )

    async def inspect(self, item, cwd, env):
        exe = item.path
        version, help_result = await asyncio.gather(
            *(
                inspect_command([exe, flag], cwd, env, factory=self.factory)
                for flag in ("--version", "--help")
            )
        )
        match = re.search(r"\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z.-]+)?", version[1])
        item.version = match.group() if match else ""
        help_text = help_result[1]
        if not version[0] and not match:
            item.reason = "版本探测失败"
        else:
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
        return version[0] and help_result[0], help_text, version[2] or help_result[2]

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

    async def probe(self, name, binary, path=None):
        item = self.item(name, executable(path) or executable(shutil.which(binary)))
        if not item.path:
            item.reason = "未安装"
            return item
        try:
            directory = self.folder / name / "probe"
            env = environment(directory)
            _, help_text, _ = await self.inspect(item, directory, env)
            if not item.reason:
                await self.discover_acp(item, help_text, directory, env)
                if item.acp_command:
                    handshake = await probe_acp_initialize(
                        item.acp_command, directory, env, process_factory=self.factory
                    )
                    item.acp_info = handshake.info()
                    if handshake.ok:
                        item.supported_protocols.insert(0, "acp")
        except (TimeoutError, OSError):
            item.reason = "探测超时或执行失败"
        return item.recommend()

    async def run(self):
        configs = self.store.configs() if self.store else {}
        items = await asyncio.gather(
            *(self.probe(k, v, configs.get(k, {}).get("binary_path")) for k, v in BINARIES.items())
        )
        mock = self.item("mock")
        mock.version = "1.0"
        mock.supported_protocols = ["mock"]
        items.append(mock.recommend())
        ma = self.item("qwenwork-ma")
        name = configs.get(ma.id, {}).get("ma_token_env_var") or MA_TOKEN_ENV
        ma.token_configured = bool(os.environ.get(name, "").strip())
        items.append(ma)
        if self.store:
            self.store.save_snapshots(items)
        self.results = {item.id: item for item in items}
        return self.results
