import asyncio
import base64
import hashlib
import hmac
import json
import shutil
from urllib.parse import unquote

import httpx

from twinforge.config import DingConfig

from .base import (
    ConnectorCapabilities,
    ContentBlock,
    DeliveryReceipt,
    EventEnvelope,
    IMConnector,
    fresh,
    timestamp,
)

UNREAD_LIMIT = 100


def content(data):
    v = data.get("text") or data.get("content") or ""
    if isinstance(v, dict):
        v = v.get("content") or v.get("text", "")
    return str(v).strip()


def _conversation_read(result, conv_id):
    """Infer a read only from an explicit zero or a complete list that omits this chat."""
    if not isinstance(result, dict):
        return False
    # With no rows, +unread-chats can return the original result.conversations envelope.
    payload = result.get("result", result)
    for part in (result, payload):
        if (
            not isinstance(part, dict)
            or part.get("success", True) is not True
            or part.get("error")
            or part.get("complete", True) is not True
            or part.get("hasMore")
            or part.get("truncated")
            or part.get("partial")
            or part.get("failures")
            or part.get("failedCount")
        ):
            return False
    rows = payload.get("conversations")
    if not isinstance(rows, list):
        return False
    found = False
    for row in rows:
        if not isinstance(row, dict):
            return False
        cid = row.get("conversationId") or row.get("openConversationId")
        if not isinstance(cid, str) or not cid.strip():
            return False
        if cid.strip() == conv_id:
            # dws normally omits the count. Membership alone then means unread.
            count = row.get("unread", row.get("unreadCount", row.get("unreadPoint")))
            if isinstance(count, bool) or count not in (0, "0"):
                return False
            found = True
    # The shortcut has --count but no cursor. A full page cannot prove absence.
    return found or len(rows) < UNREAD_LIMIT


