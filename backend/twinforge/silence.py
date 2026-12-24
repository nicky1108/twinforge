"""A single event loop owns the batch map. No await between the last guard and dispatch."""

import asyncio
import re
import sqlite3
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from uuid import uuid4

from twinforge.agents import AgentRequest, AgentResponse
from twinforge.agents.base import IMAGE_PARTIAL, IMAGE_UNAVAILABLE
from twinforge.config import digest
from twinforge.connectors.base import (
    IMConnector,
    OutboundMessage,
    TrustZone,
    filter_decision,
    format_reply_text,
    matches_known_badge,
    strip_reply_badge,
)
from twinforge.connectors.media import prepare_images, prepare_voice
from twinforge.context.conversation import (
    OMITTED,
    ConversationBuffer,
    ConversationContext,
    build_conversation_context,
)
from twinforge.context.decision import detect_must_reply_signals, evaluate_reply_decision
from twinforge.context.ledger_extractor import extract_message_signal
from twinforge.context.location_calendar import location_calendar_context
from twinforge.knowledge import is_sensitive_hr_topic
from twinforge.knowledge.ec_client import ec_query
from twinforge.knowledge.guard import SENSITIVE_HR_REPLY
from twinforge.privacy import redact
from twinforge.storage import HostingError, now_ms

# Cover the 24-hour platform history window without retaining message bodies.
_HISTORY_EXCLUSION_TTL = 86_400
_MAX_HISTORY_EXCLUSIONS = 16_384

# Match the image signatures used on the wire (PNG, JPEG, GIF87a/89a and RIFF/WebP).
# Long document URLs and filesystem paths alone are not evidence of a payload echo.
_IMAGE_ECHO = re.compile(
    r"\.media-scratch|(?<![A-Za-z0-9/_-])[0-9a-f]{16}\.(?:jpg|png|gif|webp)\b|(?i:data:image/)"
    r"|(?:iVBORw0KGgo|(?<![A-Za-z0-9._/-])/9j/|R0lGOD[dl]h|UklGR[A-Za-z0-9+/]{6}XRUJQ)[A-Za-z0-9+/]{16}"
)


@dataclass
class Batch:
    id: str = field(default_factory=lambda: uuid4().hex)
    started: float = field(default_factory=time.monotonic)
    events: list = field(default_factory=list)
    deadline: float = 0
    task: asyncio.Task | None = None
    stage: str = "inbound"
    silence_seconds: float = 0
    agent_id: str = ""
    selecting: bool = False
    remote_history: list = field(default_factory=list)
    remote_history_loaded: bool = False
    remote_degraded: bool = False
    remote_degrade_reason: str = ""
    quality: dict = field(default_factory=dict)


