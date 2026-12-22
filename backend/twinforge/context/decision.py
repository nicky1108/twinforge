"""Deterministic checks around the model's IM decision. Never log free-form model reasons."""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from twinforge.connectors.base import EventEnvelope
from twinforge.knowledge.guard import SENSITIVE_HR_REPLY

from .conversation import ConversationContext

if TYPE_CHECKING:
    from twinforge.agents.base import AgentResponse


NO_REPLY_REASON_CODES = {
    "context_closed_ack": "CONTEXT_CLOSED_ACK",
    "pure_pleasantry_closing": "CONTEXT_PLEASANTRY_CLOSING",
    "owner_already_handled": "CONTEXT_OWNER_HANDLED",
    "group_chatter_no_need": "CONTEXT_GROUP_NO_NEED",
    "info_only_no_action": "CONTEXT_INFO_ONLY",
    "cliche_suppressed_no_reply": "CLICHE_SUPPRESSED_NO_REPLY",
}
DEFAULT_NO_REPLY_CODE = "CONTEXT_NO_REPLY"
REASONS = {
    "CONTEXT_CLOSED_ACK": "语境已闭环确认",
    "CONTEXT_PLEASANTRY_CLOSING": "纯礼节收尾",
    "CONTEXT_OWNER_HANDLED": "本人前文已处理",
    "CONTEXT_GROUP_NO_NEED": "群聊语境无需补充",
    "CONTEXT_INFO_ONLY": "纯信息同步",
    DEFAULT_NO_REPLY_CODE: "结合上下文判断无需回复",
    "CLICHE_SUPPRESSED_NO_REPLY": "已拦截客服套话并跳过回复",
    "AUTO_REPLY": "语境判断需要回复",
    "SENSITIVE_HR_TOPIC": "敏感人事问题，固定婉拒",
    "AGENT_DECLINED": "未生成有效回复",
}
# A short acknowledgement can span multiple messages. Keep any question or request beside it.
_CLOSED_ACK = re.compile(r"没\s*(?:什\s*么|啥)\s*(?:问\s*题|事)了?|辛\s*苦\s*你\s*了(?=\W|$)")
_REQUIRED = {
    "question": re.compile(
        r"[?？]|[吗么呢](?:[。!！,，\s]|$)|几点|几号|哪[里儿个位天]|多少|怎么|如何|是否|能否|能不能|"
        r"可不可以|行不行|有没有|什么时候|啥时候|谁来|谁负责|什么|为啥|要不要|可否|几时|是不是|在哪|咋办|要多久"
    ),
    "action_request": re.compile(
        r"麻烦|帮我|帮忙|帮看|看下|看一下|确认一下|核实一下|发我|发一下|发给|拉一下|安排一下|推进|跟进|"
        r"审批|评审|处理一下|反馈一下|同步一下|查一下|给一下|需要你|等你|待办|请(?:你|您|帮|确认|处理|安排|提交|回复|同步|发送)|"
        r"记得|别忘|辛苦你|提交|对接一下|对下|给我|交给你|你来|你负责|回我|帮个忙|帮着|"
        r"发过来|发一份|发一版|发下|处理下|确认下|同步下|转给|你把|请.{0,12}(?:完成|给出|提供|发来)"
    ),
    "schedule_change": re.compile(
        r"改期|改到|改成|改为|提前|推迟|延期|取消|换个时间|换地方|改一下|集合|碰面|几点出发|开会|约一下|会议室|"
        r"改时间|延后|挪到|调整到|改在|改约|改地点|改签|见面|改晚|换到|改至|推后|"
        r"(?:时间|地点|日程|行程).{0,4}(?:变更|有变|调整)"
    ),
    "pending_follow_up": re.compile(
        r"进展|进度|好了没|好了吗|结果呢|结果出来|有结果|有结论|还没|收到了吗|看了吗|搞定了没|怎么样了"
    ),
}
_PLEASANTRY = re.compile(
    r"(?:好[的嘞啊呀哒嘛]?|可以|收到[了]?|行|没问题|ok|嗯|明白[了]?|了解[了]?|知道了|谢谢[你您]?|辛苦[了]?|再见|拜拜|晚安|不客气)+",
    re.IGNORECASE,
)


