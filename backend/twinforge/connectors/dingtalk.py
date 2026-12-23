import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import subprocess
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

import httpx

from twinforge.config import DING_CLI, DingConfig, digest
from twinforge.privacy import redact_credentials

from .a2ui_choice import choice_payload
from .base import (
    ConnectorCapabilities,
    ContentBlock,
    DeliveryReceipt,
    EventEnvelope,
    IMConnector,
    fresh,
    timestamp,
    wire_message_attributes,
)
from .cli_manager import (
    AUTH_FAILURE,
    UnsupportedCardKey,
    cli_subprocess_env,
    download_auth_failed,
    real_user_home,
    resolve_cli_binary,
    run_cli_json,
)
from .image_content import ding_blocks
from .images import ImageError, downloaded_images

UNREAD_LIMIT = 100
CALENDAR_CACHE_SECONDS = 45


def _material_rows(payload, source, limit):
    key = "documents" if source == "dws_doc" else "files"
    for _ in range(3):
        if not isinstance(payload, dict):
            break
        if (
            payload.get("ok", True) is not True
            or payload.get("success", True) is not True
            or payload.get("outcome", "success") != "success"
            or payload.get("error")
        ):
            return
        payload = payload.get(key, payload.get("data", payload.get("result")))
    if not isinstance(payload, list):
        return
    for row in payload[:limit]:
        if not isinstance(row, dict) or row.get("isFolder"):
            continue
        title = row.get("name") or row.get("title")
        node = row.get("nodeId") or row.get("node_id")
        if (
            not isinstance(title, str)
            or not title.strip()
            or len(title) > 300
            or re.search(r"[\\/:?\x00-\x1f]", title)
            or not isinstance(node, str)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,255}", node)
            or redact_credentials(title) != title
            or redact_credentials(node) != node
        ):
            continue
        if any(str(row.get(key, "")).lower() in ("folder", "directory") for key in ("type", "docType")):
            continue
        title = title.strip()
        ext = row.get("extension") or row.get("docType") or Path(title).suffix or row.get("type")
        ext = ext.lower().lstrip(".") if isinstance(ext, str) else ""
        yield {
            "title": title,
            "node_id": node,
            "extension": ext if re.fullmatch(r"[a-z0-9]{1,16}", ext) else "",
            "source": source,
        }


def content(data):
    v = data.get("text") or data.get("content") or ""
    if isinstance(v, dict):
        v = v.get("content") or v.get("text", "")
    return str(v).strip()


def _mapping(value):
    if isinstance(value, str) and len(value) <= 8192:
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def _card_action(data):
    body = _mapping(data.get("body") or _mapping(data.get("payload")).get("body"))
    details = _mapping(body.get("actionData"))
    action = _mapping(
        details.get("action")
        or body.get("action")
        or data.get("action")
        or data.get("cardAction")
        or data.get("card_action")
    )
    event = _mapping(
        action.get("event") or details.get("event") or body.get("event") or data.get("event")
    )
    name = (
        event.get("name")
        or details.get("name")
        or details.get("actionName")
        or action.get("name")
        or action.get("actionName")
        or action.get("action_name")
        or body.get("actionName")
        or data.get("action_name")
        or data.get("actionName")
        or data.get("eventName")
    )
    context = (
        _mapping(details.get("context"))
        or _mapping(event.get("context"))
        or _mapping(action.get("context") or action.get("value"))
        or _mapping(body.get("context"))
        or _mapping(data.get("action_context") or data.get("actionContext") or data.get("context"))
        or details
    )
    fields = (
        "choice_id",
        "choiceId",
        "choice_index",
        "choiceIndex",
        "index",
        "target",
        "target_id",
        "targetId",
    )
    values = {key: context[key] for key in fields if key in context}
    if any(type(v) not in (int, str) or len(str(v)) > 256 for v in values.values()):
        return "", {}
    if name and not isinstance(name, str):
        return "", {}
    if not name and values.keys() & {"choice_id", "choiceId", "choice_index", "choiceIndex"}:
        name = "material_choice"
    return (name or "")[:64], values


