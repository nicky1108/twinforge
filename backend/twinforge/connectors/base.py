import asyncio
import json
import re
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, Field, computed_field, field_validator

from twinforge.config import (
    BUILTIN_SYSTEM_AND_FUNCTIONAL_TYPES,
    DEFAULT_BADGE,
    BadgePolicy,
    ConnectorReplyPolicy,
    MessageFilterPolicy,
    Policy,
    TakeoverDetectionMode,
    digest,
)
from twinforge.privacy import redact
from twinforge.storage import now_ms

BADGE = DEFAULT_BADGE


def normalize_reply_text(text: str) -> str:
    return " ".join(text.split())


def _badge_prefix(text: str, badge: str) -> bool:
    if not badge or not text.startswith(badge):
        return False
    return (
        len(text) == len(badge)
        or text[len(badge)].isspace()
        or text[len(badge)] in "：:，,。！？!?;；·-|/、."
        or badge[0] + badge[-1] in ("[]", "【】", "()", "（）", "<>")
    )


def format_reply_text(reply_text: str, *, enabled: bool, badge_text: str) -> str:
    body, badge = reply_text.strip(), badge_text.strip()
    if not body or not enabled or not badge:
        return body
    while _badge_prefix(body, badge):
        body = body[len(badge) :].lstrip().lstrip("：:").lstrip()
    return f"{badge} {body}" if body else badge


def strip_reply_badge(text: str, *policies: BadgePolicy) -> str:
    badges = {BADGE}
    for policy in policies:
        badges.update((policy.reply_badge_text, *policy.legacy_reply_badges))
    text = text.strip()
    for badge in sorted(badges, key=len, reverse=True):
        while _badge_prefix(text, badge):
            text = text[len(badge) :].lstrip(" ：:\n\t")
    return text


class TrustZone(StrEnum):
    OWNER_SELF = "owner_self"
    INTERNAL_DM = "internal_dm"
    INTERNAL_GROUP = "internal_group"
    EXTERNAL = "external"


AttachmentSource = Literal[
    "dws_mget",
    "dws_resource",
    "lark_resource",
    "lark_mget",
    "feishu_openapi",
    "simulator",
    "unknown",
]
AttachmentRefType = Literal["mediaId", "image", "file_key", "message_mget", "simulator"]
AttachmentStatus = Literal[
    "pending",
    "ready",
    "converted",
    "failed",
    "skipped_limit",
    "unsupported",
]


class AttachmentMeta(BaseModel):
    """仅保存可审计元信息，绝不包含原始字节、base64、本地路径或凭据。"""

    attachment_id: str = Field(default_factory=lambda: uuid4().hex[:12])
    kind: Literal["image", "voice"] = "image"
    source: AttachmentSource = "unknown"
    media_ref: str | None = Field(None, exclude=True, repr=False)
    ref_type: AttachmentRefType | None = None
    mime_type: str | None = None
    size_bytes: int | None = None
    width: int | None = None
    height: int | None = None
    status: AttachmentStatus = "pending"
    error_code: str | None = None
    origin: Literal["body", "quote", "forward"] = "body"
    message_id: str | None = None

    def public(self):
        return self.model_dump(
            include={
                "kind",
                "mime_type",
                "size_bytes",
                "width",
                "height",
                "status",
                "origin",
                "error_code",
            },
            exclude_none=True,
        )


class ContentBlock(BaseModel):
    kind: Literal["text", "quote", "forward", "voice", "image", "unsupported"] = "text"
    text: str = ""
    media_ref: str | None = Field(None, exclude=True, repr=False)
    quoted_message_id: str | None = None
    forward_items: list[dict] = []
    raw_type: str | None = None
    attachment: AttachmentMeta | None = None


