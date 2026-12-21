"""Only references cross the configuration boundary. Resolve them at point of use."""

import hashlib
import os
import re
import secrets
from datetime import datetime, time
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

from twinforge.privacy import credential_values, redact

Slug = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")]
SecretRef = Annotated[str, Field(pattern=r"^\$\{[A-Za-z_][A-Za-z_0-9]*\}$")]
AgentName = Literal[
    "agy",
    "claude-code",
    "codex",
    "opencode",
    "hermes",
    "dsh",
    "codebuddy",
    "qoder",
    "mock",
    "qwenwork-ma",
]
ProtocolType = Literal["acp", "cli", "mock", "ma_openapi"]
ModelRole = Literal["reply", "recall", "graph"]
ModelListSource = Literal[
    "acp_protocol",
    "cli_command",
    "cli_local_cache",
    "ma_openapi_session_modes",
    "ma_openapi_agent",
    "mock_demo",
    "unavailable",
]
ModelListStatus = Literal["ok", "empty", "error", "unsupported"]
CLIMode = Literal["stream_json_daemon", "oneshot_exec"]
AgentLifecycleStatus = Literal["uninstalled", "detected", "linked_stopped", "running", "error"]
EnvVarName = Annotated[str, Field(pattern=r"^[A-Z_][A-Z0-9_]{0,63}$")]
UUIDStr = Annotated[
    str, Field(pattern=r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
]
MA_BASE_URL = "https://managed-agent.qwenwork.cn/v1/managed-agent"
MA_TOKEN_ENV = "MA_WORKSPACE_TOKEN"
Target = Literal["dingtalk", "feishu", "simulator"]
Param = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:/@+-]{0,119}$|^$")]


def validate_model_id(value: str) -> str:
    if redact(value) != value or re.search(
        r"(?i)^(?:sk-|gh[pousr]_|github_pat_|xox[bp]-|eyJ[\w-]+\.)", value
    ):
        raise ValueError("模型 ID 不能包含凭据")
    return value


ModelId = Annotated[Param, AfterValidator(validate_model_id)]


def resolve(ref: str) -> str:
    name = TypeAdapter(SecretRef).validate_python(ref)[2:-1]
    return os.environ.get(name, "")


def digest(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def sample_graph():
    here = Path(__file__).resolve().parent
    for parent in (here, here.parents[1]):
        candidate = parent / "examples/sample-graph"
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError("缺少示例图谱")


def atomic_write(path: Path, data: str):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    Path(tmp.name).replace(path)


def save_yaml(path, value):
    atomic_write(path, yaml.safe_dump(value, allow_unicode=True, sort_keys=False))


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class GlobalConfig(Config):
    host: str = "127.0.0.1"
    port: int = Field(8787, ge=1, le=65535)
    default_workspace: Slug = "default"
    hash_salt_ref: SecretRef | None = None


class AgentSettings(Config):
    model: ModelId = ""
    effort: Param = ""
    max_turns: int = Field(25, ge=1, le=500)
    timeout_sec: float = Field(45, gt=0, le=600)
    transport: Literal["auto", "oneshot_exec", "stream_json_daemon"] = "auto"

    @field_validator("model", "effort")
    @classmethod
    def no_credentials(cls, value):
        if redact(value) != value:
            raise ValueError("禁止将凭据作为底座参数")
        return value


def normalize_ma_base_url(value: str) -> str:
    url = value.rstrip("/")
    parsed = urlsplit(url)
    local = re.fullmatch(
        r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]+)?", parsed.netloc, re.IGNORECASE
    )
    if (
        not parsed.hostname
        or parsed.port == 0
        or (parsed.scheme != "https" and not (local and parsed.scheme == "http"))
        or parsed.username is not None
        or re.search(r"[?#\\\s\x00-\x1f]", value)
        or parsed.path.count("/v1/managed-agent") > 1
        or redact(value) != value
    ):
        raise ValueError("MA API 基础地址无效，须使用 HTTPS 或本机回环测试地址")
    return url


class AgentModelsUpdateInput(Config):
    reply_model: ModelId = ""
    graph_model: ModelId = ""

    @model_validator(mode="after")
    def require_slot(self):
        if not self.model_fields_set:
            raise ValueError("请至少提供一个模型槽位")
        return self


