"""Ephemeral, scoped IM history. Only the allowlisted projection may enter the audit log."""

from collections import OrderedDict, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from twinforge.connectors.base import EventEnvelope, normalize_reply_text, strip_reply_badge
from twinforge.knowledge.guard import is_sensitive_hr_topic
from twinforge.privacy import redact

TurnRole = Literal["self", "other", "assistant"]
TurnSource = Literal["remote", "local_cache", "simulator"]
ContextSource = Literal["remote+local_cache", "remote", "local_cache", "simulator", "none"]
OMITTED = "[敏感人事消息已省略]"


def format_relative_time(event_ms: int, ref_ms: int) -> str:
    seconds = max(0, (ref_ms - event_ms) // 1000)
    if seconds < 45:
        return "刚刚"
    if seconds < 60:
        return f"{seconds}秒前"
    if seconds < 3600:
        return f"{seconds // 60}分钟前"
    if seconds < 86400:
        return f"{seconds // 3600}小时前"
    return "昨天" if seconds < 172800 else f"{seconds // 86400}天前"


def _clean(text):
    return OMITTED if is_sensitive_hr_topic(text) else redact(text)[:300]


class ConversationTurn(BaseModel):
    message_id: str = Field("", repr=False)
    role: TurnRole
    sender_name: str = Field("", repr=False)
    text: str = Field("", repr=False)
    kind: str = "text"
    occurred_at_ms: int
    relative_time: str = "刚刚"
    is_current_batch: bool = False
    is_ai_reply: bool = False
    source: TurnSource = "local_cache"
    trust_zone: str = ""


def _turn(event, *, source, ai=False, strip_badge=strip_reply_badge):
    role = "assistant" if ai else "self" if event.is_from_owner else "other"
    text = event.text or {"image": "[图片]", "voice": "[语音]"}.get(event.msg_kind, "")
    return ConversationTurn(
        message_id=event.message_id,
        role=role,
        sender_name="我(AI分身)"
        if ai
        else "我"
        if event.is_from_owner
        else redact(event.sender_display_name)[:64] or "对方",
        text=_clean(strip_badge(text) if ai else text),
        kind=event.msg_kind,
        occurred_at_ms=event.occurred_at_ms,
        is_ai_reply=ai,
        source=source,
        trust_zone=event.trust_zone,
    )


class ConversationContext(BaseModel):
    turns: list[ConversationTurn] = Field(default_factory=list, repr=False)
    source: ContextSource = "none"
    degraded: bool = False
    degrade_reason: str = ""
    remote_count: int = 0
    cache_count: int = 0
    history_count: int = 0
    current_batch_count: int = 0
    time_span_sec: int = 0
    has_recent_owner_message: bool = False
    last_owner_message_age_sec: int | None = None
    last_before_batch_role: Literal["self", "other", "assistant", ""] = ""

    def prompt_turns(self) -> list[dict]:
        return [
            {"role": t.role, "sender": t.sender_name, "relative_time": t.relative_time, "text": t.text}
            for t in self.turns
            if not t.is_current_batch
        ]

    def history_search_text(self, max_turns=6, max_chars=600):
        texts = [t.text for t in self.turns if not t.is_current_batch and t.text and t.text != OMITTED]
        return "\n".join(texts[-max_turns:])[-max_chars:] if max_turns > 0 and max_chars > 0 else ""

    def audit_summary(self):
        return {
            "source": self.source,
            "remote_count": self.remote_count,
            "cache_count": self.cache_count,
            "history_count": self.history_count,
            "current_batch_count": self.current_batch_count,
            "time_span_sec": self.time_span_sec,
            "has_recent_owner_message": self.has_recent_owner_message,
            "last_owner_message_age_sec": self.last_owner_message_age_sec,
            "last_before_batch_role": self.last_before_batch_role,
            "degraded": self.degraded,
            "degrade_reason": self.degrade_reason
            if self.degrade_reason in ("REMOTE_TIMEOUT", "REMOTE_ERROR")
            else "",
            "preview": [
                {
                    "role": t.role,
                    "relative_time": t.relative_time,
                    "kind": t.kind,
                    "char_count": len(t.text),
                    "is_ai_reply": t.is_ai_reply,
                    "is_current_batch": t.is_current_batch,
                }
                for t in self.turns[-12:]
            ],
        }


@dataclass
class _Chat:
    turns: deque[ConversationTurn]
    generation: int


class ConversationBuffer:
    """The scheduler's event loop owns all mutations. Never cache attachments or raw events."""

    def __init__(self, max_conversations=200, max_turns=30, ttl_sec=21600):
        self.max_conversations = max_conversations
        self.max_turns = max_turns
        self.ttl_sec = ttl_sec
        self._chats: OrderedDict[tuple[str, str], _Chat] = OrderedDict()
        self._initial_generation = 0

    def _append(self, key, turn):
        chat = self._chats.get(key)
        if chat is None:
            chat = self._chats[key] = _Chat(deque(maxlen=self.max_turns), self._initial_generation)
        else:
            # Inbound events are recorded before the scheduler reads recent history.
            self._expire(key, chat, turn.occurred_at_ms)
        self._chats.move_to_end(key)
        chat.turns.append(turn)
        if len(self._chats) > self.max_conversations:
            _, evicted = self._chats.popitem(last=False)
            # Never reuse an evicted generation, without keeping an unbounded map of chat IDs.
            self._initial_generation = max(self._initial_generation, evicted.generation + 1)

    def _expire(self, key, chat, now_at_ms):
        if not chat.turns:
            return
        cutoff = now_at_ms - self.ttl_sec * 1000
        chat.turns = deque((t for t in chat.turns if t.occurred_at_ms >= cutoff), maxlen=self.max_turns)
        if not chat.turns:
            self.clear_conversation(*key)

    def record_event(
        self, event: EventEnvelope, *, is_ai_reply=False, source: TurnSource = "local_cache"
    ):
        key = event.connector_id, event.conversation_id
        if event.event_kind == "message_recalled":
            self.remove_message(*key, event.message_id)
        elif event.event_kind == "message_received":
            self._append(key, _turn(event, source=source, ai=is_ai_reply))

    def record_outbound(
        self, connector_id, conversation_id, message_id, text, occurred_at_ms, *, trust_zone=""
    ):
        self._append(
            (connector_id, conversation_id),
            ConversationTurn(
                message_id=message_id,
                role="assistant",
                is_ai_reply=True,
                sender_name="我(AI分身)",
                text=_clean(strip_reply_badge(text)),
                occurred_at_ms=occurred_at_ms,
                trust_zone=trust_zone,
            ),
        )

    def remove_message(self, connector_id, conversation_id, message_id):
        key = connector_id, conversation_id
        if chat := self._chats.get(key):
            chat.turns = deque(
                (t for t in chat.turns if t.message_id != message_id), maxlen=self.max_turns
            )

    def clear_conversation(self, connector_id, conversation_id):
        key = connector_id, conversation_id
        if chat := self._chats.get(key):
            chat.turns.clear()
            chat.generation += 1
            self._chats.move_to_end(key, last=False)

    def session_anchor(self, connector_id, conversation_id) -> str:
        """Keep the hosted session stable as the bounded turn window slides."""
        chat = self._chats.get((connector_id, conversation_id))
        return str(chat.generation) if chat else ""

    def clear_connector(self, connector_id):
        for key in list(self._chats):
            if key[0] == connector_id:
                self.clear_conversation(*key)

    def recent(self, connector_id, conversation_id, *, now_at_ms: int, max_age_sec=21600):
        key = connector_id, conversation_id
        chat = self._chats.get(key)
        if not chat or not chat.turns:
            return []
        self._chats.move_to_end(key)
        self._expire(key, chat, now_at_ms)
        return [t for t in chat.turns if now_at_ms - t.occurred_at_ms <= max_age_sec * 1000]


def _merge(turns, incoming):
    # Remote rows arrive first. Keep their content and restore a locally verified AI identity.
    for prior in turns:
        same_id = prior.message_id and prior.message_id == incoming.message_id
        echo = (
            incoming.text
            and incoming.text != OMITTED
            and (prior.role == "other") == (incoming.role == "other")
            and abs(prior.occurred_at_ms - incoming.occurred_at_ms) <= 10_000
            and normalize_reply_text(prior.text) == normalize_reply_text(incoming.text)
        )
        if same_id or echo:
            if incoming.is_ai_reply:
                prior.is_ai_reply, prior.role, prior.sender_name = True, "assistant", "我(AI分身)"
            elif prior.sender_name in ("", "对方") and incoming.sender_name:
                prior.sender_name = incoming.sender_name
            return
    turns.append(incoming)


def build_conversation_context(
    current_events: Sequence[EventEnvelope],
    *,
    remote_history: Sequence[EventEnvelope] = (),
    cached_turns: Sequence[ConversationTurn] = (),
    is_self_reply: Callable[[EventEnvelope], bool] | None = None,
    badge_stripper: Callable[[str], str] | None = None,
    remote_degraded=False,
    degrade_reason="",
    max_history_turns=10,
    max_age_sec=86400,
    recent_owner_window_sec=1800,
    max_total_chars=2400,
) -> ConversationContext:
    if not current_events:
        return ConversationContext()
    last = current_events[-1]
    ref = max(e.occurred_at_ms for e in current_events)
    simulator = last.platform == "simulator"
    remote = [
        e
        for e in remote_history
        if (e.workspace_id, e.connector_id, e.conversation_id, e.trust_zone)
        == (last.workspace_id, last.connector_id, last.conversation_id, last.trust_zone)
    ]
    exclude = {e.message_id for e in current_events} | {
        e.message_id for e in remote if e.event_kind == "message_recalled"
    }

    def eligible(item):
        return (
            item.message_id not in exclude and -5000 <= ref - item.occurred_at_ms <= max_age_sec * 1000
        )

    turns = []
    remote_count = cache_count = 0
    for event in sorted(remote, key=lambda e: e.occurred_at_ms):
        if event.event_kind != "message_received" or not eligible(event):
            continue
        ai = (event.is_from_owner or event.is_bot) and bool(is_self_reply and is_self_reply(event))
        if simulator and event.is_bot:
            ai = True
        _merge(
            turns,
            _turn(
                event,
                source="simulator" if simulator else "remote",
                ai=ai,
                strip_badge=badge_stripper or strip_reply_badge,
            ),
        )
        remote_count += 1
    for t in cached_turns:
        if not eligible(t) or (t.trust_zone and t.trust_zone != last.trust_zone):
            continue
        _merge(
            turns,
            t.model_copy(
                update={
                    "is_current_batch": False,
                    "sender_name": redact(t.sender_name)[:64],
                    "text": _clean(t.text),
                }
            ),
        )
        cache_count += 1
    turns.sort(key=lambda t: (t.occurred_at_ms, t.source == "local_cache", t.message_id))
    history = []
    for turn in reversed(turns):
        if len(history) >= max_history_turns or max_total_chars <= 0:
            break
        turn.text = turn.text[:max_total_chars]
        max_total_chars -= len(turn.text)
        history.append(turn)
    history.reverse()
    current = [_turn(e, source="simulator" if simulator else "local_cache") for e in current_events]
    for t in current:
        t.is_current_batch = True
    for t in history + current:
        t.relative_time = format_relative_time(t.occurred_at_ms, ref)
    age_ms = next((max(0, ref - t.occurred_at_ms) for t in reversed(history) if t.role == "self"), None)
    return ConversationContext(
        turns=history + current,
        source="simulator"
        if simulator
        else "remote+local_cache"
        if remote_count and cache_count
        else "remote"
        if remote_count
        else "local_cache"
        if cache_count
        else "none",
        degraded=remote_degraded,
        degrade_reason=degrade_reason,
        remote_count=remote_count,
        cache_count=cache_count,
        history_count=len(history),
        current_batch_count=len(current),
        time_span_sec=(ref - min(t.occurred_at_ms for t in history + current)) // 1000,
        last_owner_message_age_sec=age_ms // 1000 if age_ms is not None else None,
        has_recent_owner_message=age_ms is not None and age_ms <= recent_owner_window_sec * 1000,
        last_before_batch_role=history[-1].role if history else "",
    )