def detect_must_reply_signals(
    events: list[EventEnvelope], conv_ctx: ConversationContext, *, sensitive=False
) -> list[str]:
    signals = []
    if sensitive:
        signals.append("sensitive_hr")
    if any(event.has_images for event in events):
        signals.append("has_images")
    text = "\n".join(e.text for e in events)
    remaining = _CLOSED_ACK.sub(" ", text)
    joined = re.sub(r"\s+", "", remaining)
    signals.extend(
        code
        for code, pattern in _REQUIRED.items()
        if pattern.search(remaining) or pattern.search(joined)
    )
    if not conv_ctx.history_count and len(re.sub(r"[\W_]", "", text)) > 4:
        compact = re.sub(r"[\W_]", "", remaining)
        if compact and not _PLEASANTRY.fullmatch(compact):
            signals.append("cold_start_substantive")
    return signals


_CLOSING = (
    r"如有(?:任何)?(?:需要|疑问|问题)(?:请)?随时联系我?"
    r"|请问还有什么可以帮(?:助)?您(?:的)?吗?"
    r"|感谢您的(?:理解|支持|配合|反馈)"
)
_PURE_CLICHE_REPLY = re.compile(
    r"(?:好的?|收到|知道了|明白|了解){0,3}"
    r"(?:这边我(?:先)?(?:确认|核实|看|跟进|了解)(?:一下)?(?:具体)?(?:安排|情况|细节|进度)?(?:再|后)?(?:回复|回|同步|告知)你?"
    r"|这边为您(?:核实|确认|跟进|处理)(?:一下)?|" + _CLOSING + r")"
)
_TRAILING_CLICHE = re.compile(r"(?:" + _CLOSING + r")[。!！?？\s]*$")


def is_pure_cliche(text: str) -> bool:
    body = re.sub(r"[，,。.!！?？、\s]+", "", text)
    return len(body) <= 45 and bool(_PURE_CLICHE_REPLY.fullmatch(body))


def strip_trailing_cliche(text: str) -> str:
    match = _TRAILING_CLICHE.search(text)
    if match:
        body = text[: match.start()].rstrip().rstrip("，,").rstrip()
        if len(re.sub(r"[\W_]", "", body)) >= 2:
            return body
    return text


@dataclass
class ReplyDecision:
    action: str
    reason_code: str
    must_reply_signals: list[str]
    context_state: str = "unknown"
    no_reply_overridden: bool = False
    cliche_guard_triggered: bool = False
    retry: bool = False

    def to_meta(self):
        return {
            "action": self.action,
            "reason_code": self.reason_code,
            "reason": REASONS[self.reason_code],
            "context_state": self.context_state,
            "must_reply_signals": self.must_reply_signals,
            "no_reply_overridden": self.no_reply_overridden,
            "cliche_guard_triggered": self.cliche_guard_triggered,
        }

    def simulator_summary(self, conv_ctx, graph_summary):
        return {
            **self.to_meta(),
            "context_summary": conv_ctx.audit_summary(),
            "graph_summary": graph_summary,
        }


def evaluate_reply_decision(
    answer: "AgentResponse",
    events,
    conv_ctx,
    style_summary=None,
    *,
    sensitive=False,
    previous: ReplyDecision | None = None,
) -> ReplyDecision:
    """One retry budget shared by both guards. A rejected draft must never reach dispatch."""
    signals = detect_must_reply_signals(events, conv_ctx, sensitive=sensitive)
    decision = ReplyDecision("reply", "AUTO_REPLY", signals, answer.context_state)
    if previous:
        decision.no_reply_overridden = previous.no_reply_overridden
        decision.cliche_guard_triggered = previous.cliche_guard_triggered
    if sensitive:
        decision.no_reply_overridden = answer.action == "no_reply"
        decision.reason_code = "SENSITIVE_HR_TOPIC"
        answer.action, answer.reply_text = "reply", SENSITIVE_HR_REPLY
        answer.citations = []
        return decision
    if answer.action == "no_reply":
        if not signals:
            decision.action = "no_reply"
            decision.reason_code = NO_REPLY_REASON_CODES.get(
                answer.decision_reason, DEFAULT_NO_REPLY_CODE
            )
            return decision
        decision.no_reply_overridden = True
        decision.retry = previous is None
    elif answer.action == "reply" and answer.reply_text.strip():
        if not is_pure_cliche(answer.reply_text):
            trimmed = strip_trailing_cliche(answer.reply_text)
            decision.cliche_guard_triggered |= trimmed != answer.reply_text
            answer.reply_text = trimmed
            return decision
        decision.cliche_guard_triggered = True
        if not signals and (
            conv_ctx.last_before_batch_role == "self" or answer.context_state == "closed_ack"
        ):
            decision.action = "no_reply"
            decision.reason_code = "CLICHE_SUPPRESSED_NO_REPLY"
            return decision
        decision.retry = previous is None
    if not decision.retry:
        decision.action, decision.reason_code = "skip", "AGENT_DECLINED"
    return decision