_SENDER_PRIORITY = ("digital_employee", "app", "bot", "system", "assistant", "user")
SENDER_TYPES = {*_SENDER_PRIORITY, "unknown"}
_MESSAGE_TYPES = BUILTIN_SYSTEM_AND_FUNCTIONAL_TYPES | {
    "text",
    "image",
    "voice",
    "audio",
    "video",
    "file",
    "post",
    "link",
    "markdown",
    "rich_text",
    "mixed",
    "sticker",
    "share_chat",
    "share_user",
    "merge_forward",
}
_TYPE_ALIASES = {
    "1": "text",
    "actioncard": "action_card",
    "interactivecard": "card",
    "feedcard": "card",
    "worknotice": "work_notice",
    "markdowncard": "markdown_card",
    "richtext": "rich_text",
}
_SENDER_FIELDS = ("senderType", "sender_type", "userType", "user_type", "senderRole", "sender_role")
_SENDER_FLAGS = {
    "digital_employee": ("isDigitalEmployee", "is_digital_employee"),
    "app": ("isApp", "is_app"),
    "bot": ("isRobot", "is_robot", "isBot", "is_bot"),
    "system": ("isSystem", "is_system", "isSystemMessage", "is_system_message"),
    "assistant": ("isAssistant", "is_assistant"),
}
_SENDER_ALIASES = {
    "robot": "bot",
    "application": "app",
    "digitalemployee": "digital_employee",
    "digital-employee": "digital_employee",
    "human": "user",
}


def wire_message_attributes(raw_msg_type, *sources):
    """Collect sender evidence across envelopes. Receiver IDs such as robotCode are unrelated."""
    roles = set()

    def collect(source, fields):
        for field in fields:
            if value := source.get(field):
                roles.add(str(value).strip().lower())
        for role, flags in _SENDER_FLAGS.items():
            if any(str(source.get(k)).strip().lower() in ("1", "true") for k in flags):
                roles.add(role)

    for source in sources:
        collect(source, _SENDER_FIELDS)
        if isinstance(sender := source.get("sender"), dict):
            collect(sender, (*_SENDER_FIELDS, "type", "role"))
    return _normalized_attributes(roles, raw_msg_type)


def message_attributes(sender_type, raw_msg_type, *, bot=False, digital=False, system=False):
    roles = {str(sender_type).strip().lower()}
    if digital:
        roles.add("digital_employee")
    if bot:
        roles.add("bot")
    if system:
        roles.add("system")
    return _normalized_attributes(roles, raw_msg_type)


def _normalized_attributes(roles, raw_msg_type):
    roles = {_SENDER_ALIASES.get(role, role) for role in roles}
    # Follow the filter priority but retain independent signals when a rule is disabled.
    sender = next((role for role in _SENDER_PRIORITY if role in roles), "unknown")
    raw = str(raw_msg_type or "text").strip()[:64]
    message = _TYPE_ALIASES.get(raw.lower(), raw.lower())
    return {
        "sender_type": sender,
        "message_type": message,
        "raw_msg_type": raw,
        "is_bot": "bot" in roles or "app" in roles,
        "is_digital_employee": "digital_employee" in roles,
        "is_system_message": "system" in roles or message in BUILTIN_SYSTEM_AND_FUNCTIONAL_TYPES,
        "is_assistant": "assistant" in roles,
    }


class EventEnvelope(BaseModel):
    schema_version: str = "1.0"
    connector_id: str
    workspace_id: str = "default"
    platform: Literal["dingtalk", "feishu", "simulator", "custom"]
    event_kind: Literal["message_received", "message_recalled", "read_receipt", "card_action"] = (
        "message_received"
    )
    event_id: str = Field(min_length=1)
    conversation_id: str = Field(min_length=1)
    conversation_type: Literal["dm", "group"] = "dm"
    message_id: str = Field(min_length=1)
    sender_id: str = Field(min_length=1)
    sender_open_id_verified: bool = Field(False, exclude=True)
    outbound_uuid: str = Field("", exclude=True, repr=False)
    action_name: str = Field("", exclude=True, repr=False)
    action_context: dict = Field(default_factory=dict, exclude=True, repr=False)
    sender_display_name: str = ""
    sender_type: str = ""
    message_type: str = ""
    raw_msg_type: str = ""
    is_digital_employee: bool = False
    is_system_message: bool = False
    is_assistant: bool = False
    is_from_owner: bool = False
    is_mention_owner: bool = False
    is_mention_all: bool = False
    is_bot: bool = False
    is_read: bool = False
    trust_zone: TrustZone = TrustZone.EXTERNAL
    blocks: list[ContentBlock] = []
    occurred_at_ms: int = Field(default_factory=now_ms, ge=0, lt=2**63)

    @field_validator("raw_msg_type")
    @classmethod
    def truncate_raw_type(cls, value):
        return value[:64]

    @computed_field
    @property
    def trace_id(self) -> str:
        return digest("trace", self.connector_id, self.conversation_id, self.message_id, self.event_id)

    @property
    def text(self):
        return "\n".join(block.text for block in self.blocks if block.text).strip()

    @property
    def primary_text(self):
        return "\n".join(b.text for b in self.blocks if b.kind == "text").strip()

    @property
    def image_blocks(self):
        return [b for b in self.blocks if b.kind == "image"]

    @property
    def has_images(self):
        return any(b.kind == "image" for b in self.blocks)

    @property
    def msg_kind(self):
        if self.has_images:
            return "text+image" if self.text else "image"
        return self.blocks[0].kind if self.blocks else "signal"

    def media_summary(self):
        items = [(b.attachment or AttachmentMeta()).public() for b in self.image_blocks]
        return {
            "image_count": len(items),
            "ready_count": sum(i["status"] in ("ready", "converted") for i in items),
            "failed_count": sum(i["status"] in ("failed", "unsupported") for i in items),
            "truncated_count": sum(i["status"] == "skipped_limit" for i in items),
            "items": items,
        }


