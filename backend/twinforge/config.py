"""Only references cross the configuration boundary. Resolve them at point of use."""

import hashlib
import os
import re
import secrets
import unicodedata
from datetime import datetime, time
from enum import StrEnum
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import yaml
from pydantic import (
    AfterValidator,
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    TypeAdapter,
    ValidationInfo,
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
ProtocolType = Literal["acp", "app_server", "cli", "mock", "ma_openapi"]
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
    ma_token: SecretStr | None = Field(None, max_length=4096, repr=False, exclude=True)

    @field_validator("ma_token")
    @classmethod
    def valid_ma_token(cls, value):
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        if not raw:
            return None
        if not raw.isascii() or not raw.isprintable():
            raise ValueError("MA Token 格式无效")
        return SecretStr(raw)

    def reject_literal_credentials(self, *values: str):
        fields = (
            self.base_url,
            unquote(self.base_url),
            self.model,
            self.reply_model,
            self.graph_model,
            self.reasoning_effort,
            self.token_env_var,
            self.workspace_id or "",
            self.remote_agent_id or "",
            self.binary_path,
            self.workdir,
            *self.command_args,
            *self.env_passthrough,
        )
        if any(secret and secret in field for secret in values for field in fields):
            raise ValueError("请勿在公开配置中填写凭据")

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
            r"(?i)(?:^|\s)(?:-c|-m|--?(?:model|continue|remote-control|dangerously-skip-permissions|"
            r"settings|mode|sandbox|permission-mode|allowedTools|disallowedTools|mcp-config|"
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
        if self.protocol == "app_server" and any(
            arg.startswith(
                (
                    "-c",
                    "--config",
                    "--enable",
                    "--disable",
                    "--listen",
                    "--log-dir",
                    "--profile",
                    "-p",
                    "--dangerously",
                    "--yolo",
                    "--cd",
                    "-C",
                    "--add-dir",
                )
            )
            for arg in self.command_args
        ):
            raise ValueError("不能覆盖只读会话的隔离参数")
        if self.protocol == "ma_openapi":
            if (
                not self.workspace_id
                or self.binary_path
                or self.command_args
                or self.env_passthrough
                or self.workdir
            ):
                raise ValueError("MA 需要工作空间 ID 且不接受本地运行参数")
            self.reject_literal_credentials(
                os.environ.get(MA_TOKEN_ENV, "").strip(),
                os.environ.get(self.token_env_var, "").strip(),
                self.ma_token.get_secret_value() if self.ma_token else "",
            )
        elif self.ma_token is not None:
            raise ValueError("仅 MA 支持本机 Token")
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


DEFAULT_BADGE = "[AI分身代回]"


def validate_reply_badge_text(value: str, *, enabled=True) -> str:
    if any(unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp"} for c in value) or re.search(
        r"</?untrusted_im_payload", value, re.IGNORECASE
    ):
        raise ValueError("回复标签文案不能包含换行、控制字符或消息边界")
    cleaned = " ".join(value.split())
    if enabled and not cleaned:
        raise ValueError("开启回复标签时，标签文案不能为空")
    if len(cleaned) > 32:
        raise ValueError("回复标签文案最多 32 个字符")
    if re.search(
        r"(?i)(?<![a-z0-9])(?:sk-|xox[bp]-|gh[pousr]_|github_pat_|(?:token|password|api[_-]?key|secret|cookie|authorization|密码|密钥)\s*[:=：])",
        cleaned,
    ):
        raise ValueError("回复标签文案不能包含凭据")
    if re.search(r"(?:^|[\s\[【(（])(?:[a-zA-Z]:[\\/]|~/|/|\\\\)[^/\\\s]+[/\\]", cleaned):
        raise ValueError("回复标签文案不能包含本地路径")
    return _reject_secret(cleaned, "回复标签文案")


class ReplyBadgeUpdate(Config):
    reply_badge_enabled: bool
    reply_badge_text: str

    @model_validator(mode="after")
    def clean_badge(self):
        self.reply_badge_text = validate_reply_badge_text(
            self.reply_badge_text, enabled=self.reply_badge_enabled
        )
        return self


class BadgePolicy(ReplyBadgeUpdate):
    reply_badge_enabled: bool = True
    reply_badge_text: str = DEFAULT_BADGE
    legacy_reply_badges: list[str] = Field(default_factory=list)

    @field_validator("legacy_reply_badges", mode="before")
    @classmethod
    def clean_legacy_badges(cls, values):
        result = []
        for value in values if isinstance(values, list) else []:
            if not isinstance(value, str):
                continue
            try:
                badge = validate_reply_badge_text(value)
            except ValueError:
                continue
            if badge in result:
                result.remove(badge)
            result.append(badge)
        return result[-10:]


TakeoverDetectionMode = Literal["owner_reply", "owner_read"]


DEFAULT_ASSISTANT_KEYWORDS = (
    "助手",
    "通知",
    "机器人",
    "数字员工",
    "提醒",
    "服务号",
    "小蜜",
    "审批",
    "工作台",
    "日历",
    "考勤",
    "公告",
    "系统消息",
    "推送",
    "官方号",
    "消息中心",
    "微应用",
    "bot",
    "assistant",
    "noreply",
    "no-reply",
)
BUILTIN_SYSTEM_AND_FUNCTIONAL_TYPES = frozenset(
    {
        "system",
        "notification",
        "notice",
        "work_notice",
        "functional",
        "card",
        "action_card",
        "interactive",
        "interactive_card",
        "oa",
        "microapp",
        "feed_card",
        "markdown_card",
        "tip",
    }
)
_FILTER_LIMITS = {
    "assistant_keywords": ("助手关键词", 50, 40),
    "ignored_sender_keywords": ("忽略发送者关键词", 50, 64),
    "ignored_message_types": ("忽略消息类型", 30, 40),
    "ignored_text_patterns": ("忽略内容关键词", 50, 64),
    "allowed_senders": ("白名单", 100, 64),
}


def _filter_list(values: list[str], info: ValidationInfo) -> list[str]:
    label, count, size = _FILTER_LIMITS[info.field_name]
    if len(values) > count:
        raise ValueError(f"{label}最多 {count} 条")
    items = {}
    for raw in values:
        if any(unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp"} for c in raw) or re.search(
            r"</?untrusted_im_payload", raw, re.IGNORECASE
        ):
            raise ValueError(f"{label}不能包含控制字符或消息边界")
        value = raw.strip()
        if not value or len(value) > size:
            raise ValueError(f"{label}每条需 1 至 {size} 个字符")
        _reject_secret(value.removeprefix("^"), label)
        if info.field_name == "ignored_message_types":
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,39}", value):
                raise ValueError("消息类型需以字母或数字开头，仅支持字母、数字及 _ . : -")
            value = value.lower()
        if info.field_name == "ignored_text_patterns" and value == "^":
            raise ValueError("请在 ^ 后填写要匹配的前缀")
        items.setdefault(value.casefold(), value)
    return list(items.values())


