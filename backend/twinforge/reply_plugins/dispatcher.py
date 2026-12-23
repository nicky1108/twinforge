"""Dispatch one already-reserved logical reply. Never retry an uncertain step."""

import asyncio

from twinforge.connectors.base import DeliveryReceipt, OutboundMessage, format_reply_text
from twinforge.storage import now_ms

from .base import _mint_action


async def dispatch(turn, *, answer, route, guard, record_text):
    ctx, plan, policy = turn.ctx, turn.plan, turn.policy
    event, audit = ctx.event, ctx.audit
    kind = plan.audit.delivery_kind
    only = (
        kind == "emotion"
        and plan.gif_only
        and not policy.reply_badge_enabled
        and not getattr(ctx.ws, event.connector_id).reply_policy.reply_badge_enabled
    )
    if only:
        kinds = ["emotion", "text"]  # reserve a fallback for definite failure only
    elif kind in ("emotion", "forward_message"):
        kinds = ["text", kind]
    else:
        kinds = ["doc_link" if kind == "doc_link" else "text"]
    text = format_reply_text(
        plan.text, enabled=policy.reply_badge_enabled, badge_text=policy.reply_badge_text
    )
    keys = audit.actions.reserve(
        ctx, plan.audit.plugin_id, kinds, plan.resource.usage_key if plan.resource else ""
    )
    sent = False
    try:
        for pos, (key, step) in enumerate(zip(keys, kinds)):
            if pos and not await guard():
                return "PARTIAL" if sent else "CANCELLED"
            if not audit.actions.begin(key):
                return "DELIVERY_UNKNOWN"
            is_text = step in ("text", "doc_link")
            audit.register_outbound_fingerprint(key, *turn.key, text if is_text else key, now_ms())
            receipt = DeliveryReceipt(status="DELIVERY_UNKNOWN")
            try:
                async with asyncio.timeout(15):
                    if is_text:
                        msg = OutboundMessage(
                            event=event,
                            text=text,
                            idempotency_key=key,
                            agent_id=route["agent_id"],
                            agent_name=route["agent_name"],
                            model_used=answer.model_used,
                            reply_badge_enabled=policy.reply_badge_enabled,
                            choices=tuple(c.option for c in plan.choices)
                            if plan.choices and ctx.conn.capabilities().supports_interactive_card
                            else (),
                        )
                        receipt = await ctx.conn.send_reply(msg)
                    else:
                        item = plan.resource
                        refs = (
                            (item.media_id, item.emotion_id) if step == "emotion" else (item.target_id,)
                        )
                        receipt = await ctx.conn.send_action(_mint_action(event, step, key, *refs))
            except Exception:  # noqa: BLE001 - transport errors cannot prove non-delivery
                return "DELIVERY_UNKNOWN"
            finally:
                audit.actions.finish(key, receipt.status, receipt.remote_message_id)
            if receipt.status == "FAILED":
                audit.delete_outbound_fingerprint(key)
                if only and pos == 0:
                    continue
                return "PARTIAL" if sent else "FAILED"
            if receipt.remote_message_id:
                audit.bind_outbound_remote_id(key, receipt.remote_message_id)
            if receipt.status != "SENT":
                return "DELIVERY_UNKNOWN"
            sent = True
            if is_text:
                record_text(receipt.remote_message_id or key)
            if only:
                break
        return "SENT"
    finally:
        audit.actions.cancel_pending(ctx.batch_id)