class ConnectorCapabilities(BaseModel):
    supports_doc_link: bool = False
    supports_forward_message: bool = False
    supports_emotion: bool = False
    personal_identity: bool = False
    bot_identity: bool = True
    supports_read_status: bool = False
    supports_read_receipt_event: bool = False
    read_detection_support: Literal["native_event", "polling_heuristic", "unsupported"] = "unsupported"
    takeover_detection_note: str = ""
    supports_unread_safe_history: bool = False
    supports_quote_reply: bool = True
    supports_recall_event: bool = True
    supports_interactive_card: bool = False
    supports_media_download: bool = False

    def takeover_runtime(self, mode: TakeoverDetectionMode):
        effective = mode
        if mode == "owner_read" and not self.supports_read_receipt_event:
            effective = (
                "owner_read_polling_fallback"
                if self.read_detection_support == "polling_heuristic"
                else "owner_reply_degraded"
            )
        return {
            "configured_mode": mode,
            "effective_mode": effective,
            "degraded": effective != mode,
            "note": self.takeover_detection_note
            if mode == "owner_read"
            else "仅本人回复触发接管，忽略已读信号。",
        }


class ChoiceOption(BaseModel):
    id: str
    index: int
    title: str
    version: str = ""


class OutboundMessage(BaseModel):
    agent_id: str | None = None
    agent_name: str | None = None
    model_used: str = ""
    reply_badge_enabled: bool = True
    event: EventEnvelope
    text: str
    idempotency_key: str
    choices: tuple[ChoiceOption, ...] = ()


class DeliveryReceipt(BaseModel):
    status: Literal["SENT", "FAILED", "DELIVERY_UNKNOWN"]
    remote_message_id: str | None = Field(None, exclude=True, repr=False)


def _epoch_ms(value) -> int | None:
    if isinstance(value, str) and len(value) <= 19 and value.isdecimal():
        value = int(value)
    if type(value) is int and 0 <= value < 2**63:
        return value * 1000 if value < 10**11 else value
    return None


def timestamp(value, *fallbacks) -> int:
    """Use the first valid event time. Unzoned dws history uses Shanghai time."""
    for candidate in (value, *fallbacks):
        if isinstance(candidate, str):
            candidate = candidate.strip()
        if (ms := _epoch_ms(candidate)) is not None:
            return ms
        if not isinstance(candidate, str) or not candidate:
            continue
        try:
            dt = datetime.fromisoformat(candidate)
        except (ValueError, OverflowError):
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        ms = (dt - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)
        if ms >= 0:
            return ms
    return now_ms()


def fresh(value):
    # Signed webhooks must never inherit the event parser's fallback to the current time.
    ms = _epoch_ms(value)
    return ms is not None and abs(now_ms() - ms) < 300_000


def matches_known_badge(
    e: EventEnvelope, policy: BadgePolicy, workspace_policy: Policy | None = None
) -> bool:
    primary = e.primary_text
    if not primary and not any(b.kind in ("quote", "forward") for b in e.blocks):
        primary = e.text
    return BADGE in primary or any(
        _badge_prefix(primary, badge)
        for source in (policy, workspace_policy)
        if source
        for badge in (source.reply_badge_text, *source.legacy_reply_badges)
    )