FilterList = Annotated[list[str], AfterValidator(_filter_list)]


class MessageFilterPolicy(Config):
    filter_bots_and_digital_employees: bool = Field(True, strict=True)
    filter_system_and_functional_messages: bool = Field(True, strict=True)
    filter_assistant_accounts: bool = Field(True, strict=True)
    assistant_keywords: FilterList = Field(default_factory=lambda: list(DEFAULT_ASSISTANT_KEYWORDS))
    ignored_sender_keywords: FilterList = Field(default_factory=list)
    ignored_message_types: FilterList = Field(default_factory=list)
    ignored_text_patterns: FilterList = Field(default_factory=list)
    allowed_senders: FilterList = Field(default_factory=list)


class MessageFilterPolicyUpdate(Config):
    filter_bots_and_digital_employees: bool | None = Field(None, strict=True)
    filter_system_and_functional_messages: bool | None = Field(None, strict=True)
    filter_assistant_accounts: bool | None = Field(None, strict=True)
    assistant_keywords: FilterList | None = None
    ignored_sender_keywords: FilterList | None = None
    ignored_message_types: FilterList | None = None
    ignored_text_patterns: FilterList | None = None
    allowed_senders: FilterList | None = None

    @model_validator(mode="after")
    def require_changes(self):
        if not self.model_fields_set or any(getattr(self, k) is None for k in self.model_fields_set):
            raise ValueError("请提供非空的消息过滤配置项")
        return self