class SilenceScheduler:
    def __init__(
        self, ws, audit, connectors, router, graph, knowledge, hosting, live_kb=None, ec_service=None
    ):
        self.hosting = hosting
        self.ws = ws
        self.audit = audit
        self.connectors = connectors
        self.router = router
        self.graph = graph
        self.knowledge = knowledge
        self.live_kb = live_kb
        self.ec_service = ec_service
        self.pending = {}
        self.tasks = set()
        self.cooldowns = {}
        self.conv_buffer = ConversationBuffer()
        self._history_exclusions: OrderedDict[tuple[str, str, str, str], float] = OrderedDict()
        self._pause_timers: dict[str, asyncio.TimerHandle] = {}
        self.sending = set()
        self.policy = ws.orchestration
        self.plugins = None
        self.reload_plugins()

    def reload_plugins(self):
        if self.plugins:
            self.plugins.stop()
            self.plugins = None
        cfg = self.ws.reply_plugins
        if cfg.material_forward.enabled or cfg.gif_reply.enabled:
            from twinforge.reply_plugins.engine import PluginEngine

            self.plugins = PluginEngine(self.ws, self.audit)

    def _schedule(self, key, batch):
        if batch.task:
            batch.task.cancel()
        batch.task = asyncio.create_task(self._run(key, batch))
        self.tasks.add(batch.task)
        batch.task.add_done_callback(self.tasks.discard)

    def connector_policy(self, cid):
        if cid not in self.connectors.items:
            raise HostingError(404, "UNKNOWN_CONNECTOR", "未知连接器", resource_id=cid)
        return getattr(self.ws, cid).reply_policy

    def pause_for(self, key):
        cid, conversation = key
        if self.connector_policy(cid).pause_on_owner_takeover:
            return self.hosting.store.get_takeover_pause(cid, self.audit.hash(conversation))

    def restore_pauses(self):
        for cid in self.connectors.items:
            policy = self.connector_policy(cid)
            if not policy.pause_on_owner_takeover:
                self.hosting.store.clear_takeover_pauses(cid)
            else:
                self.hosting.store.clamp_takeover_pauses(cid, policy.takeover_pause_seconds)
            self._schedule_expiry(cid)

    def _schedule_expiry(self, cid):
        # One wakeup per connector, even with many paused conversations.
        if previous := self._pause_timers.pop(cid, None):
            previous.cancel()
        count, end = self.hosting.store.pause_summary(cid)
        if end:
            self._pause_timers[cid] = asyncio.get_running_loop().call_later(
                max(0.001, (end - now_ms()) / 1000), self.publish_pause, cid
            )
        return count

    def publish_pause(self, cid, pause=None):
        self.audit.publish(
            {
                "type": "takeover_pause_updated",
                "connector_id": cid,
                "twin_id": self.ws.workspace_id,
                "pause": pause,
                "active_pauses_count": self._schedule_expiry(cid),
            }
        )

    def _takeover(self, key, reason):
        policy = self.connector_policy(key[0])
        pause = None
        if policy.pause_on_owner_takeover and reason in ("OWNER_REPLIED", "READ_STATUS_TRUE"):
            pause = self.hosting.store.set_takeover_pause(
                key[0],
                self.audit.hash(key[1]),
                "owner_reply" if reason == "OWNER_REPLIED" else "owner_read",
                policy.takeover_pause_seconds,
            )
            self.publish_pause(key[0], pause)
        self.cancel_conversation(key, reason, pause=pause)
        return pause

    def _meta(self, event, *, batch=None, route=None, pause=None):
        cid = event.connector_id
        policy = self.connector_policy(cid)
        runtime = (
            self.connectors.get(cid).capabilities().takeover_runtime(policy.takeover_detection_mode)
        )
        # Audit the binding without routing an event that might be filtered.
        route = route or self.hosting.store.bindings().get(cid, {})
        return {
            "pause_on_owner_takeover": policy.pause_on_owner_takeover,
            "takeover_pause_seconds": policy.takeover_pause_seconds,
            "takeover_detection_mode": policy.takeover_detection_mode,
            "reply_badge_enabled": policy.reply_badge_enabled,
            "reply_badge_text": policy.reply_badge_text,
            "agent_id": batch.agent_id if batch else route.get("agent_id"),
            "silence_seconds": batch.silence_seconds if batch else policy.silence_seconds,
            "connector_id": cid,
            "bound_agent_id": route.get("agent_id"),
            "bound_agent_status": route.get("agent_status"),
            "running_agent_ids": self.hosting.running_agent_ids(),
            "effective_takeover_mode": runtime["effective_mode"],
            "degraded": runtime["degraded"],
            "pause_until_ms": (pause or {}).get("pause_until_ms"),
            "trigger_mode": (pause or {}).get("trigger_mode"),
            **(batch.quality if batch else {}),
        }

    def _decision(self, batch, outcome, reason, *, pause=None, meta=None):
        event = batch.events[-1]
        self.audit.decision(
            event,
            batch.stage,
            outcome,
            reason,
            batch.id,
            meta=meta or self._meta(event, batch=batch, pause=pause),
        )

    def cancel_conversation(self, key, reason, *, pause=None):
        if self.plugins:
            self.plugins.cancel(*key)
        if batch := self.pending.pop(key, None):
            self.connectors.get(key[0]).release_media(batch.events)
            if batch.task and batch.task is not asyncio.current_task():
                batch.task.cancel()
            self._decision(
                batch,
                "ABORTED_BEFORE_SEND"
                if batch.stage in ("generate", "pre_send")
                else "ABORTED_HUMAN_TAKEOVER",
                reason,
                pause=pause,
            )
        self.cooldowns.pop(key, None)

    def cancel_connector(self, connector_id):
        """A pending batch belongs to the transport identity that received it."""
        if self.plugins:
            self.plugins.cancel(connector_id)
        self.conv_buffer.clear_connector(connector_id)
        for key in list(self.pending):
            if key[0] == connector_id:
                self.cancel_conversation(key, "CONNECTOR_DISCONNECTED")

    def drop_message(self, key, mid):
        if self.plugins:
            self.plugins.cancel(*key, mid=mid)
        if not (b := self.pending.get(key)):
            return
        for event in list(b.events):
            if event.message_id != mid:
                continue
            self.audit.decision(
                event, b.stage, "ABORTED_RECALLED", "RECALLED", b.id, meta=self._meta(event, batch=b)
            )
            self.connectors.get(key[0]).release_media([event])
            b.events.remove(event)
            b.task.cancel()
            if not b.events:
                self.pending.pop(key, None)
            else:
                self._schedule(key, b)

    def _route(self, event, batch=None):
        route = self.hosting.resolve_route(event.connector_id)
        reason = route["route_block_reason"]
        if not reason:
            return route
        self.audit.decision(
            event,
            "route",
            "SKIPPED",
            reason,
            batch.id if batch else None,
            meta=self._meta(event, route=route, batch=batch),
        )
        message = (
            "连接器尚未绑定 Agent，请先分配归属"
            if reason == "UNBOUND_CONNECTOR"
            else f"归属 Agent（{route['agent_name']}）未启动，消息已暂停代回"
        )
        return {
            **route,
            "status": "skipped",
            "reason": reason,
            "code": reason,
            "message": message,
            "trace_id": event.trace_id,
        }

    def is_self_reply(self, e):
        if (
            self.plugins
            and e.outbound_uuid
            and (e.is_from_owner or e.is_bot)
            and self.audit.match_action_uuid(e)
        ):
            return True
        return self.audit.match_outbound_fingerprint(
            e.connector_id,
            e.conversation_id,
            e.message_id,
            e.primary_text,
            e.occurred_at_ms,
            allow_text_claim=e.event_kind == "message_received" and (e.is_from_owner or e.is_bot),
        ) or matches_known_badge(e, self.connector_policy(e.connector_id), self.policy)

    def _history_key(self, event):
        return (
            event.workspace_id,
            event.connector_id,
            self.audit.hash(event.conversation_id),
            self.audit.hash(event.message_id),
        )

    def _exclude_from_history(self, event):
        excluded = self._history_exclusions
        now = time.monotonic()
        key = self._history_key(event)
        excluded[key] = now + _HISTORY_EXCLUSION_TTL
        excluded.move_to_end(key)
        while excluded and (
            len(excluded) > _MAX_HISTORY_EXCLUSIONS or next(iter(excluded.values())) <= now
        ):
            excluded.popitem(last=False)

    def _history_allowed(self, event):
        if event.event_kind != "message_received":
            return True
        # History can omit the original sender, name or role. Check the inbound
        # decision before any owner/bot exception, then filter unseen rows too.
        if self._history_exclusions.get(self._history_key(event), 0) > time.monotonic():
            return False
        if event.is_from_owner:
            return True
        if event.is_bot and (event.platform == "simulator" or self.is_self_reply(event)):
            return True
        decision = filter_decision(
            event,
            self.policy,
            self.audit.hash,
            connector_policy=self.connector_policy(event.connector_id),
        )
        return not decision.excludes_context

    def seed_simulator(self, body, messages, *, ref_ms=None):
        simulator = self.connectors.get("simulator")
        rows = simulator.seed_history(
            body.conversation_id,
            messages,
            conversation_type=body.conversation_type,
            trust_zone=body.trust_zone,
            sender_display_name=body.sender_display_name,
            ref_ms=ref_ms,
        )
        for row in rows:
            event = simulator.history_event(row)
            if not self._history_allowed(event):
                continue
            self.conv_buffer.record_event(
                event,
                is_ai_reply=row["role"] == "assistant",
                source="simulator",
            )
        return len(rows)

    async def inbound(self, e, window=None, *, context_messages=()):
        if e.workspace_id != self.ws.workspace_id or e.platform != e.connector_id:
            raise ValueError("事件不属于当前工作区或连接器")
        conn = self.connectors.get(e.connector_id)
        key = (e.connector_id, e.conversation_id)
        meta = self._meta(e)
        if window:
            meta["silence_seconds"] = window
        if not self.audit.inbound(e, meta=meta):
            return {"status": "duplicate", "trace_id": e.trace_id}

        e, choice = self.plugins.choices.inbound(e) if self.plugins else (e, None)
        policy = self.connector_policy(e.connector_id)
        if e.trust_zone == TrustZone.OWNER_SELF and e.event_kind == "message_received":
            e.is_from_owner = True
        decision = filter_decision(
            e,
            self.policy,
            self.audit.hash,
            connector_policy=policy,
            # A bound click can carry the message ID of our own card.
            is_self_reply=None if e.action_context else self.is_self_reply,
        )
        if decision.excludes_context:
            self._exclude_from_history(e)
        filtered = decision.reason
        match = {}
        if decision.matched_rule:
            match = {"matched_rule": decision.matched_rule, "matched_value": decision.matched_value}
            meta.update(**match, message_filter_match=decision.audit_match(e))

        def done(status, reason, pause=None):
            if pause:
                meta.update(pause_until_ms=pause["pause_until_ms"], trigger_mode=pause["trigger_mode"])
            self.audit.decision(e, "inbound", status, reason, meta=meta)
            result = {
                "status": status.lower(),
                "reason": reason,
                "trace_id": e.trace_id,
                "connector_id": e.connector_id,
                "agent_id": meta["bound_agent_id"],
                **match,
            }
            if pause:
                result.update(
                    pause_until_ms=pause["pause_until_ms"], trigger_mode=pause["trigger_mode"]
                )
            if (
                e.platform == "simulator"
                and conn.history
                and conn.history[-1]["trace_id"] == e.trace_id
            ):
                conn.history[-1]["takeover_result"] = result
            return result

        if filtered == "SELF_LOOP":
            return done("SKIPPED", filtered)
        for block in e.blocks:
            block.text = redact(block.text)
        if decision.excludes_context and e.is_read and policy.takeover_detection_mode == "owner_read":
            # Keep the read signal without putting the excluded payload in simulator history.
            conn.observe(e.model_copy(update={"event_kind": "read_receipt", "blocks": []}))
        else:
            if not decision.excludes_context and context_messages and e.platform == "simulator":
                self.seed_simulator(e, context_messages, ref_ms=e.occurred_at_ms)
            conn.observe(e)
        if e.event_kind == "message_recalled":
            self.conv_buffer.remove_message(*key, e.message_id)
            self.drop_message(key, e.message_id)
            return done("SIGNAL", "RECALLED")
        if not decision.excludes_context:
            self._record_context(e, filtered)
        if e.is_from_owner and e.event_kind == "message_received":
            return done("SIGNAL", "OWNER_REPLIED", self._takeover(key, "OWNER_REPLIED"))
        if e.event_kind == "read_receipt" or e.is_read:
            if policy.takeover_detection_mode == "owner_read":
                batch = self.pending.get(key)
                pause = None
                if not batch or e.is_read or any(ev.message_id == e.message_id for ev in batch.events):
                    pause = self._takeover(key, "READ_STATUS_TRUE")
                return done("SKIPPED" if e.is_read else "SIGNAL", "READ_STATUS_TRUE", pause)
            if e.event_kind == "read_receipt":
                return done("SIGNAL", "READ_IGNORED_BY_POLICY")
        if filtered:
            return done("SKIPPED", filtered)
        route = self._route(e)
        if not route["routable"]:
            return route
        if pause := self.pause_for(key):
            return done("SKIPPED", "OWNER_TAKEOVER_PAUSED", pause)
        if key in self.sending or (choice and key in self.pending and self.pending[key].selecting):
            return done("SKIPPED", "IN_FLIGHT")
        if self.plugins:
            self.plugins.cancel(*key, keep_choices=True)
        until, count = self.cooldowns.get(key, (0, 0))
        if time.monotonic() < until and not choice:
            return done("SKIPPED", "COOLDOWN")
        if count >= self.policy.max_consecutive_auto_replies:
            return done("SKIPPED", "LOOP_BREAKER")
        b = self.pending.setdefault(key, Batch())
        if b.events and b.agent_id != route["agent_id"]:
            self.cancel_conversation(key, "ROUTE_CHANGED")
            b = self.pending.setdefault(key, Batch())
        if b.events and b.events[-1].trust_zone != e.trust_zone:
            self.cancel_conversation(key, "TRUST_ZONE_CHANGED")
            b = self.pending.setdefault(key, Batch())
        if b.events:
            self._decision(b, "MERGED", "FOLLOW_UP")
        b.selecting = bool(choice and not b.events)
        b.events.append(e)
        b.stage = "inbound"
        b.agent_id = route["agent_id"]
        b.silence_seconds = window or policy.silence_seconds
        max_wait = max(self.policy.max_batch_wait_sec, b.silence_seconds)
        b.deadline = min(b.started + max_wait, time.monotonic() + b.silence_seconds)
        self._schedule(key, b)
        # Inbound history queries must not block webhook acknowledgement or incoming owner signals.
        return {"status": "pending", "trace_id": e.trace_id, **self._state(b)}

    def _record_context(self, e, filtered):
        self.conv_buffer.record_event(e)
        if (
            self.ws.graph_context.extract_ledger_from_messages
            and filtered in (None, "WORK_HOURS_OFF", "NOT_DIRECTED")
            and e.primary_text
            and not is_sensitive_hr_topic(e.text)
        ):
            signal = extract_message_signal(e, e.primary_text, self.audit.hash)
            if signal:
                try:
                    self.graph.record_ledger_signal(signal)
                except sqlite3.Error:
                    # Optional projection failure must never prevent a takeover or a reply.
                    self.audit.publish({"type": "ledger_signal_failed"})

    def _state(self, b):
        return {
            "batch_id": b.id,
            "connector_id": b.events[-1].connector_id,
            "agent_id": b.agent_id,
            "silence_seconds": b.silence_seconds,
            "stage": b.stage,
            "count": len(b.events),
            "deadline_ms": now_ms() + max(0, round((b.deadline - time.monotonic()) * 1000)),
        }

    def state(self, conversation_id):
        b = self.pending.get(("simulator", conversation_id))
        return self._state(b) if b else None

    def _conversation(self, b, events, conn):
        last = events[-1]
        key = last.connector_id, last.conversation_id
        ref = max(e.occurred_at_ms for e in events)
        recalled = {
            mid for chat, mid, _, reason in conn.signals if chat == key[1] and reason == "RECALLED"
        }
        for item in b.remote_history:
            if item.event_kind == "message_recalled" and item.conversation_id == key[1]:
                self.conv_buffer.remove_message(*key, item.message_id)
        return build_conversation_context(
            events,
            remote_history=[
                e for e in b.remote_history if e.message_id not in recalled and self._history_allowed(e)
            ],
            cached_turns=self.conv_buffer.recent(*key, now_at_ms=ref),
            is_self_reply=conn.is_self_reply,
            badge_stripper=lambda text: strip_reply_badge(
                text, self.connector_policy(key[0]), self.policy
            ),
            remote_degraded=b.remote_degraded,
            degrade_reason=b.remote_degrade_reason,
        )

    def _prefetch(self, events, conv_ctx=None):
        last = events[-1]
        text = "\n".join(e.text for e in events)
        chunks = self.knowledge.search(text, last.trust_zone, 5)
        return self.graph.retrieve_reply_context(
            text,
            last.sender_display_name,
            sender_id=last.sender_id,
            zone=last.trust_zone,
            knowledge=chunks,
            conversation_type=last.conversation_type,
            history_text=conv_ctx.history_search_text() if conv_ctx else "",
        )

    def _update_media(self, conn, events):
        for event in events:
            if event.has_images:
                self.audit.update_event_media(event)
                if event.platform == "simulator":
                    conn.update_media(event)

    def _image_reply(self, b, conn, batch, answer, text):
        images = batch.context
        degraded = not images.ready_count
        partial = bool(images.failed_count or images.truncated_count)
        if len(batch.summaries) < images.ready_count and answer.diagnostics.get("image_delivery") in (
            "degraded",
            "degraded_unsupported",
            "text_summary",
        ):
            # Duplicate attachments share an index and the same validated summary.
            degraded = not batch.summaries
            for _, block in batch.entries:
                meta = block.attachment
                if (
                    meta.status in ("ready", "converted")
                    and batch.indices.get(meta.attachment_id) not in batch.summaries
                ):
                    meta.status = "unsupported"
                    meta.error_code = "BACKEND_NO_IMAGE_SUPPORT"
            self._update_media(conn, b.events)
            if degraded or not partial:
                reason = "MEDIA_DEGRADED" if degraded else "MEDIA_PARTIAL"
                self.audit.decision(
                    b.events[-1],
                    "media",
                    "PROCEED",
                    reason,
                    b.id,
                    meta=self._meta(b.events[-1], batch=b),
                )
            partial = not degraded
        # Never relay an echoed transport payload or a scratch filename, even from a model.
        reply = answer.reply_text
        if _IMAGE_ECHO.search(reply):
            return IMAGE_UNAVAILABLE
        # A provider can overlook the instruction to mention unreadable pictures.
        if not (degraded or partial):
            return reply
        if degraded and not text.strip():
            return IMAGE_UNAVAILABLE
        if re.search(r"重发|重新发|文字|描述|补一句|补充", reply) and re.search(
            r"没能|未能|无法|没看|未读|看不|未看|没打开|打不开|没加载", reply
        ):
            return reply
        hint = IMAGE_UNAVAILABLE if degraded else IMAGE_PARTIAL
        return reply[: 7999 - len(hint)] + " " + hint

    async def approve_plugin(self, uid):
        engine = self.plugins
        if not engine:
            raise ValueError("插件已关闭")
        review = engine.take_review(uid, True)
        turn, batch = review.turn, review.batch
        key = turn.key
        if key in self.pending or key in self.sending:
            engine.log_result(turn, "CANCELLED")
            return "CANCELLED"
        return await self._deliver_plugin(engine, turn, batch, review.answer, approved=True)

    async def _deliver_plugin(self, engine, turn, b, answer, *, approved=False):
        from twinforge.reply_plugins.dispatcher import dispatch

        ctx, plan, key = turn.ctx, turn.plan, turn.key
        event = ctx.event
        idem = digest("out", b.id, "1")
        status = "CANCELLED"
        reserved = False
        self.sending.add(key)
        engine.inflight[key] = turn

        async def guard(recheck=True):
            if self.plugins is not engine or turn.cancelled:
                return False
            if recheck:
                try:
                    async with asyncio.timeout(10):
                        reason = await ctx.conn.takeover(
                            b.events, detection_mode=turn.policy.takeover_detection_mode
                        )
                except (OSError, RuntimeError, ValueError):
                    return False
                if reason:
                    self._takeover(key, reason)
                    return False
            route = self.hosting.resolve_route(key[0])
            return (
                route["routable"]
                and route["agent_id"] == b.agent_id
                and not self.pause_for(key)
                and key not in self.pending
                and not any(
                    filter_decision(
                        e, self.policy, self.audit.hash, connector_policy=self.connector_policy(key[0])
                    ).reason
                    for e in b.events
                )
                and engine.valid(turn)
            )

        def record_text(mid):
            self.conv_buffer.record_outbound(
                *key,
                mid,
                strip_reply_badge(plan.text, turn.policy, self.policy),
                now_ms(),
                trust_zone=event.trust_zone,
            )

        try:
            if approved:
                until, count = self.cooldowns.get(key, (0, 0))
                # As at inbound, the list's own cooldown must not block its selection.
                if (
                    time.monotonic() < until and not turn.is_selection
                ) or count >= self.policy.max_consecutive_auto_replies:
                    return status
            if plan.audit.decision == "deny" or not await guard(approved):
                return status
            if plan.audit.decision == "review" and not approved:
                engine.enqueue(turn, b, answer)
                status = "REVIEW"
                return status
            route = self.hosting.resolve_route(key[0])
            meta = self._meta(event, batch=b, route=route)
            reserved = self.audit.reserve(
                event,
                b.id,
                idem,
                answer.model_copy(update={"reply_text": plan.text, "citations": []}),
                agent_id=b.agent_id,
                meta=meta,
            )
            if not reserved:
                return status
            status = "DELIVERY_UNKNOWN"
            status = await dispatch(
                turn, answer=answer, route=route, guard=guard, record_text=record_text
            )
            return status
        except Exception:  # noqa: BLE001 - Fail closed without exposing provider details or retrying a send.
            return status
        finally:
            self.sending.discard(key)
            engine.inflight.pop(key, None)
            if reserved:
                if not turn.cancelled and (key[0] != "simulator" or status == "DELIVERY_UNKNOWN"):
                    count = self.cooldowns.get(key, (0, 0))[1]
                    self.cooldowns[key] = (
                        time.monotonic() + self.policy.cooldown_after_reply_sec,
                        count + 1,
                    )
                self.audit.finish(idem, status)
            if status != "REVIEW":
                engine.log_result(turn, status)
            self._decision(b, status, "AUTO_REPLY" if status == "SENT" else status)

    async def _run(self, key, b):
        events = b.events.copy()
        event = events[-1]
        conn = self.connectors.get(key[0])
        engine = self.plugins
        plugins = tuple(engine.enabled_for(key[0])) if engine else ()
        turn = None
        prefetch = live_kb_task = ec_task = None
        b.remote_history_loaded = False
        b.quality = {}

        def current():
            return self.pending.get(key) is b and b.task is asyncio.current_task()

        async def guard(stage):
            b.stage = stage
            mode = self.connector_policy(key[0]).takeover_detection_mode
            if "takeover" in vars(conn) or type(conn).takeover is not IMConnector.takeover:
                reason = await conn.takeover(events, detection_mode=mode)
            else:
                reason, history = await conn.inspect_takeover(events, detection_mode=mode)
                if not current():
                    return False
                b.remote_history = history
                b.remote_history_loaded = True
                b.remote_degrade_reason = getattr(history, "reason", "")
                b.remote_degraded = bool(b.remote_degrade_reason)
            if (
                reason == "READ_STATUS_TRUE"
                and self.connector_policy(key[0]).takeover_detection_mode != "owner_read"
            ):
                reason = None
            if not current():
                return False
            if reason:
                self._takeover(key, reason)
                return False
            if pause := self.pause_for(key):
                self._decision(b, "SKIPPED", "OWNER_TAKEOVER_PAUSED", pause=pause)
                return False
            return True

        try:
            if not await guard("inbound"):
                return
            self._decision(b, "QUEUED", "WINDOW_RESET" if len(events) > 1 else "WINDOW_STARTED")
            b.stage = "media"
            try:
                voice_ready = await prepare_voice(events, conn, self.ws.media, self.audit.folder)
            except (OSError, ValueError, RuntimeError):
                voice_ready = False
            if not voice_ready:
                self._decision(b, "SKIPPED", "MEDIA_UNAVAILABLE")
                return
            b.stage = "silence"
            text = redact("\n".join(e.text for e in events))
            sensitive = is_sensitive_hr_topic(text)
            # Simulator plugins fetch material metadata separately. Keep cloud excerpts
            # and EC out of the simulated model prompt.
            simulating_plugins = plugins and event.platform == "simulator"
            policy = self.ws.enterprise_context
            ec_enabled = bool(
                not b.selecting
                and not simulating_plugins
                and self.ec_service
                and policy.enabled
                and policy.server_url
                and ec_query(text)
            )
            generation = self.ec_service.oauth.generation if ec_enabled else None

            def ec_current():
                return (
                    policy == self.ws.enterprise_context
                    and generation == self.ec_service.oauth.generation
                )

            def start_ec():
                return asyncio.create_task(
                    self.ec_service.prefetch(text, policy=policy, zone=event.trust_zone)
                )

            spaces = self.ws.live_knowledge_spaces
            profile = self.ws.dingtalk.cli_profile
            conv_ctx = ConversationContext()
            if not sensitive:
                if not b.remote_history_loaded:
                    (
                        b.remote_history,
                        b.remote_degraded,
                        b.remote_degrade_reason,
                    ) = await conn.fetch_context_history(events)
                    b.remote_history_loaded = True
                conv_ctx = self._conversation(b, events, conn)
                prefetch = asyncio.create_task(asyncio.to_thread(self._prefetch, events, conv_ctx))
                if (
                    not b.selecting
                    and not simulating_plugins
                    and text.strip()
                    and self.live_kb
                    and any(s.enabled for s in spaces)
                ):
                    if "material_forward" in plugins:
                        live_kb_task = asyncio.create_task(
                            self.live_kb.prefetch(text, event.trust_zone, include_items=True)
                        )
                    else:
                        live_kb_task = asyncio.create_task(
                            self.live_kb.prefetch(text, event.trust_zone)
                        )
                elif ec_enabled and not any(e.has_images for e in events):
                    ec_task = start_ec()
            await asyncio.sleep(max(0, b.deadline - time.monotonic()))
            live_deadline = time.monotonic() + 2.0
            context = await asyncio.wait_for(prefetch, 1.5) if prefetch else {"blocks": []}
            live_text = None
            live_items = ()
            if live_kb_task:
                done, _ = await asyncio.wait(
                    [live_kb_task], timeout=max(0, live_deadline - time.monotonic())
                )
                if not done:
                    live_kb_task.cancel()
                elif not live_kb_task.cancelled() and live_kb_task.exception() is None:
                    live_text = live_kb_task.result()
                    if "material_forward" in plugins and isinstance(live_text, tuple):
                        live_text, live_items = live_text
            if not await guard("silence_expire"):
                return
            if not sensitive:
                refreshed = self._conversation(b, events, conn)
                if conv_ctx.history_search_text() != refreshed.history_search_text():
                    context = await asyncio.to_thread(self._prefetch, events, refreshed)
                conv_ctx = refreshed
            self._decision(b, "PROCEED", "NO_TAKEOVER")
            route = self._route(event, b)
            if not route["routable"]:
                return
            if route["agent_id"] != b.agent_id:
                self._decision(b, "SKIPPED", "ROUTE_CHANGED")
                return
            b.stage = "media"
            async with prepare_images(
                [] if sensitive else events, conn, self.ws.media, self.audit.folder
            ) as batch:
                if (
                    batch.images
                    and self.ws.media.image_to_text
                    and not self.hosting.supports_image_prompt(route["agent_id"])
                ):
                    await batch.summarize(self.ws.media)
                if not current():
                    return
                if batch.entries:
                    sensitive = sensitive or any(
                        is_sensitive_hr_topic(t) for t in batch.summaries.values()
                    )
                if sensitive:
                    conv_ctx, context = ConversationContext(), {}
                blocks = [] if sensitive else list(context["blocks"])
                if (
                    sensitive
                    or spaces != self.ws.live_knowledge_spaces
                    or profile != self.ws.dingtalk.cli_profile
                ):
                    live_text = None
                    live_items = ()
                if live_text:
                    blocks.append({"id": "live_kb", "layer": "live_kb", "text": live_text[:4500]})
                ec_text = ""
                if ec_enabled and not live_text and not sensitive and ec_current():
                    if not ec_task:
                        ec_task = start_ec()
                    done, _ = await asyncio.wait([ec_task], timeout=4.0)
                    if not done:
                        ec_task.cancel()
                    elif not ec_task.cancelled() and ec_task.exception() is None and ec_current():
                        ec_text = ec_task.result().block
                    if ec_text:
                        blocks.append(
                            {
                                "id": "enterprise_context",
                                "layer": "enterprise_context",
                                "text": ec_text[:4500],
                            }
                        )
                calendar = None
                config = getattr(self.ws, key[0])
                if not sensitive and getattr(config, "location_calendar_lookup", False):
                    calendar = await location_calendar_context(
                        events, conn, self.policy.work_hours.timezone
                    )
                    if not current():
                        return
                    if calendar:
                        blocks.append(calendar.block())
                images = batch.context
                if images:
                    self._update_media(conn, events)
                    if not images.ready_count:
                        self._decision(b, "PROCEED", "MEDIA_DEGRADED")
                    elif images.failed_count or images.truncated_count:
                        self._decision(b, "PROCEED", "MEDIA_PARTIAL")
                # Media and knowledge retrieval may have yielded to a rebind or stop.
                active = self._route(event, b)
                if not active["routable"]:
                    return
                if active["agent_id"] != b.agent_id:
                    self._decision(b, "SKIPPED", "ROUTE_CHANGED")
                    return
                b.stage = "generate"
                graph_summary = context.get("graph_summary", {})
                signals = detect_must_reply_signals(events, conv_ctx, sensitive=sensitive)
                b.quality = {
                    "conversation_context": conv_ctx.audit_summary(),
                    "graph_retrieval": graph_summary,
                }
                if calendar:
                    b.quality["location_calendar"] = calendar.quality
                if plugins and not sensitive:
                    turn = await engine.prepare_async(
                        conn,
                        events,
                        b.id,
                        knowledge=self.knowledge,
                        live_kb=self.live_kb,
                        live_items=live_items,
                        ec_text=ec_text,
                        history=conv_ctx.history_search_text(),
                        relation=graph_summary.get("style_signals", {}).get("relation_tier", ""),
                    )
                    if not current():
                        return
                    if turn.is_selection:
                        # A valid selection already identifies the exact reply. No model draft is needed.
                        b.quality["reply_plugins"] = engine.plan(turn, "")
                        if not await guard("pre_send"):
                            return
                        self.pending.pop(key)
                        conn.release_media(events)
                        await self._deliver_plugin(engine, turn, b, AgentResponse(backend=b.agent_id))
                        return
                if event.action_context:
                    # The list expired or was cancelled while the click was queued.
                    self._decision(b, "SKIPPED", "CHOICE_EXPIRED")
                    return
                request = AgentRequest(
                    trace_id=event.trace_id,
                    model_role="reply",
                    agent_id=route["agent_id"],
                    workspace_id=event.workspace_id,
                    # Keep retrieved calendar data, cloud excerpts and images local to this turn.
                    session=self.audit.hash(
                        event.trace_id
                        if sensitive
                        or calendar
                        or live_text
                        or ec_text
                        or any(e.has_images for e in events)
                        else digest(*key, event.trust_zone, self.conv_buffer.session_anchor(*key))
                    ),
                    context_blocks=blocks,
                    owner_style="" if sensitive else context.get("owner_style", ""),
                    sender_context="" if sensitive else context.get("sender_context", ""),
                    style_guide=context.get("style_guide", ""),
                    conversation_history=conv_ctx.prompt_turns(),
                    conversation_meta={**conv_ctx.audit_summary(), "must_reply_signals": signals},
                    user_payload=OMITTED if sensitive else batch.payload(events) if images else text,
                    force_reply=sensitive
                    or (calendar is not None and event.trust_zone != TrustZone.EXTERNAL),
                    tool_policy="none",
                    mcp_policy=None,
                    images=[] if sensitive else batch.images,
                    image_context=None if sensitive else images,
                    scratch_ttl_sec=self.ws.media.scratch_ttl_sec,
                )
                if calendar:
                    # Only the fixed rule belongs outside the untrusted payload.
                    request.system_instructions += calendar.guidance
                decision = None
                for attempt in range(2):
                    try:
                        answer = await self.router.generate(request)
                    except (RuntimeError, ValueError, OSError):
                        if sensitive:
                            answer = AgentResponse(
                                reply_text=SENSITIVE_HR_REPLY, backend=request.agent_id
                            )
                        elif attempt:
                            answer = AgentResponse(action="skip")
                        else:
                            raise
                    if not current():
                        return
                    if (
                        not sensitive
                        and request.agent_id == "qwenwork-ma"
                        and answer.reason_code
                        in (
                            "MA_ACTION_REQUIRED",
                            "MA_CONTENT_BLOCKED",
                        )
                    ):
                        self._decision(b, "SKIPPED", answer.reason_code)
                        return
                    decision = evaluate_reply_decision(
                        answer,
                        events,
                        conv_ctx,
                        graph_summary.get("style_signals"),
                        sensitive=sensitive,
                        previous=decision,
                    )
                    if not decision.retry:
                        break
                    request = request.model_copy(
                        update={
                            "force_reply": True,
                            "anti_cliche_retry": decision.cliche_guard_triggered,
                        }
                    )
                b.quality["context_decision"] = decision.to_meta()

            def record_simulator_decision():
                if event.platform == "simulator":
                    summary = decision.simulator_summary(conv_ctx, graph_summary)
                    if calendar:
                        summary["location_calendar"] = calendar.quality
                    conn.record_decision(event.trace_id, summary)

            if not current():
                return
            if turn and engine is not self.plugins:
                self._decision(b, "SKIPPED", "PLUGIN_CONFIG_CHANGED")
                return
            if decision.action != "reply":
                if turn:
                    b.quality["reply_plugins"] = engine.plan(turn, "", blocked="NO_REPLY")
                b.stage = "decision"
                self._decision(b, "SKIPPED", decision.reason_code)
                record_simulator_decision()
                return
            if redact(answer.reply_text) != answer.reply_text:
                self._decision(b, "SKIPPED", "SENSITIVE_REPLY")
                return
            if images and not sensitive:
                answer.reply_text = self._image_reply(b, conn, batch, answer, text)
            if turn:
                b.quality["reply_plugins"] = engine.plan(
                    turn,
                    answer.reply_text,
                    signals=decision.must_reply_signals,
                    context_state=decision.context_state,
                )
            if not await guard("pre_send"):
                return
            current_route = self._route(event, b)
            if not current_route["routable"]:
                return
            if current_route["agent_id"] != request.agent_id:
                self._decision(b, "SKIPPED", "ROUTE_CHANGED")
                return
            if (
                live_text
                and (spaces != self.ws.live_knowledge_spaces or profile != self.ws.dingtalk.cli_profile)
            ) or (ec_text and not ec_current()):
                self._decision(b, "SKIPPED", "KNOWLEDGE_CONFIG_CHANGED")
                return
            if not self.policy.work_hours.active():
                self._decision(b, "SKIPPED", "WORK_HOURS_OFF")
                return
            if (
                turn
                and turn.plan
                and turn.plan.audit.plugin_id == "gif_reply"
                and not engine.valid(turn)
            ):
                # A removed favorite or another conversation using the last slot
                # during the final guard must not suppress an otherwise safe reply.
                engine.log_result(turn, "CANCELLED")
                turn.plan = None
            # Dispatch is deliberately outside the cancellable queue. Persist the key first.
            self.pending.pop(key)
            conn.release_media(events)
            if turn and turn.plan:
                record_simulator_decision()
                await self._deliver_plugin(engine, turn, b, answer)
                return
            idem = digest("out", b.id, "1")
            meta = self._meta(event, batch=b, route=current_route)
            if not self.audit.reserve(event, b.id, idem, answer, agent_id=request.agent_id, meta=meta):
                return
            final_text = format_reply_text(
                answer.reply_text,
                enabled=meta["reply_badge_enabled"],
                badge_text=meta["reply_badge_text"],
            )
            self.audit.register_outbound_fingerprint(idem, *key, final_text, sent_at_ms=now_ms())
            self.sending.add(key)
            msg = OutboundMessage(
                event=event,
                text=final_text,
                idempotency_key=idem,
                agent_id=request.agent_id,
                agent_name=current_route["agent_name"],
                model_used=answer.model_used,
                reply_badge_enabled=meta["reply_badge_enabled"],
            )
            status = "DELIVERY_UNKNOWN"
            remote_id = None
            try:
                receipt = await asyncio.wait_for(conn.send_reply(msg), 15)
                status = receipt.status
                remote_id = receipt.remote_message_id
            except Exception:  # noqa: BLE001 - a connector error must never trigger a retry
                status = "DELIVERY_UNKNOWN"
            finally:
                self.sending.discard(key)
                if event.platform != "simulator" or status == "DELIVERY_UNKNOWN":
                    count = self.cooldowns.get(key, (0, 0))[1]
                    self.cooldowns[key] = (
                        time.monotonic() + self.policy.cooldown_after_reply_sec,
                        count + 1,
                    )
                if status == "FAILED":
                    self.audit.delete_outbound_fingerprint(idem)
                elif remote_id:
                    self.audit.bind_outbound_remote_id(idem, remote_id)
                self.audit.finish(idem, status)
                self._decision(b, status, "AUTO_REPLY" if status == "SENT" else status, meta=meta)
                if status == "SENT":
                    self.conv_buffer.record_outbound(
                        *key,
                        remote_id or idem,
                        strip_reply_badge(
                            answer.reply_text, self.connector_policy(key[0]), self.policy
                        ),
                        now_ms(),
                        trust_zone=event.trust_zone,
                    )
                    record_simulator_decision()
        except asyncio.CancelledError:
            if current() and b.stage == "generate":
                self._decision(b, "SKIPPED", "AGENT_CANCELLED")
            raise
        except Exception:  # noqa: BLE001 - fail closed without logging third-party payloads
            if current():
                self._decision(
                    b,
                    "FAILED",
                    {
                        "generate": "AGENT_FAILED",
                        "silence": "PREFETCH_FAILED",
                        "media": "MEDIA_FAILED",
                    }.get(b.stage, "CHECK_FAILED"),
                )
        finally:
            tasks = [t for t in (prefetch, live_kb_task, ec_task) if t]
            for task in tasks:
                if not task.done() and not task.cancelling():
                    task.cancel()
            if current():
                conn.release_media(events)
                self.pending.pop(key)
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    async def shutdown(self):
        if self.plugins:
            self.plugins.stop()
        for timer in self._pause_timers.values():
            timer.cancel()
        self._pause_timers.clear()
        for key, batch in self.pending.items():
            self.connectors.get(key[0]).release_media(batch.events)
            self._decision(batch, "SKIPPED", "SHUTDOWN")
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.pending.clear()