@dataclass(frozen=True)
class FilterResult:
    reason: str | None = None
    matched_rule: str | None = None
    matched_value: str | None = None

    @property
    def excludes_context(self) -> bool:
        return self.matched_rule is not None or self.reason in (
            "BLOCKED_SENDER",
            "BLOCKED_CONVERSATION",
            "SELF_LOOP",
            "OFFICIAL_ACCOUNT",
        )

    def audit_match(self, e: EventEnvelope):
        # Only known enum values may cross the audit boundary. Platform type
        # strings can contain arbitrary user-controlled content.
        return {
            "reason_code": self.reason,
            "matched_rule": self.matched_rule,
            "matched_value": self.matched_value,
            "sender_type": e.sender_type if e.sender_type in SENDER_TYPES else "unknown",
            "message_type": e.message_type if e.message_type in _MESSAGE_TYPES else "unknown",
        }


def _keyword_match(e, reason, rule, keyword):
    # If a keyword is itself the entire name, ID or body, never echo it.
    value = redact(keyword)[:40]
    sensitive = {
        s.strip().casefold() for s in (e.sender_id, e.sender_display_name, e.primary_text, e.text)
    }
    candidates = {keyword.casefold(), value.casefold()}
    if rule == "ignored_text_patterns":
        candidates.add(keyword.removeprefix("^").casefold())
    if candidates & sensitive:
        value = "[已脱敏]"
    return FilterResult(reason, rule, value)


def _message_filter(e, rules: MessageFilterPolicy) -> FilterResult | None:
    sender = e.sender_id.strip().casefold()
    name = e.sender_display_name.strip().casefold()
    if any(value.casefold() in (sender, name) for value in rules.allowed_senders):
        return None
    kind = e.sender_type.lower()
    if rules.filter_bots_and_digital_employees and (
        e.is_bot or e.is_digital_employee or kind in ("app", "bot", "digital_employee")
    ):
        value = (
            "digital_employee"
            if e.is_digital_employee or kind == "digital_employee"
            else ("app" if kind == "app" else "bot")
        )
        return FilterResult(
            "FILTERED_BOT_OR_DIGITAL_EMPLOYEE", "filter_bots_and_digital_employees", value
        )
    message = e.message_type.lower()
    if rules.filter_system_and_functional_messages and (
        e.is_system_message or kind == "system" or message in BUILTIN_SYSTEM_AND_FUNCTIONAL_TYPES
    ):
        return FilterResult(
            "FILTERED_SYSTEM_OR_FUNCTIONAL",
            "filter_system_and_functional_messages",
            message if message in BUILTIN_SYSTEM_AND_FUNCTIONAL_TYPES else "system",
        )
    if rules.filter_assistant_accounts:
        if e.is_assistant or kind == "assistant":
            return FilterResult("FILTERED_ASSISTANT_ACCOUNT", "filter_assistant_accounts", "assistant")
        for word in rules.assistant_keywords:
            if word.casefold() in name:
                return _keyword_match(e, "FILTERED_ASSISTANT_ACCOUNT", "assistant_keywords", word)
    for word in rules.ignored_sender_keywords:
        if word.casefold() in name or word.casefold() in sender:
            return _keyword_match(e, "FILTERED_CUSTOM_SENDER", "ignored_sender_keywords", word)
    if rules.ignored_message_types:
        types = {message, e.raw_msg_type.lower()}
        types.update(block.raw_type.lower() for block in e.blocks if block.raw_type)
        for value in rules.ignored_message_types:
            if value in types:
                return _keyword_match(e, "FILTERED_CUSTOM_MESSAGE_TYPE", "ignored_message_types", value)
    if rules.ignored_text_patterns:
        text = redact(e.primary_text or e.text).casefold()
        for pattern in rules.ignored_text_patterns:
            # No regular expression evaluation, even for strings with metacharacters.
            term = pattern.casefold()
            matched = text.startswith(term[1:]) if term.startswith("^") else term in text
            if matched:
                return _keyword_match(e, "FILTERED_CUSTOM_TEXT", "ignored_text_patterns", pattern)
    return None