class AgentLinkInput(Config):
    protocol: ProtocolType
    cli_mode: CLIMode | None = None
    binary_path: str = ""
    command_args: list[str] = []
    model: ModelId = ""
    reply_model: ModelId = ""
    graph_model: ModelId = ""
    reasoning_effort: Param = ""
    workdir: str = ""
    env_passthrough: list[EnvVarName] = []
    max_turns: int = Field(25, ge=1, le=500)
    timeout_sec: float = Field(45, gt=0, le=600)

    base_url: str = MA_BASE_URL
    workspace_id: UUIDStr | None = None
    remote_agent_id: UUIDStr | None = None
    token_env_var: EnvVarName = MA_TOKEN_ENV

    @field_validator("remote_agent_id", mode="before")
    @classmethod
    def optional_remote_id(cls, value):
        return None if value == "" else value

    @field_validator("base_url")
    @classmethod
    def valid_base(cls, value):
        return normalize_ma_base_url(value)

    @field_validator("model", "reasoning_effort", "binary_path", "workdir")
    @classmethod
    def safe_value(cls, value):
        if redact(value) != value or "\x00" in value:
            raise ValueError("底座配置不能包含凭据或空字符")
        return value

    @field_validator("command_args")
    @classmethod
    def safe_arguments(cls, args):
        forbidden = re.compile(
            r"(?i)(?:^|\s)(?:-c|-m|--(?:model|continue|remote-control|dangerously-skip-permissions|"
            r"[\w-]*(?:token|api[-_]?key|password|secret|cookie|authorization))|bearer)(?:[=\s]|$)"
        )
        for arg in args:
            if (
                redact(arg) != arg
                or forbidden.search(arg)
                or re.search(r"^(?:[A-Z_][A-Z_0-9]*=)|[\r\n\x00]", arg)
            ):
                raise ValueError("禁止危险参数或明文凭据")
        return args

    @field_validator("workdir")
    @classmethod
    def valid_directory(cls, value):
        if not value:
            return ""
        try:
            path = Path(value).expanduser().resolve()
            if path.is_dir() and redact(str(path)) == str(path):
                return str(path)
        except (OSError, RuntimeError):
            pass
        raise ValueError("工作目录不可用")

    @model_validator(mode="after")
    def mode_matches_protocol(self):
        self.reply_model = self.reply_model or self.model
        self.model = self.reply_model
        if (self.protocol == "cli") != (self.cli_mode is not None):
            raise ValueError("仅 CLI 协议必须指定运行模式")
        if self.protocol == "ma_openapi":
            if (
                not self.workspace_id
                or self.binary_path
                or self.command_args
                or self.env_passthrough
                or self.workdir
            ):
                raise ValueError("MA 需要工作空间 ID 且不接受本地运行参数")
            # Reject accidentally pasted literal credentials, including upstream echoes.
            for name in {MA_TOKEN_ENV, self.token_env_var}:
                token = os.environ.get(name, "").strip()
                if token and any(
                    token in v
                    for v in (
                        self.base_url,
                        self.model,
                        self.graph_model,
                        self.reasoning_effort,
                        self.token_env_var,
                        self.workspace_id,
                        self.remote_agent_id or "",
                    )
                ):
                    raise ValueError("请仅填写凭据变量名")
        return self


class Routing(Config):
    primary: AgentName = "mock"
    fallback: AgentName | None = None
    profiles: dict[AgentName, AgentSettings] = {}


class WorkWindow(Config):
    days: list[Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]]
    start: time
    end: time


class WorkHours(Config):
    timezone: str = "Asia/Shanghai"
    windows: list[WorkWindow] = []
    holidays: list[str] = []

    def active(self, at: datetime | None = None) -> bool:
        now = (at or datetime.now()).astimezone(ZoneInfo(self.timezone))
        if now.date().isoformat() in self.holidays:
            return False
        days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        for window in self.windows:
            overnight = window.start > window.end
            index = now.weekday() - int(overnight and now.time() < window.end)
            inside = window.start <= now.time() < window.end
            if overnight:
                inside = now.time() >= window.start or now.time() < window.end
            if inside and days[index] in window.days:
                return True
        return not self.windows


class Policy(Config):
    silence_window_sec: float = Field(30, gt=0, le=600)
    max_batch_wait_sec: float = Field(120, gt=0, le=1800)
    cooldown_after_reply_sec: float = Field(20, ge=0)
    max_consecutive_auto_replies: int = Field(3, ge=1)
    work_hours: WorkHours = WorkHours()
    official_account_regex: list[str] = ["助手$", "通知$", "机器人$", "^系统消息", "官方号$"]
    blocked_sender_hashes: list[str] = []
    allowed_sender_hashes: list[str] = []
    blocked_conversation_hashes: list[str] = []
    allowed_conversation_hashes: list[str] = []

    @field_validator("official_account_regex")
    @classmethod
    def valid_regex(cls, patterns):
        for pattern in patterns:
            re.compile(pattern)
        return patterns