class DingTalkConnector(IMConnector):
    # The conversation list can lag an incoming event. Explicit signals still apply immediately.
    read_status_delay_ms = 2_000

    def __init__(self, workspace_id="default", config=None):
        super().__init__(workspace_id, config or DingConfig())

    def capabilities(self):
        personal = self.config.mode == "dws"
        return ConnectorCapabilities(
            personal_identity=personal,
            bot_identity=not personal,
            supports_read_status=personal,
            supports_unread_safe_history=personal,
            supports_quote_reply=personal,
            supports_media_download=personal,
        )

    def verify_signature(self, ts, sign):
        secret = self.config.get("signing_secret")
        if not secret or not fresh(ts):
            return False
        mac = hmac.new(secret.encode(), f"{ts}\n{secret}".encode(), hashlib.sha256)
        return hmac.compare_digest(base64.b64encode(mac.digest()), unquote(sign).encode())

    def parse_dws(self, line):
        data = json.loads(line) if isinstance(line, (str, bytes)) else line
        return self.parse(data)

    def parse(self, raw):
        data = raw.get("data", raw.get("payload", raw))
        if isinstance(data, str):
            data = json.loads(data)
        data = {**raw, **data}
        kind = str(data.get("type") or data.get("eventType") or data.get("event_kind", ""))
        owner = self.config.get("owner_id")
        group = (
            str(data.get("conversationType", data.get("conversation_type", ""))).lower()
            in (
                "group",
                "2",
            )
            or kind.endswith(("_at", "_group_all"))
            or kind == "at"
        )
        sender = str(
            data.get("sender_open_dingtalk_id")
            or data.get("senderOpenDingTalkId")
            or data.get("senderOpenDingtalkId")
            or data.get("senderUserId")
            or data.get("senderStaffId")
            or data.get("senderId")
            or data.get("sender_id")
            or data.get("reader_open_dingtalk_id")
            or data.get("recaller_open_dingtalk_id")
            or ""
        )
        action = "message_received"
        if "recall" in kind:
            action = "message_recalled"
        elif "read" in kind:
            # dws identifies the reader separately from the original message author.
            if kind.startswith("user_im_message_read_"):
                sender = str(data.get("reader_open_dingtalk_id") or "")
            if not owner or sender != owner:
                return None
            action = "read_receipt"
        elif "card_action" in kind:
            action = "card_action"
        mid = str(
            data.get("message_id")
            or data.get("msgId")
            or data.get("messageId")
            or data.get("openMessageId")
            or ""
        )
        event_id = str(
            data.get("event_id")
            or data.get("eventId")
            or (mid if action == "message_received" else f"{action}:{mid}")
        )
        typ = str(
            data.get("msgtype") or data.get("message_type") or data.get("msgType") or "text"
        ).lower()
        media_id = data.get("media_id") or data.get("mediaId")
        if isinstance(data.get("content"), dict):
            media_id = media_id or data["content"].get("mediaId")
        block_kind = {"voice": "voice", "audio": "voice", "picture": "image", "image": "image"}.get(typ)
        if not media_id or self.config.mode != "dws":
            block_kind = None
        blocks = [
            ContentBlock(
                kind=block_kind or ("text" if typ in ("text", "markdown", "1") else "unsupported"),
                text="" if block_kind else content(data),
                media_ref=media_id if block_kind else None,
                raw_type=typ,
            )
        ]
        if quote := data.get("quoted_message"):
            blocks.append(
                ContentBlock(
                    kind="quote",
                    text="[引用] " + content(quote),
                    quoted_message_id=quote.get("message_id"),
                )
            )
        if items := data.get("forward_messages"):
            blocks.append(
                ContentBlock(
                    kind="forward",
                    text="[转发] " + "\n".join(content(it) for it in items),
                    forward_items=items,
                )
            )
        return EventEnvelope(
            platform="dingtalk",
            connector_id="dingtalk",
            workspace_id=self.workspace_id,
            conversation_id=str(
                data.get("conversation_id")
                or data.get("conversationId")
                or data.get("openConversationId")
                or ""
            ),
            conversation_type="group" if group else "dm",
            event_id=event_id,
            message_id=mid,
            event_kind=action,
            sender_id=sender,
            sender_display_name=str(
                data.get("sender") or data.get("senderNick") or data.get("senderName", "")
            ),
            is_from_owner=bool(data.get("is_from_owner") or data.get("isSelf") or owner == sender),
            is_bot=bool(
                data.get("isRobot")
                or data.get("is_bot")
                or data.get("senderType") in ("bot", "robot", "system")
            ),
            is_mention_owner=bool(
                data.get("isInAtList")
                or data.get("is_mention_owner")
                or kind.endswith("_at")
                or kind == "at"
            ),
            is_mention_all=bool(data.get("isAtAll") or data.get("is_mention_all")),
            is_read=data.get("readStatus", data.get("read_status")) == "READ",
            blocks=blocks,
            occurred_at_ms=timestamp(
                data.get("event_time"),
                data.get("createTime"),
                data.get("create_time"),
                data.get("timestamp"),
            ),
            trust_zone=("internal_group" if group else "internal_dm")
            if self.config.internal
            else "external",
        )

    def command(self, *parts):
        profile = ["--profile", self.config.dws_profile] if self.config.dws_profile else []
        return ["dws", *parts, *profile]

    def subscribe(self, on_event):
        super().subscribe(on_event)
        if not self.config.enabled:
            return
        if self.config.mode == "dws":
            if shutil.which("dws") and self.config.get("owner_id"):
                for kind in ("all-direct", "at-me"):
                    self.watch(self.command("event", "+listen-im", "--kind", kind), self.parse_dws)
        else:
            self.connected = bool(self.config.get("signing_secret"))

    async def _run(self, *args, cwd=None):
        p = await asyncio.create_subprocess_exec(
            *self.command("chat", *args, "--format", "json"),
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            out, _ = await asyncio.wait_for(p.communicate(), 10)
        finally:
            if p.returncode is None:
                p.kill()
                await p.wait()
        if p.returncode:
            raise RuntimeError("dws 请求失败")
        result = json.loads(out)
        if not isinstance(result, dict) or result.get("success") is False or result.get("error"):
            raise RuntimeError("dws 返回错误")
        return result.get("data", result)

    async def check_read_state(self, conv_id, message_ids):
        if await super().check_read_state(conv_id, message_ids):
            return True
        if self.config.mode != "dws" or not conv_id or not message_ids:
            return False
        try:
            result = await self._run("+unread-chats", "--count", str(UNREAD_LIMIT))
        except (OSError, RuntimeError, ValueError):
            return False
        return _conversation_read(result, conv_id)

    async def history_for(self, events):
        event = events[-1]
        peer = event.sender_id if event.conversation_type == "dm" else None
        return await self.fetch_history(event.conversation_id, mark_as_read=False, peer=peer)

    async def fetch_history(self, conv_id, limit=15, *, mark_as_read=False, peer=None):
        await super().fetch_history(conv_id, limit, mark_as_read=mark_as_read)
        if self.config.mode != "dws":
            return []
        # The read-only +chat-messages shortcut has no mark-as-read flag.
        target = ["--open-dingtalk-id", peer] if peer else ["--group", conv_id]
        result = await self._run("+chat-messages", *target, "--limit", str(limit), "--no-reactions")
        messages = result["messages"]
        if any(m.get("conversationId", conv_id) != conv_id for m in messages):
            raise ValueError("会话不匹配")
        return [self.parse({"conversation_id": conv_id, **m}) for m in messages]

    async def download_media(self, event, block, directory):
        if self.config.mode != "dws":
            raise ValueError("仅 dws 可拉取媒体")
        await self._run(
            "+messages-resource-download",
            "--type",
            "mediaId",
            "--resource-id",
            block.media_ref,
            "--message-id",
            event.message_id,
            "--open-conversation-id",
            event.conversation_id,
            "--output",
            "./downloads/",
            cwd=directory,
        )
        files = [
            p
            for p in (directory / "downloads").rglob("*")
            if p.is_file() and p.resolve().is_relative_to(directory)
        ]
        if len(files) != 1:
            raise ValueError("无法确定媒体文件")
        return files[0]

    async def send_reply(self, message):
        e = message.event
        if self.config.mode == "dws":
            result = await self._run(
                "+messages-reply",
                "--message-id",
                e.message_id,
                "--content",
                message.text,
                "--idempotency-key",
                message.idempotency_key,
                "--wait-delivery",
                "--yes",
            )
            # --wait-delivery can still return "unknown" alongside an openMessageId.
            status = str(result.get("deliveryStatus", "")).strip().lower()
            if status == "failed":
                return DeliveryReceipt(status="FAILED")
            sent = status in ("delivered", "sent", "success")
        else:
            code = self.config.get("bot_id")
            token = self.config.get("access_token")
            if not code or not token:
                return DeliveryReceipt(status="FAILED")
            group = e.conversation_type == "group"
            target = {"openConversationId": e.conversation_id} if group else {"userIds": [e.sender_id]}
            endpoint = "groupMessages/send" if group else "oToMessages/batchSend"
            async with httpx.AsyncClient(timeout=10) as client:
                res = await client.post(
                    "https://api.dingtalk.com/v1.0/robot/" + endpoint,
                    headers={"x-acs-dingtalk-access-token": token},
                    json={
                        **target,
                        "robotCode": code,
                        "msgKey": "sampleText",
                        "msgParam": json.dumps({"content": message.text}),
                    },
                )
                sent = (
                    res.is_success
                    and bool(res.json().get("processQueryKey"))
                    and not res.json().get("invalidStaffIdList")
                )
        return DeliveryReceipt(status="SENT" if sent else "DELIVERY_UNKNOWN")
