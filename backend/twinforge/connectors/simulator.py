from collections import deque
from uuid import uuid4

from twinforge.storage import now_ms

from .base import (
    ConnectorCapabilities,
    ContentBlock,
    DeliveryReceipt,
    EventEnvelope,
    IMConnector,
    TrustZone,
)


class Simulator(IMConnector):
    def __init__(self, workspace_id="default"):
        super().__init__(workspace_id)
        self.history = deque(maxlen=300)
        self.connected = True

    def capabilities(self):
        return ConnectorCapabilities(
            personal_identity=True, supports_read_status=True, supports_unread_safe_history=True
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
    ):
        eid = event_id or uuid4().hex
        target = next(
            (
                x
                for x in reversed(self.history)
                if x["conversation_id"] == conversation_id and x["role"] == "inbound"
            ),
            None,
        )
        if not message_id and action in ("read", "recall") and target:
            message_id = target["message_id"]
        return EventEnvelope(
            platform="simulator",
            connector_id="simulator",
            workspace_id=self.workspace_id,
            event_id=eid,
            message_id=message_id or eid,
            conversation_id=conversation_id,
            conversation_type=conversation_type,
            sender_id=sender_id if action == "inbound" else "owner",
            sender_display_name="小林" if action == "inbound" else "我",
            is_from_owner=action == "reply",
            is_mention_owner=mention,
            is_read=is_read,
            event_kind={"read": "read_receipt", "recall": "message_recalled"}.get(
                action, "message_received"
            ),
            trust_zone=TrustZone.INTERNAL_DM if conversation_type == "dm" else TrustZone.INTERNAL_GROUP,
            blocks=[ContentBlock(text=text)] if text else [],
        )

    def observe(self, e):
        super().observe(e)
        role = {"read_receipt": "read", "message_recalled": "recall"}.get(
            e.event_kind, "reply" if e.is_from_owner else "inbound"
        )
        self.history.append(
            {
                "role": role,
                "conversation_id": e.conversation_id,
                "message_id": e.message_id,
                "text": e.text,
                "time": now_ms(),
                "trace_id": e.trace_id,
            }
        )

    async def send_reply(self, message):
        self.history.append(
            {
                "role": "assistant",
                "text": message.text,
                "conversation_id": message.event.conversation_id,
                "time": now_ms(),
                "trace_id": message.event.trace_id,
            }
        )
        return DeliveryReceipt(status="SENT")