class ConnectorReplyPolicy(BadgePolicy):
    message_filter: MessageFilterPolicy = Field(default_factory=MessageFilterPolicy)
    silence_seconds: float = Field(30, gt=0, le=600)
    pause_on_owner_takeover: bool = True
    takeover_pause_seconds: int = Field(1800, ge=1, le=86400)
    takeover_detection_mode: TakeoverDetectionMode = "owner_reply"


class ConnectorReplyPolicyUpdate(Config):
    message_filter: MessageFilterPolicyUpdate | None = None
    silence_seconds: float | None = Field(None, strict=True, ge=1, le=600)
    pause_on_owner_takeover: bool | None = Field(None, strict=True)
    takeover_pause_seconds: int | None = Field(None, strict=True, ge=1, le=86400)
    takeover_detection_mode: TakeoverDetectionMode | None = None
    reply_badge_enabled: bool | None = Field(None, strict=True)
    reply_badge_text: str | None = None

    @model_validator(mode="after")
    def require_changes(self):
        if not self.model_fields_set or any(getattr(self, k) is None for k in self.model_fields_set):
            raise ValueError("请提供非空的回复规则配置项")
        return self


class Policy(BadgePolicy):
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

    @model_validator(mode="before")
    @classmethod
    def migrate_disclosure(cls, data):
        if isinstance(data, dict) and "ai_disclosure_badge" in data:
            data = data.copy()
            old = data.pop("ai_disclosure_badge")
            if "reply_badge_text" not in data and isinstance(old, str):
                if old.strip():
                    data["reply_badge_text"] = old
                else:
                    data.setdefault("reply_badge_enabled", False)
        return data

    @field_validator("official_account_regex")
    @classmethod
    def valid_regex(cls, patterns):
        for pattern in patterns:
            re.compile(pattern)
        return patterns


class PlatformConfig(Config):
    reply_policy: ConnectorReplyPolicy = Field(default_factory=ConnectorReplyPolicy)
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
        or re.match(r"(?i)^(?:sk-|xox[bp]-|gh[pousr]_|github_pat_|eyJ[\w-]+\.)", value)
    ):
        raise ValueError("Profile 标识不能包含凭据")
    return value


DwsProfileId = Annotated[
    str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}$"), AfterValidator(_no_secret_profile)
]
# Older workspaces named the profile field after the executable.
DING_CLI = "dws"
LEGACY_PROFILE_FIELD = f"{DING_CLI}_profile"
CliProfile = Annotated[
    DwsProfileId | None, Field(validation_alias=AliasChoices("cli_profile", LEGACY_PROFILE_FIELD))
]


McpServerName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")]
McpToolName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}$")]
GraphMode = Literal["local", "qwenwork_ec"]
McpTransport = Literal["streamable_http", "sse"]
McpAuthType = Literal["oauth", "api_key"]
DisclosureScope = Literal["owner_only", "workspace_internal", "external_safe"]


def _reject_secret(value: str, label: str = "配置项") -> str:
    if (
        "\x00" in value
        or redact(value) != value
        or any(secret in value for secret in credential_values().values())
        or re.search(r"(?i)(?:^|\s)(?:sk-|gh[pousr]_|github_pat_|xox[bp]-|eyJ[\w-]+\.)", value)
    ):
        raise ValueError(f"{label}不能包含凭据或非法字符")
    return value


