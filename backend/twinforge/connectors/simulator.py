import asyncio
import base64
import binascii
import re
import time
from collections import deque
from datetime import datetime
from uuid import uuid4

from twinforge.privacy import redact
from twinforge.storage import now_ms

from .base import (
    AttachmentMeta,
    ConnectorCapabilities,
    ContentBlock,
    DeliveryReceipt,
    EventEnvelope,
    IMConnector,
    TrustZone,
    message_attributes,
)
from .images import ImageError, inspect_image, write_private


def _decode_image(value, config):
    match = re.match(r"data:image/[a-z0-9.+-]+;base64,", value, re.IGNORECASE)
    if match:
        value = value[match.end() :]
    if len(value) > ((config.max_image_bytes + 2) // 3) * 4:
        raise ValueError("图片超过单张大小上限")
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("图片 Base64 编码无效") from None
    try:
        mime, width, height = inspect_image(data, config)
    except ImageError as exc:
        raise ValueError(
            {
                "EMPTY_FILE": "图片不能为空",
                "TOO_LARGE": "图片超过单张大小上限",
                "PIXEL_BOMB": "图片尺寸或像素数超出上限",
            }.get(exc.code, "图片格式不支持或文件已损坏")
        ) from None
    return data, mime, width, height


def _excluded(row):
    reason = row.get("takeover_result", {}).get("reason", "")
    return reason.startswith(("FILTERED_", "BLOCKED_"))


class SimulatedEvent(EventEnvelope):
    media_outcome: str | None = None
    relation_tier: str | None = None


class Simulator(IMConnector):
    def __init__(self, workspace_id="default", *, material_search=None):
        super().__init__(workspace_id)
        self._material_search = material_search
        self.history = deque(maxlen=500)
        self._seq = 0
        self.connected = True
        self.calendar_events: list[dict] = []
        self._staged_media = {}
        self.media_outcome = "SENT"
        self.recipient_verified = True
        self.material_access = True
        self.relation_tier = "familiar_peer"

    async def list_calendar_events(self, start: datetime, end: datetime) -> list[dict]:
        # The same local window check applies to provider results and synthetic events.
        return list(self.calendar_events)

    def stage_images(self, images, config):
        if len(images) > config.max_images_per_message:
            raise ValueError(f"每条消息最多附带 {config.max_images_per_message} 张图片")
        staged, blocks = {}, []
        for image in images:
            key = uuid4().hex
            meta = AttachmentMeta(source="simulator", media_ref=key, ref_type="simulator")
            if not image.simulate_download_failure:
                data, mime, w, h = _decode_image(image.data_base64, config)
                meta.mime_type, meta.width, meta.height, meta.size_bytes = mime, w, h, len(data)
                staged[key] = data
            blocks.append(ContentBlock(kind="image", raw_type="image", media_ref=key, attachment=meta))
        loop = asyncio.get_running_loop()
        for key, data in staged.items():
            while len(self._staged_media) >= 64:
                self._release(next(iter(self._staged_media)))
            self._staged_media[key] = (
                data,
                time.monotonic() + 900,
                loop.call_later(900, self._release, key),
            )
        return blocks

    def _release(self, key):
        entry = self._staged_media.pop(key, None)
        if entry:
            entry[2].cancel()

    def release_media(self, events):
        for event in events:
            for block in event.image_blocks:
                self._release(block.media_ref)

    async def shutdown(self):
        for key in list(self._staged_media):
            self._release(key)
        await super().shutdown()

    async def download_media(self, event, block, directory):
        entry = self._staged_media.get(block.media_ref)
        if not entry or time.monotonic() >= entry[1]:
            raise ImageError("DOWNLOAD_FAILED")
        return write_private(directory, entry[0])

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
        files = []
        for block in blocks:
            try:
                files.append(await self.download_media(None, block, directory))
            except ImageError as error:
                files.append(error)
        return files

    def update_media(self, event):
        for item in reversed(self.history):
            if item["role"] == "inbound" and item["trace_id"] == event.trace_id:
                item["attachments"] = event.media_summary()["items"]
                break

    def capabilities(self):
        return ConnectorCapabilities(
            supports_interactive_card=True,
            supports_doc_link=True,
            supports_forward_message=True,
            supports_emotion=True,
            personal_identity=True,
            supports_media_download=True,
            supports_read_status=True,
            supports_read_receipt_event=True,
            read_detection_support="native_event",
            takeover_detection_note="支持模拟本人已读与本人回复，两种信号均可接管。",
            supports_unread_safe_history=True,
        )

    def make(
        self,
        text="",
        conversation_id="demo-dm",
        conversation_type="dm",
        sender_id="guest",
        event_id=None,
        message_id=None,
        mention=True,
        action="inbound",
        is_read=False,
        images=(),
        sender_display_name=None,
        trust_zone=None,
        occurred_at_ms=None,
        sender_type="user",
        message_type="text",
        media_outcome=None,
        relation_tier=None,
        choice_id=None,
    ):
        if action != "inbound":
            sender_type, message_type = "user", "text"
        eid = event_id or uuid4().hex
        target = next(
            (
                x
                for x in reversed(self.history)
                if x["conversation_id"] == conversation_id
                and x["role"] == "inbound"
                and not x.get("is_seed")
                and not x.get("recalled")
                and not _excluded(x)
            ),
            None,
        )
        if not message_id and action in ("read", "recall") and target:
            message_id = target["message_id"]
        return SimulatedEvent(
            media_outcome=media_outcome,
            relation_tier=relation_tier,
            platform="simulator",
            connector_id="simulator",
            workspace_id=self.workspace_id,
            event_id=eid,
            message_id=message_id or eid,
            conversation_id=conversation_id,
            conversation_type=conversation_type,
            sender_id=sender_id if action == "inbound" else "owner",
            **message_attributes(sender_type, message_type),
            sender_display_name=sender_display_name
            if sender_display_name is not None
            else ("模拟联系人" if action == "inbound" else "我"),
            occurred_at_ms=now_ms() if occurred_at_ms is None else occurred_at_ms,
            is_from_owner=action == "reply",
            is_mention_owner=mention,
            is_read=is_read,
            event_kind={"read": "read_receipt", "recall": "message_recalled"}.get(
                action, "card_action" if choice_id else "message_received"
            ),
            action_name="material_choice" if choice_id else "",
            action_context={"choice_id": choice_id, "index": text.strip()} if choice_id else {},
            trust_zone=trust_zone
            or (TrustZone.INTERNAL_DM if conversation_type == "dm" else TrustZone.INTERNAL_GROUP),
            blocks=([ContentBlock(text=text)] if text else []) + list(images),
        )

    def history_page(self, conversation_id, limit=None, before_seq=None):
        history = [item for item in self.history if item["conversation_id"] == conversation_id]
        earlier = [item for item in history if before_seq is None or item["seq"] < before_seq]
        items = earlier[-limit:] if limit else earlier
        return {
            "items": items,
            "total": len(history),
            "has_more": len(items) < len(earlier),
            "next_before_seq": items[0]["seq"] if items and (limit or before_seq) else None,
        }

    def observe(self, e):
        super().observe(e)
        if e.event_kind == "message_recalled":
            for item in self.history:
                if item["conversation_id"] == e.conversation_id and item["message_id"] == e.message_id:
                    item["recalled"] = True
        role = {"read_receipt": "read", "message_recalled": "recall"}.get(
            e.event_kind, "reply" if e.is_from_owner else "inbound"
        )
        self._append(e, role)

    def _append(self, e, role, **fields):
        self._seq += 1
        item = {
            "seq": self._seq,
            "connector_id": "simulator",
            "role": role,
            "conversation_id": e.conversation_id,
            "conversation_type": e.conversation_type,
            "trust_zone": e.trust_zone,
            "sender_id": e.sender_id,
            "sender_type": "bot" if role == "assistant" else e.sender_type,
            "message_type": "text" if role == "assistant" else e.message_type,
            "sender_display_name": redact(e.sender_display_name),
            "is_seed": False,
            "occurred_at_ms": e.occurred_at_ms,
            "message_id": e.message_id,
            "text": redact(e.text),
            "attachments": e.media_summary()["items"],
            "time": e.occurred_at_ms,
            "trace_id": e.trace_id,
            **fields,
        }
        self.history.append(item)
        return item

    def seed_history(
        self,
        conversation_id,
        messages,
        *,
        conversation_type="dm",
        trust_zone=None,
        ref_ms=None,
        sender_display_name=None,
    ):
        ref_ms = now_ms() if ref_ms is None else ref_ms
        seeded = []
        rows = [m if isinstance(m, dict) else m.model_dump() for m in messages]
        for row in sorted(rows, key=lambda r: -r.get("age_seconds", 180)):
            role = {"self": "reply", "other": "inbound", "assistant": "assistant"}[row["role"]]
            event = self.make(
                text=row["text"],
                conversation_id=conversation_id,
                conversation_type=conversation_type,
                trust_zone=trust_zone,
                sender_display_name=row.get("sender_name")
                or (sender_display_name if role == "inbound" else "我"),
                occurred_at_ms=max(0, ref_ms - row.get("age_seconds", 180) * 1000),
                action=role,
            )
            seeded.append(self._append(event, role, is_seed=True))
        return seeded

    def clear_history(self, conversation_id=None):
        before = len(self.history)
        self.history = deque(
            (
                r
                for r in self.history
                if conversation_id is not None and r["conversation_id"] != conversation_id
            ),
            maxlen=self.history.maxlen,
        )
        self.signals = deque(
            (s for s in self.signals if conversation_id is not None and s[0] != conversation_id),
            maxlen=self.signals.maxlen,
        )
        return before - len(self.history)

    def record_decision(self, trace_id, summary):
        for row in reversed(self.history):
            if row["trace_id"] == trace_id and row["role"] in ("assistant", "inbound"):
                row["decision_summary"] = summary
                if row["role"] == "inbound":
                    break

    def history_event(self, row):
        return EventEnvelope(
            connector_id="simulator",
            platform="simulator",
            workspace_id=self.workspace_id,
            conversation_id=row["conversation_id"],
            conversation_type=row["conversation_type"],
            trust_zone=row["trust_zone"],
            event_id=row["message_id"],
            message_id=row["message_id"],
            sender_id=row["sender_id"],
            sender_type=row["sender_type"],
            message_type=row["message_type"],
            sender_display_name=row["sender_display_name"],
            is_from_owner=row["role"] == "reply",
            is_bot=row["role"] == "assistant",
            occurred_at_ms=row["occurred_at_ms"],
            blocks=([ContentBlock(text=row["text"])] if row["text"] else [])
            + [ContentBlock(kind="image", raw_type="image") for _ in row["attachments"]],
        )

    async def fetch_history(self, conv_id, limit=15, *, mark_as_read=False):
        await super().fetch_history(conv_id, limit, mark_as_read=mark_as_read)
        rows = [
            row
            for row in self.history
            if row["conversation_id"] == conv_id
            and row["role"] in ("inbound", "reply", "assistant")
            and not row.get("recalled")
            and not _excluded(row)
        ]
        return [self.history_event(row) for row in rows[-limit:]] if limit > 0 else []

    async def inspect_takeover(self, events, *, detection_mode="owner_read"):
        # Real-time signals are authoritative even when simulated history is unavailable.
        history, _, _ = await self.fetch_context_history(events)
        return await self._takeover_reason(events, history, detection_mode), history

    def _owner_after_batch(self, events, message_id, occurred_at_ms):
        batch_ids = {event.message_id for event in events}
        first_seq = owner_seq = None
        for row in self.history:
            if row["conversation_id"] != events[0].conversation_id:
                continue
            if row["role"] == "inbound" and row["message_id"] in batch_ids and first_seq is None:
                first_seq = row["seq"]
            if row["role"] == "reply" and row["message_id"] == message_id:
                if row["is_seed"]:
                    return False
                owner_seq = row["seq"]
        if first_seq is not None and owner_seq is not None:
            return owner_seq > first_seq
        return message_id in batch_ids or occurred_at_ms > min(e.occurred_at_ms for e in events)

    def search_material_metadata(self, query: str, *, limit=8) -> list[dict]:
        # Only the read-only search is injected. Delivery always stays in this simulator.
        if not self._material_search or not self.material_access:
            return []
        return self._material_search(query, limit=limit)

    @staticmethod
    def simulated_materials():
        from twinforge.reply_plugins.material_forward.retrieval import MaterialCandidate

        return [
            MaterialCandidate(
                "产品使用手册.pdf",
                "simulator",
                "manual",
                "workspace_internal",
                "forward_message",
                "demo-file",
                owner_sent=True,
                same_conversation=True,
            ),
            MaterialCandidate(
                "Q4 Product Overview.pdf",
                "simulator",
                "overview",
                "workspace_internal",
                target_id="demo-overview",
            ),
            MaterialCandidate(
                "产品介绍", "simulator", "intro", "workspace_internal", target_id="demo-intro"
            ),
            MaterialCandidate(
                "产品方案", "simulator", "v1", "workspace_internal", target_id="demo-one", version="v1"
            ),
            MaterialCandidate(
                "产品方案", "simulator", "v2", "workspace_internal", target_id="demo-two", version="v2"
            ),
            MaterialCandidate("产品资料（受限）", "simulator", "private", "owner_only"),
        ]

    def simulated_grant(self, event, account, audit):
        from twinforge.reply_plugins.policy import MaterialGrant, RecipientGrant

        if not self.recipient_verified:
            return None
        return RecipientGrant(
            account_scope=account,
            conversation_hash=audit.hash(event.conversation_id),
            sender_hash=audit.hash(event.sender_id),
            zone=event.trust_zone,
            members_verified=True,
            expires_at_ms=2**63 - 1,
            materials=[
                MaterialGrant(
                    source_hash=item.source_hash,
                    kind=item.kind,
                    target_id=item.target_id,
                    disclosure_scope="workspace_internal",
                    reviewed=True,
                    official=True,
                )
                for item in self.simulated_materials()
                if self.material_access and item.target_id
            ],
        )

    @staticmethod
    def simulated_emotions():
        from twinforge.reply_plugins.gif_reply.catalog import Emotion

        return [
            Emotion(
                id="cheer",
                name="开心回应",
                emotion_id="demo-cheer",
                media_id="demo-wave",
                scenes=["casual_chat", "thanks", "celebration"],
                reviewed=True,
                enabled=True,
            )
        ]

    def record_plugins(self, trace_id, records):
        for row in reversed(self.history):
            if row["trace_id"] == trace_id and row["role"] == "inbound":
                row["plugin_decisions"] = records
                break

    def record_delivery(self, trace_id, status):
        for row in reversed(self.history):
            if row["trace_id"] == trace_id and row["role"] == "inbound":
                row["plugin_delivery"] = status
                break

    async def send_action(self, action):
        target, _ = action.resolve("simulator", self.workspace_id)
        status = action.event.media_outcome or self.media_outcome
        if status != "SENT":
            return DeliveryReceipt(status=status)
        mid = f"sim-out-{action.idempotency_key[:12]}"
        sent = now_ms()
        title = ""
        if action.kind == "forward_message":
            title = next(
                (m.title for m in self.simulated_materials() if m.target_id == target), "原文件"
            )
        self._append(
            action.event,
            "assistant",
            message_id=mid,
            time=sent,
            occurred_at_ms=sent,
            text="",
            attachments=[],
            sender_id="assistant",
            sender_display_name="我(AI分身)",
            message_type=action.kind,
            media_action=action.kind,
            media_title=title,
        )
        return DeliveryReceipt(status="SENT", remote_message_id=mid)

    async def send_reply(self, message):
        msg_id = f"sim-out-{message.idempotency_key[:12]}"
        sent = now_ms()
        self._append(
            message.event,
            "assistant",
            agent_id=message.agent_id,
            agent_name=message.agent_name,
            model_used=message.model_used,
            reply_badge_enabled=message.reply_badge_enabled,
            message_id=msg_id,
            text=message.text,
            time=sent,
            occurred_at_ms=sent,
            attachments=[],
            sender_id="assistant",
            sender_display_name="我(AI分身)",
            choices=[choice.model_dump() for choice in message.choices],
        )
        return DeliveryReceipt(status="SENT", remote_message_id=msg_id)
