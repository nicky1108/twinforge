"""One engine generation per workspace configuration, owned by the scheduler loop."""

import asyncio
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from uuid import uuid4

from twinforge.privacy import redact
from twinforge.storage import now_ms

from .base import PluginAuditRecord, ReplyContext, ReplyPlan
from .material_forward.choice_session import ChoiceSessions, MaterialChoice
from .policy import Mode, account_scope, effective_scope, verified_zone, verify_recipient
from .registry import BUILTINS, load


@dataclass
class Turn:
    ctx: ReplyContext
    evidence: dict
    spaces: list
    policy: object
    message_ids: frozenset[str]
    plan: ReplyPlan | None = None
    cancelled: bool = False
    expires_at_ms: int = 0

    @property
    def key(self):
        return self.ctx.event.connector_id, self.ctx.event.conversation_id

    @property
    def is_selection(self):
        return isinstance(self.evidence.get("material_forward"), MaterialChoice)


@dataclass
class Review:
    turn: Turn
    batch: object
    answer: object


class PluginEngine:
    def __init__(self, ws, audit):
        self.ws = ws
        self.audit = audit
        self.config = ws.reply_plugins.model_copy(deep=True)
        self.active = {pid: load(pid) for pid in BUILTINS if getattr(self.config, pid).enabled}
        self.reviews: dict[str, Review] = {}
        self.choices = ChoiceSessions()
        self.inflight: dict[tuple, Turn] = {}
        self.stopped = False
        self.history_generation = 0
        for plugin in self.active.values():
            plugin.start()

    def stop(self):
        self.stopped = True
        for plugin in self.active.values():
            plugin.stop()
        self.reviews.clear()
        self.choices.cancel()

    def invalidate_history(self):
        self.history_generation += 1
        self.choices.cancel(history=True)
        for uid, entry in list(self.reviews.items()):
            if entry.turn.plan.resource.source == "history":
                self.reviews.pop(uid)

    def cancel(self, cid, conversation=None, mid=None, *, keep_choices=False):
        if not keep_choices:
            self.choices.cancel(cid, conversation, mid)

        def matches(turn):
            if turn.key[0] != cid or (conversation and turn.key[1] != conversation):
                return False
            return (
                not mid
                or mid in turn.message_ids
                or any(
                    c.item.kind == "forward_message" and c.item.target_id == mid
                    for c in turn.plan.choices
                )
                or (
                    turn.plan.audit.delivery_kind == "forward_message"
                    and turn.plan.resource.target_id == mid
                )
            )

        for uid, review in list(self.reviews.items()):
            if matches(review.turn):
                self.reviews.pop(uid)
        for turn in self.inflight.values():
            if matches(turn):
                turn.cancelled = True

    def enabled_for(self, cid):
        for pid in self.active:
            config = getattr(self.config, pid)
            scope = config.scopes.get(cid)
            if not scope or not scope.enabled:
                continue
            if cid == "simulator" or (
                cid == "dingtalk"
                and config.mode != Mode.DRY_RUN
                and self.ws.dingtalk.enabled
                and self.ws.dingtalk.mode == "dws"
            ):
                yield pid

    def _context(
        self,
        conn,
        events,
        batch_id,
        *,
        relation="",
        history="",
        knowledge=None,
        live_items=(),
        ec_text="",
        preview=False,
    ):
        event = events[-1]
        cid = event.connector_id
        account = account_scope(self.ws, self.audit, cid)
        grant = verify_recipient(self.ws, self.audit, conn, event, account)
        if grant and any(
            e.connector_id != cid
            or e.conversation_id != event.conversation_id
            or e.sender_id != event.sender_id
            or verified_zone(e) != grant.zone
            for e in events[:-1]
        ):
            grant = None
        if cid == "simulator":
            relation = getattr(event, "relation_tier", None) or conn.relation_tier
        return ReplyContext(
            self.ws,
            self.audit,
            conn,
            event,
            batch_id,
            "\n".join(e.primary_text for e in events),
            account,
            grant,
            relation,
            knowledge,
            tuple(live_items),
            history,
            ec_text,
            preview,
        )

    def prepare(self, conn, events, batch_id, **kwargs):
        ctx = self._context(conn, events, batch_id, **kwargs)
        return self._selection(ctx, events) or self._prepare(ctx, events)

    async def prepare_async(self, conn, events, batch_id, *, live_kb=None, **kwargs):
        ctx = await asyncio.to_thread(self._context, conn, events, batch_id, **kwargs)
        if turn := self._selection(ctx, events):
            return turn
        for pid in self.enabled_for(ctx.event.connector_id):
            await self.active[pid].prefetch(ctx, live_kb)
        return await asyncio.wait_for(asyncio.to_thread(self._prepare, ctx, events), 2)

    def _selection(self, ctx, events):
        if ctx.preview or len(events) != 1 or not (selected := self.choices.take(ctx)):
            return None
        choice, session = selected
        ctx.material_request = True
        turn = self._turn(ctx, events, {"material_forward": choice})
        turn.expires_at_ms = session.expires_at_ms
        turn.message_ids |= session.message_ids
        return turn

    def _prepare(self, ctx, events):
        cid = ctx.event.connector_id
        evidence = {pid: self.active[pid].prepare(ctx) for pid in self.enabled_for(cid)}
        return self._turn(ctx, events, evidence)

    def _turn(self, ctx, events, evidence):
        cid = ctx.event.connector_id
        # Review entries need the checked metadata only, never source excerpts.
        ctx.ec_text = ctx.history = ""
        ctx.live_items = tuple(
            {
                k: v
                for k, v in item.items()
                if k in ("title", "space_id", "version", "extension", "node_id")
            }
            for item in ctx.live_items
        )
        return Turn(
            ctx,
            evidence,
            deepcopy(self.ws.live_knowledge_spaces),
            getattr(self.ws, cid).reply_policy.model_copy(deep=True),
            frozenset(e.message_id for e in events),
        )

    def plan(self, turn, draft, *, blocked="", signals=(), context_state="unknown"):
        ctx = turn.ctx
        ctx.draft = draft
        ctx.must_reply = tuple(signals)
        ctx.context_state = context_state
        records = []
        for pid, evidence in turn.evidence.items():
            mode = getattr(self.config, pid).mode
            if blocked:
                plan = ReplyPlan(PluginAuditRecord(pid, "skip", blocked))
            else:
                plan = self.active[pid].plan(ctx, evidence)
            records.append({**asdict(plan.audit), "mode": mode})
            if ctx.preview:
                continue
            self.audit.actions.log(ctx, plan.audit)
            if (mode == Mode.LIVE or (mode == Mode.DRY_RUN and turn.key[0] == "simulator")) and (
                plan.audit.decision != "skip" and turn.plan is None
            ):
                turn.plan = plan
                if pid == "material_forward":
                    self.choices.discard(ctx.event)
        if not ctx.preview and turn.key[0] == "simulator":
            ctx.conn.record_plugins(ctx.event.trace_id, records)
        return records

    def valid(self, turn):
        ctx, plan = turn.ctx, turn.plan
        cid, _ = turn.key
        pid = plan.audit.plugin_id
        if (
            self.stopped
            or turn.cancelled
            or self.ws.reply_plugins != self.config
            or (turn.expires_at_ms and now_ms() >= turn.expires_at_ms)
            or getattr(self.ws, cid).reply_policy != turn.policy
            or account_scope(self.ws, self.audit, cid) != ctx.account
            or verify_recipient(self.ws, self.audit, ctx.conn, ctx.event, ctx.account) != ctx.grant
            or turn.spaces != self.ws.live_knowledge_spaces
        ):
            return False
        limited = (plan.resource or plan.choices) and self.audit.actions.limited(
            ctx, pid, plan.resource.usage_key if plan.resource else "", exclude_batch=ctx.batch_id
        )
        scope = effective_scope(ctx, pid, safe=redact(plan.text) == plan.text, within_limit=not limited)
        return scope != "deny" and self.active[pid].valid(ctx, plan)

    def _expire(self):
        for uid, entry in list(self.reviews.items()):
            if entry.turn.expires_at_ms <= now_ms():
                self.reviews.pop(uid)

    def enqueue(self, turn, batch, answer):
        self._expire()
        if len(self.reviews) >= 100:
            self.reviews.pop(next(iter(self.reviews)))
        turn.expires_at_ms = now_ms() + self.config.material_forward.options.confirmation_ttl_sec * 1000
        self.reviews[uuid4().hex] = Review(turn, batch, answer)

    def list_reviews(self):
        self._expire()
        return [
            {
                "id": uid,
                "connector_id": r.turn.key[0],
                "conversation": self.audit.hash(r.turn.key[1])[:10],
                "title": r.turn.plan.resource.title,
                "version": r.turn.plan.resource.version,
                "source": r.turn.plan.resource.source,
                "expires_at_ms": r.turn.expires_at_ms,
                **asdict(r.turn.plan.audit),
            }
            for uid, r in self.reviews.items()
        ]

    def take_review(self, uid, approve):
        self._expire()
        entry = self.reviews.pop(uid, None)
        if not entry:
            raise ValueError("待确认事项不存在或已过期")
        if not approve:
            self.log_result(entry.turn, "REJECTED")
        return entry

    def log_result(self, turn, status):
        pid = turn.plan.audit.plugin_id
        if status == "SENT" and turn.plan.choices and not self.stopped and not turn.cancelled:
            self.choices.remember(turn)
        self.audit.actions.log(
            turn.ctx,
            replace(turn.plan.audit, decision="delivery", reason=status),
            mode=getattr(self.config, pid).mode,
        )
        if turn.key[0] == "simulator":
            turn.ctx.conn.record_delivery(turn.ctx.event.trace_id, status)
        self.audit.publish({"type": "reply_plugin_delivery", "status": status})