def normalize_live_workspace_ref(value: str) -> str:
    raw = _reject_secret(value.strip(), "知识库地址或 ID")
    if not raw or raw.startswith("-") or re.search(r"[\s\\\x00-\x1f]", raw):
        raise ValueError("知识库地址或 ID 格式无效")
    if "://" not in raw:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{3,127}", raw):
            raise ValueError("知识库 ID 仅允许字母、数字、下划线和连字符")
        return raw
    _reject_secret(unquote(raw), "知识库地址")
    parsed = urlsplit(raw)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.port == 0
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("知识库地址必须为不含凭据的 HTTPS 链接")
    # 剥离 query 与 fragment 追踪参数
    clean_path = parsed.path.rstrip("/") or "/"
    return f"https://{parsed.netloc}{clean_path}"


def normalize_mcp_server_url(value: str) -> str:
    if re.search(r"[\x00-\x1f\x7f]", value):
        raise ValueError("MCP 服务地址包含控制字符")
    raw = value.strip()
    if not raw:
        return ""
    _reject_secret(raw, "MCP 服务地址")
    _reject_secret(unquote(raw), "MCP 服务地址")
    return validate_mcp_endpoint(raw)


def validate_mcp_endpoint(raw: str) -> str:
    """Validate public endpoint metadata without resolving local credentials."""
    parsed = urlsplit(raw)
    local = re.fullmatch(
        r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]+)?", parsed.netloc, re.IGNORECASE
    )
    if (
        not parsed.hostname
        or parsed.port == 0
        or (parsed.scheme != "https" and not (local and parsed.scheme == "http"))
        or parsed.username is not None
        or parsed.password is not None
        or "%" in parsed.netloc
        or re.search(r"[\x00-\x1f\x7f\\]", unquote(raw))
        or re.search(r"[?#\s\\\x00-\x1f\ud800-\udfff]", raw)
        or redact(unquote(raw)) != unquote(raw)
    ):
        raise ValueError("MCP 服务地址无效，须使用不含查询参数与凭据的 HTTPS 或本机回环地址")
    return raw.rstrip("/")


class LiveKnowledgeSpace(Config):
    id: Slug = Field(default_factory=lambda: uuid4().hex[:12])
    name: str = Field(min_length=1, max_length=120)
    workspace_url: str = Field(min_length=1, max_length=512)
    enabled: bool = True
    disclosure_scope: DisclosureScope = "external_safe"
    max_docs: int = Field(5, ge=1, le=20)
    max_read: int = Field(2, ge=0, le=5)
    search_timeout_sec: float = Field(8.0, ge=1.0, le=30.0)
    read_timeout_sec: float = Field(8.0, ge=1.0, le=30.0)
    topic_keywords: list[str] = Field(default_factory=list, max_length=100)
    cli_profile: CliProfile = None

    @field_validator("id")
    @classmethod
    def valid_id(cls, value: str) -> str:
        return _reject_secret(value, "空间 ID")

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        cleaned = _reject_secret(value.strip(), "空间名称")
        if not cleaned or re.search(r"[\r\n]", cleaned):
            raise ValueError("空间名称不能为空或包含换行")
        return cleaned

    @field_validator("workspace_url")
    @classmethod
    def valid_workspace_url(cls, value: str) -> str:
        return normalize_live_workspace_ref(value)

    @field_validator("topic_keywords")
    @classmethod
    def valid_keywords(cls, items: list[str]) -> list[str]:
        out, seen = [], set()
        for item in items:
            cleaned = _reject_secret(item.strip(), "话题关键词")
            if not cleaned or len(cleaned) > 64 or re.search(r"[\r\n]", cleaned):
                continue
            key = cleaned.lower()
            if key not in seen:
                seen.add(key)
                out.append(cleaned)
        return out