def filter_decision(
    e: EventEnvelope,
    policy: Policy,
    hash_id,
    *,
    connector_policy: ConnectorReplyPolicy | None = None,
    is_self_reply=None,
) -> FilterResult:
    if e.event_kind == "message_received":
        if (is_self_reply and is_self_reply(e)) or matches_known_badge(
            e, connector_policy or policy, policy
        ):
            return FilterResult("SELF_LOOP")
        if e.is_from_owner or e.trust_zone == TrustZone.OWNER_SELF:
            return FilterResult()
    if e.event_kind in ("message_recalled", "read_receipt"):
        return FilterResult()
    # Read status controls takeover in the scheduler, never access to message content.
    for kind, value in (("sender", e.sender_id), ("conversation", e.conversation_id)):
        h = hash_id(value)
        allowed = getattr(policy, f"allowed_{kind}_hashes")
        if h in getattr(policy, f"blocked_{kind}_hashes") or (allowed and h not in allowed):
            return FilterResult(f"BLOCKED_{kind.upper()}")
    if connector_policy is not None:
        if match := _message_filter(e, connector_policy.message_filter):
            return match
    elif e.is_bot or any(re.search(r, e.sender_display_name) for r in policy.official_account_regex):
        return FilterResult("OFFICIAL_ACCOUNT")
    if not policy.work_hours.active():
        return FilterResult("WORK_HOURS_OFF")
    if e.is_mention_all or (e.conversation_type == "group" and not e.is_mention_owner):
        return FilterResult("NOT_DIRECTED")
    if (
        e.event_kind != "message_received"
        or (
            not e.text
            and not e.has_images
            and not any(b.kind == "voice" and b.media_ref for b in e.blocks)
        )
        or any(b.kind == "unsupported" for b in e.blocks)
    ):
        return FilterResult("UNSUPPORTED_TYPE")
    return FilterResult()


def filter_reason(
    e: EventEnvelope, policy: Policy, hash_id, is_self_reply=None, *, connector_policy=None
):
    return filter_decision(
        e, policy, hash_id, connector_policy=connector_policy, is_self_reply=is_self_reply
    ).reason


class UnavailableHistory(list):
    """An optional history source failed. Keep list compatibility without sharing state across chats."""

    def __init__(self, error):
        super().__init__()
        self.reason = (
            "REMOTE_TIMEOUT"
            if isinstance(error, (TimeoutError, httpx.TimeoutException))
            else "REMOTE_ERROR"
        )


