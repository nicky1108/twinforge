"""Deterministic per-batch sampling; serious contexts always take precedence."""

import re

from twinforge.config import digest
from twinforge.knowledge.guard import is_sensitive_hr_topic

_DENY = re.compile(
    r"人事|财务|财报|发票|报销|合同|签约|审批|批准|报价|价格|付款|打款|预算|金额|承诺|投诉|争议|"
    r"事故|故障|告警|异常|紧急|着急|尽快|马上|催|道歉|抱歉|对不起|生气|难过|伤心|糟糕|失望|不满|"
    r"失败|不行|不开心|烦|哭|😢|😡|待办|任务|排期|会议|开会|改期|提交|跟进|进度|截止|帮我|处理|"
    r"确认一下|安排|文档|文件|链接|资料|材料|转发|发我|保密|接管|出事|担心|崩溃|倒霉|"
    r"不高兴|不舒服|难受|不太好|不太开心|延误|逾期|着急|立即|火速|加急|抓紧|[?？]|"
    r"(?<![a-z])(?:hr|finance|contract|approval|quote|complaint|incident|urgent|negative|todo|"
    r"business_todo|material_request|deadline|sorry|takeover|no_reply|angry|sad|unhappy)(?![a-z])",
    re.IGNORECASE,
)
_LIGHT = re.compile(
    r"哈哈|嘿嘿|好耶|太棒|开心|太好|好棒|赞|好嘞|笑死|厉害|棒极|真好|好玩|有趣|😂|🎉|😄|👍|\b(?:haha|wow|yay)\b",
    re.IGNORECASE,
)
_SHORT = re.compile(
    r"(?:好[呀啊嘞的耶]?|赞|哈哈+|嘿嘿|收到|太棒了?|恭喜|谢谢|厉害|耶|棒|👍|😄|🎉|[!！。～~\s])+"
)


def scene_for(text, draft="", *, no_reply=False, takeover=False, material_request=False, signals=()):
    if no_reply or takeover or not draft.strip():
        return "", "NO_REPLY" if not takeover else "TAKEOVER"
    if material_request:
        return "", "MATERIAL_REQUEST"
    if set(signals) - {"cold_start_substantive"}:
        return "", "BUSINESS_TODO"
    both = text + " " + draft
    if is_sensitive_hr_topic(both) or _DENY.search(both) or len(text) > 100 or len(draft) > 120:
        return "", "SERIOUS_CONTEXT"
    if re.search("恭喜|庆祝|成功啦|好消息|🎉", text):
        return "celebration", ""
    if re.search("谢谢|感谢|多谢", text):
        return "thanks", ""
    return ("casual_chat", "") if _LIGHT.search(text) else ("", "NO_SCENE")


def sample(batch_id, purpose="sample"):
    return int(digest("gif_reply", batch_id, purpose)[:13], 16) / 2**52


def select(ctx, scene, catalog):
    options = ctx.ws.reply_plugins.gif_reply.options
    if ctx.relation not in options.relation_tiers or ctx.relation not in (
        "familiar_peer",
        "internal_general",
    ):
        return None, "RELATION"
    if sample(ctx.batch_id) >= options.probability:
        return None, "SAMPLED_OUT"
    eligible = []
    reason = "NO_REVIEWED_EMOTION"
    if not ctx.preview:
        limit, recent = ctx.audit.actions.usage(ctx, "gif_reply")
        if limit:
            return None, limit
    for item in sorted(catalog, key=lambda x: x.id):
        if not (
            item.enabled
            and item.reviewed
            and item.media_id
            and item.emotion_id
            and scene in item.scenes
            and ctx.relation in item.relation_tiers
        ):
            continue
        if ctx.relation == "internal_general" and item.intensity > 1:
            continue
        if not ctx.preview and ctx.audit.hash(item.usage_key) in recent:
            reason = "DEDUP"
            continue
        eligible.append(item)
    if not eligible:
        return None, reason
    threshold = sample(ctx.batch_id, "choice") * sum(item.weight for item in eligible)
    for item in eligible:
        threshold -= item.weight
        if threshold < 0:
            return item, "SELECTED"
    return eligible[-1], "SELECTED"


def gif_only(ctx):
    return bool(
        ctx.ws.reply_plugins.gif_reply.options.allow_gif_only
        and not getattr(ctx.ws, ctx.event.connector_id).reply_policy.reply_badge_enabled
        and len(ctx.draft) <= 12
        and _SHORT.fullmatch(ctx.draft)
    )