class PlatformConfig(Config):
    enabled: bool = False
    owner_id_ref: SecretRef | None = None
    bot_id_ref: SecretRef | None = None
    access_token_ref: SecretRef | None = None
    signing_secret_ref: SecretRef | None = None
    internal: bool = False

    def get(self, name):
        ref = getattr(self, name + "_ref")
        return resolve(ref) if ref else ""


def _no_secret_profile(value: str) -> str:
    if (
        redact(value) != value
        or any(secret in value for secret in credential_values().values())
        or re.match(r"(?i)^(?:gh[pousr]_|github_pat_|eyJ[\w-]+\.)", value)
    ):
        raise ValueError("Profile 标识不能包含凭据")
    return value


DwsProfileId = Annotated[
    str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}$"), AfterValidator(_no_secret_profile)
]


class DingConfig(PlatformConfig):
    mode: Literal["dws", "webhook"] = "webhook"
    dws_profile: DwsProfileId | None = None
    signing_secret_ref: SecretRef = "${DING_APP_SECRET}"
    access_token_ref: SecretRef = "${DING_ACCESS_TOKEN}"
    bot_id_ref: SecretRef = "${DING_ROBOT_CODE}"
    owner_id_ref: SecretRef = "${DING_OWNER_ID}"


class FeishuConfig(PlatformConfig):
    mode: Literal["webhook", "ws", "cli"] = "webhook"
    verification_token_ref: SecretRef | None = "${FEISHU_VERIFICATION_TOKEN}"
    app_id_ref: SecretRef = "${FEISHU_APP_ID}"
    app_secret_ref: SecretRef = "${FEISHU_APP_SECRET}"
    access_token_ref: SecretRef = "${FEISHU_ACCESS_TOKEN}"
    owner_id_ref: SecretRef = "${FEISHU_OWNER_ID}"
    bot_id_ref: SecretRef = "${FEISHU_BOT_ID}"


class MediaConfig(Config):
    voice_to_text: Path | None = None
    image_to_text: Path | None = None
    timeout_sec: float = Field(20, gt=0, le=120)


class Workspace(Config):
    media: MediaConfig = MediaConfig()
    workspace_id: Slug = "default"
    display_name: str = "默认工作区"
    vault_path: Path = Field(default_factory=sample_graph)
    auto_curate_on_agent_start: bool = True
    orchestration: Policy = Policy()
    agents: Routing = Routing()
    dingtalk: DingConfig = DingConfig()
    feishu: FeishuConfig = FeishuConfig()
    predicates: list[str] = []
    simulator_window_sec: float = Field(5, ge=2, le=10)

    @model_validator(mode="after")
    def absolute_vault(self):
        # Preserve link components for the safety check against the active Settings home.
        self.vault_path = self.vault_path.expanduser()
        if (
            not self.vault_path.is_absolute()
            or ".." in self.vault_path.parts
            or redact(str(self.vault_path)) != str(self.vault_path)
        ):
            raise ValueError("请输入安全的绝对图谱路径")
        return self


class Settings:
    def __init__(self, home: Path | None = None):
        self.home = Path(home or os.getenv("TWINFORGE_HOME", "~/.twinforge")).expanduser().resolve()
        self.root = self.home / "workspaces"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.home / "config.yaml"
        if not path.exists():
            save_yaml(path, GlobalConfig().model_dump())
        self.config = GlobalConfig.model_validate(yaml.safe_load(path.read_text()))
        if ref := self.config.hash_salt_ref:
            self.salt = resolve(ref)
            if not self.salt:
                raise ValueError("未设置哈希盐环境变量")
        else:
            salt = self.home / "salt"
            if not salt.exists():
                try:
                    with os.fdopen(
                        os.open(salt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
                    ) as f:
                        f.write(secrets.token_hex(32))
                except FileExistsError:
                    pass
            self.salt = salt.read_text().strip()
            if not self.salt:
                raise ValueError("无效的哈希盐")
        if self.config.default_workspace not in self.ids():
            self.save(Workspace(workspace_id=self.config.default_workspace))

    def directory(self, name: str):
        folder = self.root / TypeAdapter(Slug).validate_python(name)
        if folder.is_symlink():
            raise ValueError("工作区目录不能使用符号链接")
        return folder

    def ids(self):
        return sorted(
            p.name
            for p in self.root.iterdir()
            if not p.is_symlink() and (p / "workspace.yaml").is_file()
        )

    def load(self, name: str | None = None):
        name = name or self.config.default_workspace
        path = self.directory(name) / "workspace.yaml"
        ws = Workspace.model_validate(yaml.safe_load(path.read_text()))
        if ws.workspace_id != name:
            raise ValueError("工作区 ID 不匹配")
        return ws

    def save(self, ws: Workspace):
        save_yaml(self.directory(ws.workspace_id) / "workspace.yaml", ws.model_dump(mode="json"))
