"""A single event loop owns the batch map. No await between the last guard and dispatch."""

import asyncio
import time
from dataclasses import dataclass, field
from uuid import uuid4

from twinforge.agents import AgentRequest
from twinforge.config import digest
from twinforge.connectors.base import BADGE, OutboundMessage, filter_reason
from twinforge.connectors.media import prepare
from twinforge.knowledge import is_sensitive_hr_topic
from twinforge.knowledge.enterprise_context import supports_ec
from twinforge.knowledge.guard import SENSITIVE_HR_REPLY
from twinforge.privacy import redact
from twinforge.storage import now_ms


@dataclass
class Batch:
    id: str = field(default_factory=lambda: uuid4().hex)
    started: float = field(default_factory=time.monotonic)
    events: list = field(default_factory=list)
    deadline: float = 0
    task: asyncio.Task | None = None
    stage: str = "inbound"


class SilenceScheduler:
    def __init__(self, ws, audit, connectors, router, graph, knowledge, hosting, live_kb=None):
        self.hosting = hosting
        self.ws = ws
        self.audit = audit
        self.connectors = connectors
        self.router = router
        self.graph = graph
        self.knowledge = knowledge
        self.live_kb = live_kb
        self.pending = {}
        self.tasks = set()
        self.cooldowns = {}
        self.sending = set()
        self.policy = ws.orchestration

    def _schedule(self, key, batch):
        if batch.task:
            batch.task.cancel()
        batch.task = asyncio.create_task(self._run(key, batch))
        self.tasks.add(batch.task)
        batch.task.add_done_callback(self.tasks.discard)

    def _decision(self, batch, outcome, reason):
        self.audit.decision(batch.events[-1], batch.stage, outcome, reason, batch.id)

    def cancel_conversation(self, key, reason):
        if batch := self.pending.pop(key, None):
            if batch.task and batch.task is not asyncio.current_task():
                batch.task.cancel()
            self._decision(
                batch,
                "ABORTED_BEFORE_SEND"
                if batch.stage in ("generate", "pre_send")
                else "ABORTED_HUMAN_TAKEOVER",
                reason,
            )
        self.cooldowns.pop(key, None)

    def cancel_connector(self, connector_id):
        """A pending batch belongs to the transport identity that received it."""
        for key in list(self.pending):
            if key[0] == connector_id:
                self.cancel_conversation(key, "CONNECTOR_DISCONNECTED")

    def drop_message(self, key, mid):
        if not (b := self.pending.get(key)):
            return
        for event in list(b.events):
            if event.message_id != mid:
                continue
            self.audit.decision(event, b.stage, "ABORTED_RECALLED", "RECALLED", b.id)
            b.events.remove(event)
            b.task.cancel()
            if not b.events:
                self.pending.pop(key, None)
            else:
                self._schedule(key, b)

    def _route(self, event, batch_id=None):
        route = self.hosting.resolve_route(event.connector_id)
        reason = route["route_block_reason"]
        if not reason:
            return route
        self.audit.decision(event, "route", "SKIPPED", reason, batch_id)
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

    async def inbound(self, e, window=None):
        if e.workspace_id != self.ws.workspace_id or e.platform != e.connector_id:
            raise ValueError("事件不属于当前工作区或连接器")
        conn = self.connectors.get(e.connector_id)
        key = (e.connector_id, e.conversation_id)
        if not self.audit.inbound(e):
            return {"status": "duplicate", "trace_id": e.trace_id}

        def done(status, reason):
            self.audit.decision(e, "inbound", status, reason)
            return {"status": status.lower(), "reason": reason, "trace_id": e.trace_id}

        if BADGE in e.text:
            return done("SKIPPED", "SELF_LOOP")
        for block in e.blocks:
            block.text = redact(block.text)
        conn.observe(e)
        if e.event_kind == "message_recalled":
            self.drop_message(key, e.message_id)
            return done("SIGNAL", "RECALLED")
        if e.is_from_owner or e.event_kind == "read_receipt" or e.is_read:
            reason = (
                "READ_STATUS_TRUE" if e.is_read or e.event_kind == "read_receipt" else "OWNER_REPLIED"
            )
            batch = self.pending.get(key)
            if (
                e.is_from_owner
                or not batch
                or e.is_read
                or any(ev.message_id == e.message_id for ev in batch.events)
            ):
                self.cancel_conversation(key, reason)
            return done("SKIPPED" if e.is_read else "SIGNAL", reason)
        if reason := filter_reason(e, self.policy, self.audit.hash):
            return done("SKIPPED", reason)
        route = self._route(e)
        if not route["routable"]:
            return route
        if key in self.sending:
            return done("SKIPPED", "IN_FLIGHT")
        until, count = self.cooldowns.get(key, (0, 0))
        if time.monotonic() < until:
            return done("SKIPPED", "COOLDOWN")
        if count >= self.policy.max_consecutive_auto_replies:
            return done("SKIPPED", "LOOP_BREAKER")
        b = self.pending.setdefault(key, Batch())
        if b.events and b.events[-1].trust_zone != e.trust_zone:
            self.cancel_conversation(key, "TRUST_ZONE_CHANGED")
            b = self.pending.setdefault(key, Batch())
        if b.events:
            self._decision(b, "MERGED", "FOLLOW_UP")
        b.events.append(e)
        b.stage = "inbound"
        window = window or (
            self.ws.simulator_window_sec
            if e.platform == "simulator"
            else self.policy.silence_window_sec
        )
        b.deadline = min(b.started + self.policy.max_batch_wait_sec, time.monotonic() + window)
        self._schedule(key, b)
        # Inbound history queries must not block webhook acknowledgement or incoming owner signals.
        return {"status": "pending", "trace_id": e.trace_id, **self._state(b)}

    def _state(self, b):
        return {
            "batch_id": b.id,
            "stage": b.stage,
            "count": len(b.events),
            "deadline_ms": now_ms() + max(0, round((b.deadline - time.monotonic()) * 1000)),
        }

    def state(self, conversation_id):
        b = self.pending.get(("simulator", conversation_id))
        return self._state(b) if b else None

    def _prefetch(self, events):
        last = events[-1]
        text = "\n".join(e.text for e in events)
        chunks = self.knowledge.search(text, last.trust_zone, 5)
        return self.graph.assemble_context(
            text, last.sender_display_name, zone=last.trust_zone, knowledge=chunks
        )

    async def _run(self, key, b):
        events = b.events.copy()
        event = events[-1]
        conn = self.connectors.get(key[0])
        prefetch = live_kb_task = None

        def current():
            return self.pending.get(key) is b and b.task is asyncio.current_task()

        async def guard(stage):
            b.stage = stage
            reason = await conn.takeover(events)
            if not current():
                return False
            if reason:
                self.cancel_conversation(key, reason)
                return False
            return True

        try:
            if not await guard("inbound"):
                return
            self._decision(b, "QUEUED", "WINDOW_RESET" if len(events) > 1 else "WINDOW_STARTED")
            b.stage = "media"
            if not await prepare(events, conn, self.ws.media, self.audit.folder):
                self._decision(b, "SKIPPED", "MEDIA_UNAVAILABLE")
                return
            b.stage = "silence"
            text = redact("\n".join(e.text for e in events))
            sensitive = is_sensitive_hr_topic(text)
            spaces = self.ws.live_knowledge_spaces
            profile = self.ws.dingtalk.dws_profile
            if not sensitive:
                prefetch = asyncio.create_task(asyncio.to_thread(self._prefetch, events))
                if self.live_kb and any(s.enabled for s in spaces):
                    live_kb_task = asyncio.create_task(self.live_kb.prefetch(text, event.trust_zone))
            await asyncio.sleep(max(0, b.deadline - time.monotonic()))
            live_deadline = time.monotonic() + 2.0
            context = await asyncio.wait_for(prefetch, 1.5) if prefetch else {"blocks": []}
            live_text = None
            if live_kb_task:
                done, _ = await asyncio.wait(
                    [live_kb_task], timeout=max(0, live_deadline - time.monotonic())
                )
                if not done:
                    live_kb_task.cancel()
                elif not live_kb_task.cancelled() and live_kb_task.exception() is None:
                    live_text = live_kb_task.result()
            if not await guard("silence_expire"):
                return
            self._decision(b, "PROCEED", "NO_TAKEOVER")
            route = self._route(event, b.id)
            if not route["routable"]:
                return
            b.stage = "generate"
            blocks = list(context["blocks"])
            if spaces != self.ws.live_knowledge_spaces or profile != self.ws.dingtalk.dws_profile:
                live_text = None
            if live_text:
                blocks.append({"id": "live_kb", "layer": "live_kb", "text": live_text[:4500]})
            policy = self.ws.enterprise_context
            allow_tools = (
                policy.enabled
                and not sensitive
                and supports_ec(route["agent_id"], route["agent_protocol"])
            )
            request = AgentRequest(
                trace_id=event.trace_id,
                model_role="reply",
                agent_id=route["agent_id"],
                workspace_id=event.workspace_id,
                # A subsequent turn must not inherit cloud excerpts via Agent history.
                session=self.audit.hash(
                    event.trace_id if live_text else digest(*key, event.trust_zone)
                ),
                context_blocks=blocks,
                user_payload=text,
                tool_policy="read_only" if allow_tools else "none",
                mcp_policy=policy if allow_tools else None,
            )
            answer = await self.router.generate(request)
            if not current():
                return
            if request.agent_id == "qwenwork-ma" and answer.reason_code in (
                "MA_ACTION_REQUIRED",
                "MA_CONTENT_BLOCKED",
            ):
                self._decision(b, "SKIPPED", answer.reason_code)
                return
            if redact(answer.reply_text) != answer.reply_text:
                self._decision(b, "SKIPPED", "SENSITIVE_REPLY")
                return
            if answer.action != "reply":
                self._decision(b, "SKIPPED", "AGENT_DECLINED")
                return
            if sensitive:
                answer.reply_text = SENSITIVE_HR_REPLY
            if not await guard("pre_send"):
                return
            current_route = self._route(event, b.id)
            if not current_route["routable"]:
                return
            if current_route["agent_id"] != request.agent_id:
                self._decision(b, "SKIPPED", "ROUTE_CHANGED")
                return
            if (
                live_text
                and (spaces != self.ws.live_knowledge_spaces or profile != self.ws.dingtalk.dws_profile)
            ) or (allow_tools and policy != self.ws.enterprise_context):
                self._decision(b, "SKIPPED", "KNOWLEDGE_CONFIG_CHANGED")
                return
            if not self.policy.work_hours.active():
                self._decision(b, "SKIPPED", "WORK_HOURS_OFF")
                return
            # Dispatch is deliberately outside the cancellable queue. Persist the key first.
            self.pending.pop(key)
            idem = digest("out", b.id, "1")
            if not self.audit.reserve(event, b.id, idem, answer):
                return
            self.sending.add(key)
            msg = OutboundMessage(
                event=event, text=BADGE + " " + answer.reply_text, idempotency_key=idem
            )
            status = "DELIVERY_UNKNOWN"
            try:
                receipt = await asyncio.wait_for(conn.send_reply(msg), 15)
                status = receipt.status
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
                self.audit.finish(idem, status)
                self._decision(b, status, "AUTO_REPLY" if status == "SENT" else status)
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
            tasks = [t for t in (prefetch, live_kb_task) if t]
            for task in tasks:
                if not task.done() and not task.cancelling():
                    task.cancel()
            if current():
                self.pending.pop(key)
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    async def shutdown(self):
        for batch in self.pending.values():
            self._decision(batch, "SKIPPED", "SHUTDOWN")
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.pending.clear()