def _card_data(data):
    """Flatten only the event envelope. Action context never supplies addressing fields."""
    body = _mapping(data.get("body"))
    operator = _mapping(body.get("operatorDTO"))
    conversation = _mapping(body.get("conversationContextDTO"))
    space = str(body.get("spaceType") or conversation.get("spaceType") or "").lower()
    open_id = (
        operator.get("openDingTalkId")
        or operator.get("openDingtalkId")
        or operator.get("open_dingtalk_id")
        or body.get("operatorOpenDingTalkId")
        or body.get("senderOpenDingTalkId")
        or body.get("sender_open_dingtalk_id")
        or data.get("operator_open_dingtalk_id")
        or data.get("sender_open_dingtalk_id")
        or data.get("senderOpenDingTalkId")
        or data.get("senderOpenDingtalkId")
    )
    cid = (
        conversation.get("cid")
        or body.get("conversationId")
        or body.get("conversation_id")
        or body.get("openConversationId")
        or data.get("conversation_id")
        or data.get("conversationId")
        or data.get("openConversationId")
    )
    if open_id and not isinstance(open_id, str):
        return None
    sender = open_id or operator.get("uid") or data.get("sender_id") or data.get("senderId")
    if (
        not isinstance(cid, str)
        or not cid.strip()
        or type(sender) not in (str, int)
        or not str(sender).strip()
    ):
        return None
    if not open_id and not str(sender).isdecimal():
        return None
    kind = body.get("conversationType") or data.get("conversation_type") or data.get("conversationType")
    if space:
        kind = "dm" if space == "im_single" else "group"
    elif body and not kind:
        kind = "group"
    return {
        **data,
        "conversation_id": cid,
        "conversationType": kind,
        "sender_open_dingtalk_id": open_id,
        "sender_id": str(sender),
        "event_time": body.get("triggerTimestamp")
        or data.get("triggerTimestamp")
        or data.get("event_time"),
        "is_from_owner": body.get("isSelf") or operator.get("isSelf") or data.get("is_from_owner"),
        "message_id": body.get("messageId")
        or body.get("message_id")
        or body.get("openMessageId")
        or data.get("message_id"),
    }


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

    def __init__(self, workspace_id="default", config=None, *, media=None):
        super().__init__(workspace_id, config or DingConfig())
        self.media = media
        self._calendar_lock = asyncio.Lock()
        self.set_cli_runtime()

    def set_cli_runtime(self, binary_path=None, env=None):
        self._binary_path = binary_path
        self._env = env
        self._calendar_cache = {}

    def _cli_env(self):
        return self._env or cli_subprocess_env(real_user_home())

    def capabilities(self):
        personal = self.config.mode == "dws"
        return ConnectorCapabilities(
            personal_identity=personal,
            supports_doc_link=personal,
            supports_forward_message=personal,
            supports_emotion=personal,
            supports_interactive_card=personal,
            bot_identity=not personal,
            supports_read_status=personal,
            read_detection_support="polling_heuristic" if personal else "unsupported",
            takeover_detection_note=(
                "钉钉 dws 没有实时已读回执。消息满 2 秒后通过未读列表辅助判断，列表截断或不可用时按本人回复接管。"
                if personal
                else "钉钉 Webhook 暂不支持已读回执。仅接受明确的已读信号，否则按本人回复接管。"
            ),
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
        try:
            data = json.loads(line) if isinstance(line, (str, bytes)) else line
            return self.parse(data)
        except (ValueError, TypeError, RecursionError):
            return None

    def parse(self, raw):
        if not isinstance(raw, dict):
            return None
        data = raw.get("data", raw.get("payload", raw))
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except (ValueError, RecursionError):
                return None
        if not isinstance(data, dict):
            return None
        sources = (raw,) if data is raw else (raw, data)
        data = {**raw, **data}
        kind = str(data.get("type") or data.get("eventType") or data.get("event_kind", ""))
        if "card_action" in kind or data.get("eventType") == "user_card_action_triggered":
            kind = "card_action"
            if not (data := _card_data(data)):
                return None
            body = _mapping(data.get("body"))
            sources = (*sources, body, _mapping(body.get("operatorDTO")))
        owner = self.config.get("owner_id")
        group = (
            str(data.get("conversationType") or data.get("conversation_type") or "").lower()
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
        display = data.get("sender")
        if isinstance(display, dict):
            display = display.get("name") or display.get("sender_name")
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
            sender = data["sender_id"]
        mid = str(
            data.get("message_id")
            or data.get("msgId")
            or data.get("messageId")
            or data.get("openMessageId")
            or ""
        )
        event_id = str(data.get("event_id") or data.get("eventId") or "")
        conversation_id = str(
            data.get("conversation_id")
            or data.get("conversationId")
            or data.get("openConversationId")
            or ""
        )
        dws = self.config.mode == "dws"
        raw_type = data.get("msgtype") or data.get("msgType") or data.get("message_type")
        action_name, action_context = "", {}
        if action == "card_action":
            action_name, action_context = _card_action(data)
            if not action_context:
                return None
            if not mid:
                event_id = event_id or digest(
                    "card_action",
                    conversation_id,
                    sender,
                    action_name,
                    json.dumps(action_context, sort_keys=True),
                    str(data.get("event_time") or data.get("timestamp") or ""),
                )
                mid = "card-" + digest(event_id)[:32]
            blocks = []
        elif self.config.location_calendar_lookup and str(raw_type).strip().lower() == "location":
            # A map card's media reference is not an image to download.
            blocks = [ContentBlock(text=content(data), raw_type="location")]
        else:
            blocks = ding_blocks(data, mid, dws)
        if action != "card_action" and (quote := data.get("quoted_message")):
            qid = quote.get("message_id") or quote.get("messageId")
            parts = ding_blocks(quote, qid, dws, "quote")
            caption = "".join(p.text for p in parts)
            blocks.append(
                ContentBlock(
                    kind="quote",
                    text="[引用] "
                    + (
                        caption or "[图片]" if any(p.kind == "image" for p in parts) else content(quote)
                    ),
                    quoted_message_id=qid,
                )
            )
            if not self.media or self.media.include_quoted_images:
                blocks.extend(p for p in parts if p.kind == "image" and (qid or p.media_ref))
        if action != "card_action" and (items := data.get("forward_messages")):
            blocks.append(
                ContentBlock(
                    kind="forward",
                    text="[转发] " + "\n".join(content(it) for it in items),
                    forward_items=items,
                )
            )
            if self.media and self.media.include_forward_images:
                for item in items:
                    if fid := item.get("message_id"):
                        blocks.extend(
                            p for p in ding_blocks(item, fid, dws, "forward") if p.kind == "image"
                        )
        return EventEnvelope(
            platform="dingtalk",
            connector_id="dingtalk",
            workspace_id=self.workspace_id,
            conversation_id=conversation_id,
            conversation_type="group" if group else "dm",
            event_id=event_id or (mid if action == "message_received" else f"{action}:{mid}"),
            message_id=mid,
            event_kind=action,
            action_name=action_name,
            action_context=action_context,
            sender_id=sender or "unknown",
            sender_open_id_verified=dws
            and bool(sender)
            and sender
            in (
                data.get("sender_open_dingtalk_id"),
                data.get("senderOpenDingTalkId"),
                data.get("senderOpenDingtalkId"),
            ),
            outbound_uuid=str(data.get("uuid") or "")[:64] if dws else "",
            sender_display_name=str(data.get("senderNick") or data.get("senderName") or display or ""),
            is_from_owner=bool(
                data.get("is_from_owner")
                or data.get("isSelf")
                or data.get("is_self")
                or data.get("isMine")
                or (owner and owner == sender)
            ),
            **wire_message_attributes(raw_type, *sources),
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
        profile = ["--profile", self.config.cli_profile] if self.config.cli_profile else []
        exe = self._binary_path or resolve_cli_binary(DING_CLI) or DING_CLI
        return [exe, *profile, *parts]

    def search_material_metadata(self, query: str, *, limit=8) -> list[dict]:
        """Read-only discovery. Never send, share, forward, favorite or change access here."""
        query = query.strip()
        if not query or query.startswith("-") or "\x00" in query or redact_credentials(query) != query:
            return []
        limit = max(1, min(limit, 30))
        # Pin both requests to the same executable, profile and environment.
        try:
            command, env = self.command(), self._cli_env()
        except (OSError, RuntimeError, ValueError):
            return []
        results = []
        for service in ("doc", "drive"):
            try:
                output = subprocess.run(
                    [
                        *command,
                        service,
                        "+search",
                        "--query",
                        query,
                        "--limit",
                        str(limit),
                        "-f",
                        "json",
                    ],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=3.5,
                    check=True,
                )
                results.extend(_material_rows(json.loads(output.stdout), f"dws_{service}", limit))
            except FileNotFoundError:
                break
            except (OSError, subprocess.SubprocessError, RuntimeError, ValueError):
                # A failed provider does not invalidate hits from the other one.
                continue
        return results

    def subscribe(self, on_event):
        super().subscribe(on_event)
        if self.config.enabled and self.config.mode == "webhook":
            self.connected = bool(self.config.get("signing_secret"))

    async def _run(self, *args, cwd=None, timeout=10):
        result = await run_cli_json(
            self.command("chat", *args, "-f", "json"), self._cli_env(), timeout=timeout, cwd=cwd
        )
        if cwd is not None and download_auth_failed(result):
            raise RuntimeError("未登录")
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
        except (OSError, RuntimeError, ValueError, TimeoutError):
            return False
        return _conversation_read(result, conv_id)

    async def history_for(self, events):
        event = events[-1]
        peer = event.sender_id if event.conversation_type == "dm" else None
        return await self.fetch_history(
            event.conversation_id,
            mark_as_read=False,
            peer=peer,
            conversation_type=event.conversation_type,
        )

    async def fetch_history(
        self, conv_id, limit=15, *, mark_as_read=False, peer=None, conversation_type="dm"
    ):
        await super().fetch_history(conv_id, limit, mark_as_read=mark_as_read)
        if self.config.mode != "dws":
            return []
        # The read-only +chat-messages shortcut has no mark-as-read flag.
        target = ["--open-dingtalk-id", peer] if peer else ["--group", conv_id]
        result = await self._run("+chat-messages", *target, "--limit", str(limit), "--no-reactions")
        messages = result["messages"]
        if any(m.get("conversationId", m.get("conversation_id", conv_id)) != conv_id for m in messages):
            raise ValueError("会话不匹配")
        return [
            event
            for m in messages
            if (
                event := self.parse(
                    {"conversation_id": conv_id, "conversation_type": conversation_type, **m}
                )
            )
        ]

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
        if self.config.mode != "dws":
            raise NotImplementedError

        async def download(*args):
            try:
                await self._run(*args, cwd=directory, timeout=timeout_sec)
            except FileNotFoundError:
                raise ImageError("CLI_UNAVAILABLE") from None
            except RuntimeError as exc:
                if AUTH_FAILURE.search(str(exc)):
                    raise ImageError("AUTH_REQUIRED") from None
                raise

        output = "downloads"
        if len(blocks) == 1 and blocks[0].media_ref:
            try:
                await download(
                    "+messages-resource-download",
                    "--type",
                    "mediaId",
                    "--resource-id",
                    blocks[0].media_ref,
                    "--message-id",
                    message_id,
                    "--open-conversation-id",
                    conversation_id,
                    "--output",
                    "./downloads/",
                )
                return downloaded_images(directory, output, max_bytes, limits=self.media)
            except (OSError, RuntimeError, ValueError) as exc:
                if isinstance(exc, ImageError) and exc.code in (
                    "TOO_LARGE",
                    "PIXEL_BOMB",
                    "AUTH_REQUIRED",
                    "CLI_UNAVAILABLE",
                ):
                    raise
                output = "downloads-fallback"
        await download(
            "+messages-mget",
            "--msg-ids",
            message_id,
            "--download-resources",
            "--output-dir",
            "./" + output,
            "--overwrite",
            "--no-reactions",
            "--no-threads",
        )
        return downloaded_images(directory, output, max_bytes, limits=self.media)

    async def sent_material_metadata(self, conversation, owner, start_ms, end_ms):
        if self.config.mode != "dws" or not self.config.enabled or not self.connected:
            raise ValueError("请先连接个人账号")
        result = await self._run(
            "message",
            "search-advanced",
            "--sender-ids",
            owner,
            "--conversation-ids",
            conversation,
            "--start",
            str(start_ms),
            "--end",
            str(end_ms),
            "--page-all",
            timeout=30,
        )
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("messages"), list)
            or result.get("hasMore")
        ):
            raise ValueError("历史结果不完整")
        # Keep only structured metadata. A staff ID, display name or body
        # cannot stand in for the sender's open ID or the original file name.
        metadata = []
        for row in result["messages"]:
            if not isinstance(row, dict):
                continue
            metadata.append(
                {
                    "senderOpenDingTalkId": row.get("senderOpenDingTalkId")
                    or row.get("sender_open_dingtalk_id"),
                    "conversationId": row.get("conversationId") or row.get("conversation_id"),
                    "messageId": row.get("messageId")
                    or row.get("message_id")
                    or row.get("openMessageId"),
                    "msgType": row.get("msgType") or row.get("message_type"),
                    "sentAtMs": row.get("sentAtMs") or row.get("createTime"),
                    **{
                        key: row[key]
                        for key in (
                            "fileName",
                            "docTitle",
                            "version",
                            "isTwinForge",
                            "isBot",
                            "recalled",
                            "deleted",
                        )
                        if key in row
                    },
                }
            )
        return metadata

    async def _calendar_events(self, start: str, end: str) -> list[dict] | None:
        # The CLI defaults to the primary calendar. Pin the profile across pages.
        command = self.command(
            "calendar", "event", "list", "--start", start, "--end", end, "--limit", "100"
        )
        env = self._cli_env()
        events = []
        cursor = []
        for _ in range(3):
            try:
                page = await run_cli_json([*command, *cursor, "--format", "json"], env, timeout=7)
            except json.JSONDecodeError as exc:
                # Some dws versions prepend warning lines to stdout.
                start_json = re.search(r"(?m)^[ \t]*\{", exc.doc)
                if not start_json or not start_json.start():
                    return None
                page = json.loads(exc.doc[start_json.start() :])
            if not isinstance(page, dict) or page.get("success") is not True or page.get("error"):
                return None
            result = page.get("result")
            if not isinstance(result, dict) or not isinstance(result.get("events"), list):
                return None
            if not all(isinstance(row, dict) for row in result["events"]):
                return None
            events.extend(result["events"])
            more, token = result.get("hasMore", False), result.get("nextCursor")
            if not isinstance(more, bool) or (more and token and not isinstance(token, str)):
                return None
            if not more or not token:
                break
            cursor = ["--cursor", token]
        return events

    async def list_calendar_events(self, start: datetime, end: datetime) -> list[dict] | None:
        """Coalesce simultaneous reads of the same window. Never cache partial results on failure."""
        if (
            self.config.mode != "dws"
            or not self.config.enabled
            or not self.config.location_calendar_lookup
        ):
            return None
        async with self._calendar_lock:
            cache = self._calendar_cache
            window = start.isoformat(), end.isoformat()
            key = (self.config.cli_profile, *window)
            if key in cache:
                return cache[key]
            try:
                events = await self._calendar_events(*window)
            except (OSError, RuntimeError, ValueError):
                return None
            if events is None or cache is not self._calendar_cache or key[0] != self.config.cli_profile:
                return None
            cache[key] = events
            asyncio.get_running_loop().call_later(CALENDAR_CACHE_SECONDS, cache.pop, key, None)
            return events

    async def list_emotions(self):
        if self.config.mode != "dws" or not self.config.enabled:
            return []
        result = await self._run("emotion", "list")
        rows = result if isinstance(result, list) else result.get("emotions", result.get("list", []))
        return [
            {"emotion_id": row["emotionId"], "media_id": row["mediaId"]}
            for row in rows
            if isinstance(row, dict) and row.get("emotionId") and row.get("mediaId")
        ]

    async def send_action(self, action):
        # dws v1.0.70. dws chat message recall / recall-by-bot exist, but
        # verified recall semantics are required before adding an undo action.
        if self.config.mode != "dws" or not self.config.enabled:
            return DeliveryReceipt(status="FAILED")
        event = action.event
        primary, secondary = action.resolve("dingtalk", self.workspace_id)
        if action.kind == "forward_message":
            # The MVP only reuses original files from this very conversation.
            args = [
                "message",
                "forward",
                "--src-conversation-id",
                event.conversation_id,
                "--message-id",
                primary,
                "--dest-conversation-id",
                event.conversation_id,
            ]
        elif (
            action.kind == "emotion"
            and event.conversation_type == "dm"
            and event.sender_open_id_verified
        ):
            args = [
                "emotion",
                "send",
                "--media-id",
                primary,
                "--emotion-id",
                secondary,
                "--open-dingtalk-id",
                event.sender_id,
            ]
        else:
            return DeliveryReceipt(status="FAILED")
        args.extend(["--uuid", action.idempotency_key])
        if any(not re.fullmatch(r"[a-zA-Z0-9_@+][a-zA-Z0-9_@+=.-]{0,255}", v) for v in args[3::2]):
            return DeliveryReceipt(status="FAILED")
        try:
            result = await self._run(*args)
        except (TimeoutError, RuntimeError, OSError, ValueError):
            return DeliveryReceipt(status="DELIVERY_UNKNOWN")
        if not isinstance(result, dict):
            return DeliveryReceipt(status="DELIVERY_UNKNOWN")
        status = str(result.get("deliveryStatus", "")).lower()
        remote = result.get("openMessageId") or result.get("messageId")
        return DeliveryReceipt(
            status="FAILED"
            if status == "failed"
            else "SENT"
            if status in ("delivered", "sent", "success")
            else "DELIVERY_UNKNOWN",
            remote_message_id=str(remote) if remote else None,
        )

    async def _send_choices(self, message, target):
        args = (
            "+messages-send",
            "--as",
            "user",
            *target,
            "--a2ui-messages",
            choice_payload(message.choices),
            "--card-summary",
            "请选择要发送的材料",
            "--yes",
        )
        try:
            result = await self._run(*args, "--idempotency-key", message.idempotency_key)
        except UnsupportedCardKey:
            # Some builds reject this flag locally. request-id only correlates the call.
            result = await self._run(*args, "--request-id", message.idempotency_key)
        if (
            not isinstance(result, dict)
            or result.get("error")
            or result.get("success", True) is not True
            or result.get("ok", True) is not True
            or result.get("outcome", "success") != "success"
        ):
            return None
        status = str(result.get("deliveryStatus", "")).strip().lower()
        # The A2UI shortcut can return only a created card instance, without --wait-delivery.
        if status in ("delivered", "sent", "success") or (
            "deliveryStatus" not in result and result.get("bizId")
        ):
            remote = result.get("openMessageId") or result.get("messageId")
            return DeliveryReceipt(status="SENT", remote_message_id=str(remote) if remote else None)
        return None

    async def send_reply(self, message):
        e = message.event
        if self.config.mode == "dws":
            target = (
                ("--chat-id", e.conversation_id)
                if e.conversation_type == "group"
                else ("--open-dingtalk-id", e.sender_id)
            )
            if message.choices:
                try:
                    if receipt := await self._send_choices(message, target):
                        logging.getLogger(__name__).info("DingTalk A2UI choice card sent")
                        return receipt
                except Exception:  # noqa: BLE001 - never log the provider response or card contents
                    logging.getLogger(__name__).warning("DingTalk A2UI send failed, using text")
            # A click's synthetic message ID is for deduplication only.
            args = (
                ("+messages-send", "--as", "user", *target, "--text")
                if e.action_context
                else ("+messages-reply", "--as", "user", "--message-id", e.message_id, "--content")
            )
            result = await self._run(
                *args,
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
            remote_id = result.get("openMessageId") or result.get("messageId")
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
                payload = res.json() if res.is_success else {}
                remote_id = payload.get("processQueryKey")
                sent = bool(remote_id) and not payload.get("invalidStaffIdList")
        return DeliveryReceipt(
            status="SENT" if sent else "DELIVERY_UNKNOWN",
            remote_message_id=str(remote_id or "") or None,
        )