def _header_name(name: str) -> str:
    if name.lower() in {
        "host",
        "connection",
        "content-length",
        "transfer-encoding",
        "upgrade",
        "trailer",
        "te",
        "accept",
        "accept-encoding",
        "content-type",
        "content-encoding",
        "expect",
        "forwarded",
        "origin",
        "referer",
        "via",
        "x-http-method-override",
        "x-method-override",
        "x-http-method",
        "x-original-url",
        "x-rewrite-url",
    } or name.lower().startswith(("proxy-", "mcp-", "x-forwarded-", "sec-")):
        raise ValueError("不能覆盖 HTTP 或 MCP 传输头")
    return _reject_secret(name, "请求头名称")


McpHeaderName = Annotated[
    str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9-]{0,63}$"), AfterValidator(_header_name)
]


class McpHeaderMeta(Config):
    # Even an innocuously named extension header can contain a credential.
    name: McpHeaderName
    configured: Literal[True] = True
    sensitive: Literal[True] = True
    masked_value: Literal["已设置"] = "已设置"


class EnterpriseContextConfig(Config):
    enabled: bool = False
    display_name: str = Field("", max_length=120)
    description: str = Field("", max_length=500)
    transport: McpTransport = "streamable_http"
    auth_type: McpAuthType = "oauth"
    api_key_header: McpHeaderName = "Authorization"
    api_key_configured: bool = False
    headers: list[McpHeaderMeta] = Field(default_factory=list, max_length=20)
    allowed_tools: list[McpToolName] = Field(default_factory=list, max_length=64)
    denied_tools: list[McpToolName] = Field(
        default_factory=lambda: ["personal_context_search"], max_length=64
    )
    server_name: McpServerName = "ec-oauth"
    server_url: str = Field("", max_length=512)
    allowed_mcp_servers: list[McpServerName] = Field(default_factory=lambda: ["ec-oauth"])
    denied_mcp_servers: list[McpServerName] = Field(default_factory=lambda: ["contextui"])
    max_calls_per_reply: int = Field(2, ge=1, le=5)
    preferred_tool: McpToolName = "context_graph_ask"
    require_nested_payload_query: bool = True
    pass_server_in_acp_session: bool = True
    custom_guidance: str = Field("", max_length=2000)

    @field_validator("server_name", "preferred_tool")
    @classmethod
    def valid_identifier(cls, value: str) -> str:
        return _reject_secret(value, "服务或工具名称")

    @field_validator("server_url")
    @classmethod
    def valid_server_url(cls, value: str) -> str:
        return normalize_mcp_server_url(value)

    @field_validator("custom_guidance", "display_name", "description")
    @classmethod
    def valid_guidance(cls, value: str, info) -> str:
        if info.field_name == "display_name" and re.search(r"[\r\n]", value):
            raise ValueError("名称不能包含换行")
        return _reject_secret(value.strip(), "名称、描述或引导")

    @field_validator("allowed_mcp_servers", "denied_mcp_servers", "allowed_tools", "denied_tools")
    @classmethod
    def dedup_servers(cls, items: list[str]) -> list[str]:
        for item in items:
            _reject_secret(item, "MCP 服务名")
        return list(dict.fromkeys(items))

    @model_validator(mode="after")
    def validate_policy(self):
        if set(self.allowed_mcp_servers) & set(self.denied_mcp_servers):
            raise ValueError("MCP 白名单与黑名单不能重叠")
        if self.server_name in self.denied_mcp_servers:
            raise ValueError("主 EC 服务不能出现在黑名单中")
        if self.enabled and self.server_name not in self.allowed_mcp_servers:
            raise ValueError("启用 EC 时主服务名必须包含在允许列表中")
        if set(self.allowed_tools) & set(self.denied_tools):
            raise ValueError("工具白名单与黑名单不能重叠")
        if self.preferred_tool in self.denied_tools:
            raise ValueError("首选工具不能在黑名单中")
        if self.enabled and self.allowed_tools and self.preferred_tool not in self.allowed_tools:
            raise ValueError("启用 EC 时首选工具须在工具白名单中")
        names = {item.name.lower() for item in self.headers}
        if len(names) != len(self.headers):
            raise ValueError("请求头名称不能重复")
        if self.api_key_configured and self.api_key_header.lower() in names:
            raise ValueError("密钥请求头与自定义请求头不能重复")
        return self


