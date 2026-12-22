import asyncio
import base64
import binascii
import re
import time
from collections import deque
from uuid import uuid4

from twinforge.storage import now_ms

from .base import (
    AttachmentMeta,
    ConnectorCapabilities,
    ContentBlock,
    DeliveryReceipt,
    EventEnvelope,
    IMConnector,
    TrustZone,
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


class Simulator(IMConnector):
    def __init__(self, workspace_id="default"):
        super().__init__(workspace_id)
        self.history = deque(maxlen=500)
        self._seq = 0
        self.connected = True
        self._staged_media = {}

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
            blocks.append(ContentBlock(kind="image", media_ref=key, attachment=meta))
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
        role = {"read_receipt": "read", "message_recalled": "recall"}.get(
            e.event_kind, "reply" if e.is_from_owner else "inbound"
        )
        self._seq += 1
        self.history.append(
            {
                "seq": self._seq,
                "connector_id": "simulator",
                "role": role,
                "conversation_id": e.conversation_id,
                "message_id": e.message_id,
                "text": e.text,
                "attachments": e.media_summary()["items"],
                "time": now_ms(),
                "trace_id": e.trace_id,
            }
        )

    async def send_reply(self, message):
        msg_id = f"sim-out-{message.idempotency_key[:12]}"
        self._seq += 1
        self.history.append(
            {
                "seq": self._seq,
                "connector_id": "simulator",
                "role": "assistant",
                "agent_id": message.agent_id,
                "agent_name": message.agent_name,
                "model_used": message.model_used,
                "reply_badge_enabled": message.reply_badge_enabled,
                "message_id": msg_id,
                "text": message.text,
                "conversation_id": message.event.conversation_id,
                "time": now_ms(),
                "trace_id": message.event.trace_id,
            }
        )
        return DeliveryReceipt(status="SENT", remote_message_id=msg_id)