class IMConnector(ABC):
    read_status_delay_ms = 0

    def __init__(self, workspace_id="default", config=None):
        self.workspace_id = workspace_id
        self.init(config)
        self.signals = deque(maxlen=1024)
        self.tasks = set()
        self.connected = False
        self._self_reply_checker = None

    def bind_self_reply_checker(self, fn):
        self._self_reply_checker = fn

    def is_self_reply(self, item):
        if self._self_reply_checker:
            return self._self_reply_checker(item)
        return BADGE in item.text

    def init(self, config, secrets=None):
        self.config = config

    def capabilities(self):
        return ConnectorCapabilities()

    def health_check(self):
        return self.connected

    def subscribe(self, on_event):
        self.on_event = on_event

    def observe(self, e):
        if e.is_from_owner or e.event_kind in ("read_receipt", "message_recalled") or e.is_read:
            self.signals.append(
                (
                    e.conversation_id,
                    e.message_id,
                    e.occurred_at_ms,
                    "RECALLED"
                    if e.event_kind == "message_recalled"
                    else "READ_STATUS_TRUE"
                    if e.event_kind == "read_receipt" or (e.is_read and not e.is_from_owner)
                    else "OWNER_REPLIED",
                )
            )

    async def fetch_history(self, conv_id, limit=15, *, mark_as_read=False):
        if mark_as_read:
            raise ValueError("禁止标记已读")
        return []

    async def check_read_state(self, conv_id, message_ids):
        return any(
            c == conv_id and mid in message_ids and reason == "READ_STATUS_TRUE"
            for c, mid, _, reason in self.signals
        )

    async def history_for(self, events):
        return await self.fetch_history(events[0].conversation_id, mark_as_read=False)

    async def fetch_context_history(self, events, *, timeout_sec=2.5):
        """Best effort only. A mandatory takeover check retains its fail-closed semantics."""
        try:
            history = await asyncio.wait_for(self.history_for(events), timeout_sec)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, httpx.HTTPError) as exc:
            history = UnavailableHistory(exc)
        reason = getattr(history, "reason", "")
        return history, bool(reason), reason

    async def takeover(self, events, *, detection_mode: TakeoverDetectionMode = "owner_read"):
        reason, _ = await self.inspect_takeover(events, detection_mode=detection_mode)
        return reason

    def _owner_after_batch(self, events, message_id, occurred_at_ms):
        return occurred_at_ms >= min(e.occurred_at_ms for e in events)

    async def inspect_takeover(self, events, *, detection_mode: TakeoverDetectionMode = "owner_read"):
        history = await self.history_for(events)
        return await self._takeover_reason(events, history, detection_mode), history

    async def _takeover_reason(self, events, history, detection_mode):
        detect_read = detection_mode == "owner_read"
        conv = events[0].conversation_id
        ids = {e.message_id for e in events}
        # History may be newest first. Let earlier echoes claim their IDs before a
        # later human reply with the same text, even if the echo predates this batch.
        self_replies = {
            item.message_id
            for item in sorted(history, key=lambda item: item.occurred_at_ms)
            if (item.is_from_owner or item.is_bot) and self.is_self_reply(item)
        }
        for item in history:
            if (
                item.is_from_owner
                and item.event_kind == "message_received"
                and self._owner_after_batch(events, item.message_id, item.occurred_at_ms)
                and item.message_id not in self_replies
            ):
                return "OWNER_REPLIED"
            if item.message_id in ids:
                if item.event_kind == "message_recalled":
                    return "RECALLED"
                if detect_read and (item.is_read or item.event_kind == "read_receipt"):
                    return "READ_STATUS_TRUE"
        # A button click does not create an unread IM. Explicit read and owner signals still apply.
        if (
            detect_read
            and self.capabilities().supports_read_status
            and not all(e.action_context for e in events)
        ):
            latest = max(e.occurred_at_ms for e in events)
            ready = not self.read_status_delay_ms or now_ms() - latest >= self.read_status_delay_ms
            if ready and await self.check_read_state(conv, ids):
                return "READ_STATUS_TRUE"
        for chat, mid, ts, reason in reversed(self.signals):
            if reason == "READ_STATUS_TRUE" and not detect_read:
                continue
            if chat == conv and (
                (reason == "OWNER_REPLIED" and self._owner_after_batch(events, mid, ts))
                or (reason != "OWNER_REPLIED" and mid in ids)
            ):
                return reason

    async def download_media(self, event, block, directory):
        raise NotImplementedError("当前连接器未启用媒体下载")

    async def download_message_images(
        self,
        message_id,
        conversation_id,
        blocks,
        directory,
        *,
        timeout_sec=20,
        max_bytes=5 * 1024 * 1024,
    ):
        raise NotImplementedError("当前连接器未启用图片下载")

    def release_media(self, events):
        """Release in-memory resources once a message leaves the queue."""

    @abstractmethod
    async def send_reply(self, message: OutboundMessage) -> DeliveryReceipt: ...

    async def send_action(self, action) -> DeliveryReceipt:
        return DeliveryReceipt(status="FAILED")

    def watch(self, cmd, parser, env=None):
        async def consume():
            delay = 1
            while True:
                proc = None
                try:
                    proc = await asyncio.create_subprocess_exec(
                        *cmd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL,
                        env=env,
                        limit=2**20,
                    )
                    self.connected = True
                    async for line in proc.stdout:
                        try:
                            event = parser(json.loads(line))
                            if isinstance(event, EventEnvelope):
                                await self.on_event(event)
                                delay = 1
                        except (ValueError, KeyError, TypeError, AttributeError):
                            continue
                except (OSError, ValueError):
                    self.connected = False
                finally:
                    self.connected = False
                    if proc and proc.returncode is None:
                        proc.terminate()
                        try:
                            await asyncio.wait_for(proc.wait(), 3)
                        except TimeoutError:
                            proc.kill()
                            await proc.wait()
                await asyncio.sleep(delay)
                delay = min(60, delay * 2)

        self.tasks.add(asyncio.create_task(consume()))

    async def shutdown(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


class ConnectorRegistry:
    def __init__(self):
        self.items = {}

    def register(self, name, connector: IMConnector):
        if name in self.items:
            raise ValueError("连接器已存在")
        self.items[name] = connector

    def get(self, name):
        return self.items[name]

    def describe(self, routes, simulator_window_sec):
        """Keep platform availability separate from hosted Agent routability."""
        items = []
        for route in routes:
            name = route["connector_id"]
            conn = self.get(name)
            items.append(
                {
                    "id": name,
                    "available": route["available"],
                    "capabilities": conn.capabilities(),
                    "config": conn.config.model_dump(exclude={"reply_policy"})
                    if conn.config
                    else {"silence_sec": simulator_window_sec, "enabled": True},
                    "binding": {k: v for k, v in route.items() if k != "available"},
                }
            )
        return items

    async def shutdown(self):
        await asyncio.gather(*(c.shutdown() for c in self.items.values()))