class DingConfig(PlatformConfig):
    reply_policy: ConnectorReplyPolicy = ConnectorReplyPolicy(takeover_detection_mode="owner_read")
    mode: Literal["dws", "webhook"] = "webhook"
    cli_profile: CliProfile = None
    location_calendar_lookup: bool = True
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
    image_enabled: bool = True
    max_images_per_message: int = Field(4, ge=1, le=8)
    max_images_per_batch: int = Field(4, ge=1, le=8)
    max_image_bytes: int = Field(5 * 1024 * 1024, ge=65536, le=20 * 1024 * 1024)
    max_total_image_bytes: int = Field(12 * 1024 * 1024, ge=65536, le=40 * 1024 * 1024)
    max_image_pixels: int = Field(25_000_000, ge=100_000, le=100_000_000)
    max_image_dimension: int = Field(16384, ge=256, le=32768)
    acp_inline_max_bytes: int = Field(3 * 1024 * 1024, ge=65536, le=10 * 1024 * 1024)
    max_acp_image_dimension: int = Field(2048, ge=512, le=8192)
    include_quoted_images: bool = True
    include_forward_images: bool = False
    scratch_ttl_sec: int = Field(3600, ge=60, le=86400)

    @model_validator(mode="after")
    def valid_limits(self):
        if self.max_images_per_batch < self.max_images_per_message:
            raise ValueError("单批最大图片数不能小于单条消息最大图片数")
        if self.max_total_image_bytes < self.max_image_bytes:
            raise ValueError("单批总图片大小上限不能小于单张图片上限")
        return self


class GraphContextConfig(Config):
    mode: GraphMode = "local"
    owner_entity_id: str = Field("", max_length=256)
    readonly_habits_file: Path | None = None
    readonly_style_file: Path | None = None
    readonly_ledger_file: Path | None = None
    extract_ledger_from_messages: bool = True
    ledger_max_items_per_bucket: int = Field(50, ge=10, le=200)

    @field_validator(
        "owner_entity_id",
        "readonly_habits_file",
        "readonly_style_file",
        "readonly_ledger_file",
        mode="before",
    )
    @classmethod
    def safe_reference(cls, value, info):
        if value is not None:
            raw = _reject_secret(str(value), "图谱来源")
            if re.search(r"[\r\n]", raw):
                raise ValueError("图谱来源不能包含换行")
            if info.field_name == "owner_entity_id":
                return raw.strip()
            if not raw.strip():
                return None
        return value


class SimulatorConfig(Config):
    location_calendar_lookup: bool = True
    reply_policy: ConnectorReplyPolicy = ConnectorReplyPolicy(
        silence_seconds=5, takeover_pause_seconds=300, takeover_detection_mode="owner_read"
    )


class ReplyPluginMode(StrEnum):
    DRY_RUN = "dry_run"
    SHADOW = "shadow"
    LIVE = "live"


class PluginScope(Config):
    enabled: bool = True
    internal_dm: Literal["auto", "review", "deny"] = "deny"
    internal_group: Literal["review", "deny"] = "deny"
    owner_self: Literal["deny"] = "deny"
    external: Literal["deny"] = "deny"


def _plugin_scopes(group):
    return {
        "dingtalk": PluginScope(internal_dm="auto", internal_group=group),
        "simulator": PluginScope(internal_dm="auto", internal_group=group),
        "feishu": PluginScope(enabled=False),
    }


class MaterialHistoryOptions(Config):
    enabled: bool = True
    backfill_days: int = Field(30, ge=1, le=30)
    metadata_only: Literal[True] = True


class MaterialOptions(Config):
    history: MaterialHistoryOptions = MaterialHistoryOptions()
    auto_actions: list[Literal["doc_link", "forward_message"]] = ["doc_link", "forward_message"]
    min_auto_score: int = Field(85, ge=85, le=100)
    min_score_gap: int = Field(15, ge=15, le=100)
    max_choices: int = Field(5, ge=2, le=9)
    confirmation_ttl_sec: int = Field(300, ge=1, le=300)
    cooldown_seconds: int = Field(600, ge=0)
    daily_cap: int = Field(10, ge=1)


class GifOptions(Config):
    probability: float = Field(0.25, ge=0, le=1)
    relation_tiers: list[Literal["familiar_peer", "internal_general"]] = ["familiar_peer"]
    allow_gif_only: bool = True
    cooldown_hours: int = Field(6, ge=1)
    daily_cap: int = Field(3, ge=1)
    dedup_days: int = Field(7, ge=1)
    max_media_actions: Literal[1] = 1


class PluginConfig(Config):
    enabled: bool = False
    mode: ReplyPluginMode = ReplyPluginMode.SHADOW


class MaterialForwardConfig(PluginConfig):
    scopes: dict[Target, PluginScope] = _plugin_scopes("review")
    options: MaterialOptions = MaterialOptions()


class GifReplyConfig(PluginConfig):
    scopes: dict[Target, PluginScope] = _plugin_scopes("deny")
    options: GifOptions = GifOptions()

    @field_validator("scopes")
    @classmethod
    def dm_only(cls, scopes):
        if any(s.internal_group != "deny" or s.internal_dm == "review" for s in scopes.values()):
            raise ValueError("表情仅支持单聊自动回复或禁用")
        return scopes


class ReplyPlugins(Config):
    material_forward: MaterialForwardConfig = MaterialForwardConfig()
    gif_reply: GifReplyConfig = GifReplyConfig()


class Workspace(Config):
    reply_plugins: ReplyPlugins = Field(default_factory=ReplyPlugins)
    media: MediaConfig = MediaConfig()
    workspace_id: Slug = "default"
    display_name: str = "默认工作区"
    vault_path: Path = Field(default_factory=sample_graph)
    auto_curate_on_agent_start: bool = True
    orchestration: Policy = Policy()
    graph_context: GraphContextConfig = Field(default_factory=GraphContextConfig)
    agents: Routing = Routing()
    dingtalk: DingConfig = DingConfig()
    feishu: FeishuConfig = FeishuConfig()
    predicates: list[str] = []
    simulator: SimulatorConfig = SimulatorConfig()
    simulator_window_sec: float = Field(5, ge=2, le=10)

    live_knowledge_spaces: list[LiveKnowledgeSpace] = Field(default_factory=list, max_length=20)
    enterprise_context: EnterpriseContextConfig = Field(default_factory=EnterpriseContextConfig)

    @model_validator(mode="before")
    @classmethod
    def inherit_connector_policies(cls, data):
        if not isinstance(data, dict):
            return data
        data = data.copy()
        old = Policy.model_validate(data.get("orchestration", {}))
        for cid in ("dingtalk", "feishu", "simulator"):
            platform = data.get(cid, {})
            if not isinstance(platform, dict):
                continue
            defaults = cls.model_fields[cid].default.reply_policy.model_dump()
            if "reply_policy" not in platform:
                defaults.update(old.model_dump(include=set(BadgePolicy.model_fields)))
                defaults["silence_seconds"] = (
                    data.get("simulator_window_sec", 5)
                    if cid == "simulator"
                    else old.silence_window_sec
                )
            elif isinstance(platform["reply_policy"], dict):
                defaults.update(platform["reply_policy"])
            else:
                continue
            data[cid] = {**platform, "reply_policy": defaults}
        return data

    @field_validator("live_knowledge_spaces")
    @classmethod
    def unique_live_space_ids(cls, spaces: list[LiveKnowledgeSpace]) -> list[LiveKnowledgeSpace]:
        if len({s.id for s in spaces}) != len(spaces):
            raise ValueError("知识库空间 ID 不能重复")
        return spaces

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
