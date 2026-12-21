import base64
import hashlib
import hmac
import importlib.util
import json
import os
import sys
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from twinforge.config import FeishuConfig

from .base import (
    ConnectorCapabilities,
    ContentBlock,
    DeliveryReceipt,
    EventEnvelope,
    IMConnector,
    fresh,
    timestamp,
)
from .cli_manager import cli_subprocess_env, real_user_home, resolve_cli_binary, run_cli_json

API = "https://open.feishu.cn/open-apis"


class FeishuConnector(IMConnector):
    def __init__(self, workspace_id="default", config=None):
        super().__init__(workspace_id, config or FeishuConfig())

        self.set_cli_runtime()

    def set_cli_runtime(self, binary_path=None, env=None, identities=(), *, identity=None):
        self._binary_path = binary_path
        self._env = env
        self._cli_identities = tuple(identities)
        self._cli_identity = identity

    async def _run_cli(self, *args, cwd=None):
        exe = self._binary_path or resolve_cli_binary("lark-cli") or "lark-cli"
        as_args = ["--as", self._cli_identity] if self._cli_identity in ("bot", "user") else []
        return await run_cli_json(
            [exe, *args, *as_args, "--format", "json"],
            self._env or cli_subprocess_env(real_user_home()),
            timeout=15,
            cwd=cwd,
        )

    def capabilities(self):
        if self.config.mode == "cli":
            return ConnectorCapabilities(
                personal_identity="user" in self._cli_identities,
                bot_identity="bot" in self._cli_identities or not self._cli_identities,
                supports_unread_safe_history=True,
                supports_quote_reply=True,
                supports_media_download=False,
            )
        return ConnectorCapabilities(
            supports_unread_safe_history=bool(self.config.get("owner_id")), supports_media_download=True
        )

    def verify_signature(self, headers, body):
        ts = headers.get("x-lark-request-timestamp", "")
        nonce = headers.get("x-lark-request-nonce", "")
        key = self.config.get("signing_secret")
        if not key or not nonce or not fresh(ts):
            return False
        expected = hashlib.sha256((ts + nonce + key).encode() + body).hexdigest()
        return hmac.compare_digest(expected.encode(), headers.get("x-lark-signature", "").encode())

    def webhook(self, headers, body):
        data = json.loads(body)
        key = self.config.get("signing_secret")
        if self.config.signing_secret_ref and not key:
            raise PermissionError
        if "encrypt" in data:
            if not key:
                raise PermissionError
            raw = base64.b64decode(data["encrypt"], validate=True)
            aes = Cipher(
                algorithms.AES(hashlib.sha256(key.encode()).digest()), modes.CBC(raw[:16])
            ).decryptor()
            unpad = padding.PKCS7(128).unpadder()
            data = json.loads(unpad.update(aes.update(raw[16:]) + aes.finalize()) + unpad.finalize())
        challenge = data.get("type") == "url_verification"
        ref = self.config.verification_token_ref
        token = self.config.get("verification_token")
        given = data.get("header", {}).get("token", data.get("token", ""))
        if ref and (not token or not hmac.compare_digest(token.encode(), str(given).encode())):
            raise PermissionError
        needs_signature = (key and not (challenge and token)) or not token
        if needs_signature and not self.verify_signature(headers, body):
            raise PermissionError
        return self.parse(data)

    def parse(self, data):
        if data.get("type") == "url_verification":
            return {"challenge": data["challenge"]}
        header = data["header"]
        kind = header["event_type"]
        if kind not in ("im.message.receive_v1", "im.message.recalled_v1"):
            return None
        recall = kind.endswith("recalled_v1")
        event = data["event"]
        m = event if recall else event["message"]
        sender = event.get("sender", {})
        sid = sender.get("sender_id", {}).get("open_id") or ("operator" if recall else "")
        raw = m.get("content") or {}
        content = json.loads(raw) if isinstance(raw, str) else raw
        text = content.get("text", "")
        mentions = m.get("mentions") or []
        ids = {self.config.get("owner_id"), self.config.get("bot_id")} - {""}
        at = any(i.get("id", {}).get("open_id") in ids for i in mentions)
        group = m.get("chat_type") == "group"
        block_type = {"text": "text", "image": "image", "audio": "voice"}.get(
            m.get("message_type"), "unsupported"
        )
        media_key = content.get("image_key") if block_type == "image" else content.get("file_key")
        return EventEnvelope(
            platform="feishu",
            connector_id="feishu",
            workspace_id=self.workspace_id,
            event_kind="message_recalled" if recall else "message_received",
            event_id=header["event_id"],
            conversation_id=m["chat_id"],
            conversation_type="group" if group else "dm",
            message_id=m["message_id"],
            sender_id=sid,
            is_from_owner=sid == self.config.get("owner_id"),
            is_bot=sender.get("sender_type") in ("app", "bot"),
            is_mention_owner=at,
            is_mention_all="@_all" in text,
            occurred_at_ms=timestamp(m.get("create_time") or header.get("create_time")),
            trust_zone=("internal_group" if group else "internal_dm")
            if self.config.internal
            else "external",
            blocks=[ContentBlock(kind=block_type, text=text, media_ref=media_key)],
        )

    def parse_cli(self, line):
        data = json.loads(line) if isinstance(line, (str, bytes)) else line
        if "header" in data and "event" in data:
            return self.parse(data)

        def open_id(value):
            return value.get("open_id", "") if isinstance(value, dict) else value

        sender = data.get("sender") or {}
        if isinstance(sender, str):
            sender = {"id": sender}
        sid = open_id(data.get("sender_id") or sender.get("id") or sender.get("sender_id"))
        mid = data.get("message_id") or data.get("id")
        raw = data.get("content") or (data.get("body") or {}).get("content") or ""
        if isinstance(raw, str) and raw.lstrip().startswith("{"):
            try:
                raw = json.loads(raw)
            except ValueError:
                pass
        text = raw.get("text", "") if isinstance(raw, dict) else str(raw)
        mentions = {open_id(m.get("id")) for m in data.get("mentions") or []}
        owner = self.config.get("owner_id")
        ids = {owner, self.config.get("bot_id")} - {""}
        group = data.get("chat_type") == "group"
        kind = {"text": "text", "post": "text", "image": "image", "audio": "voice"}.get(
            data.get("message_type") or data.get("msg_type") or "text", "unsupported"
        )
        return EventEnvelope(
            platform="feishu",
            connector_id="feishu",
            workspace_id=self.workspace_id,
            event_id=data.get("event_id") or mid,
            message_id=mid,
            conversation_id=data["chat_id"],
            conversation_type="group" if group else "dm",
            sender_id=sid,
            event_kind="message_recalled" if data.get("deleted") else "message_received",
            is_from_owner=sid == owner,
            is_bot=(data.get("sender_type") or sender.get("sender_type")) in ("app", "bot"),
            is_mention_owner=bool(ids & mentions),
            is_mention_all="@_all" in text or "@_all" in mentions or "all" in mentions,
            blocks=[ContentBlock(kind=kind, text=text)],
            occurred_at_ms=timestamp(data.get("create_time"), data.get("timestamp")),
            trust_zone=("internal_group" if group else "internal_dm")
            if self.config.internal
            else "external",
        )

    def subscribe(self, on_event):
        super().subscribe(on_event)
        if not self.config.enabled or self.config.mode == "cli":
            return
        if self.config.mode == "ws":
            app, secret = self.config.get("app_id"), self.config.get("app_secret")
            if app and secret and importlib.util.find_spec("lark_oapi"):
                self.watch(
                    [sys.executable, "-m", "twinforge.connectors.feishu_ws"],
                    self.parse,
                    {"PATH": os.environ["PATH"], "APP_ID": app, "APP_SECRET": secret},
                )
        else:
            self.connected = bool(
                self.config.get("verification_token") or self.config.get("signing_secret")
            )

    async def _auth(self, client):
        token = self.config.get("access_token")
        if not token:
            app, secret = self.config.get("app_id"), self.config.get("app_secret")
            if not app or not secret:
                raise PermissionError
            res = await client.post(
                API + "/auth/v3/tenant_access_token/internal",
                json={"app_id": app, "app_secret": secret},
            )
            token = res.json()["tenant_access_token"]
        return {"Authorization": "Bearer " + token}

    async def fetch_history(self, conv_id, limit=15, *, mark_as_read=False):
        await super().fetch_history(conv_id, limit, mark_as_read=mark_as_read)
        owner = self.config.get("owner_id")
        if self.config.mode == "cli":
            try:
                result = await self._run_cli(
                    "im",
                    "+chat-messages-list",
                    "--chat-id",
                    conv_id,
                    "--order",
                    "desc",
                    "--page-size",
                    str(limit),
                )
            except (OSError, RuntimeError, ValueError):
                return []
            rows = result.get("data", result) if isinstance(result, dict) else result
            if isinstance(rows, dict):
                rows = rows.get("items") or rows.get("messages")
            if not isinstance(rows, list):
                return []
            history = []
            for row in rows:
                if not isinstance(row, dict) or row.get("chat_id", conv_id) != conv_id:
                    continue
                try:
                    event = self.parse_cli({**row, "chat_id": conv_id})
                except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    continue
                if isinstance(event, EventEnvelope) and event.conversation_id == conv_id:
                    history.append(event)
            return history
        if not owner:
            return []
        async with httpx.AsyncClient(timeout=6) as client:
            res = await client.get(
                API + "/im/v1/messages",
                headers=await self._auth(client),
                params={
                    "container_id_type": "chat",
                    "container_id": conv_id,
                    "sort_type": "ByCreateTimeDesc",
                    "page_size": limit,
                },
            )
            items = res.json()["data"].get("items") or []
            return [
                EventEnvelope(
                    platform="feishu",
                    connector_id="feishu",
                    workspace_id=self.workspace_id,
                    conversation_id=conv_id,
                    sender_id=item["sender"]["id"],
                    message_id=item["message_id"],
                    event_id=item["message_id"],
                    is_from_owner=item["sender"]["id"] == owner,
                    event_kind="message_recalled" if item.get("deleted") else "message_received",
                    occurred_at_ms=timestamp(item["create_time"]),
                )
                for item in items
            ]

    async def download_media(self, event, block, directory):
        if self.config.mode == "cli":
            raise ValueError("飞书 CLI 不支持下载媒体")
        uri = (
            API
            + "/im/v1/messages/"
            + quote(event.message_id, safe="")
            + "/resources/"
            + quote(block.media_ref, safe="")
        )
        target = directory / ("input.opus" if block.kind == "voice" else "input.img")
        async with (
            httpx.AsyncClient(timeout=10) as client,
            client.stream(
                "GET",
                uri,
                headers=await self._auth(client),
                params={"type": "file" if block.kind == "voice" else "image"},
            ) as res,
        ):
            res.raise_for_status()
            with target.open("xb") as handle:
                async for chunk in res.aiter_bytes():
                    if handle.tell() + len(chunk) > 8 * 1024 * 1024:
                        raise ValueError("媒体过大")
                    handle.write(chunk)
        return target

    async def send_reply(self, message):
        if self.config.mode == "cli":
            event = message.event
            target = (
                ["+messages-reply", "--message-id", event.message_id]
                if event.message_id
                else ["+messages-send", "--chat-id", event.conversation_id]
            )
            try:
                result = await self._run_cli(
                    "im",
                    *target,
                    "--text",
                    message.text,
                    "--idempotency-key",
                    message.idempotency_key[:50],
                )
            except (TimeoutError, ValueError):
                return DeliveryReceipt(status="DELIVERY_UNKNOWN")
            except (RuntimeError, OSError):
                return DeliveryReceipt(status="FAILED")
            if isinstance(result, dict):
                code = result.get("code")
                data = result.get("data") or {}
                if result.get("error") or result.get("success") is False or code not in (0, "0", None):
                    return DeliveryReceipt(status="FAILED")
                if (
                    code in (0, "0")
                    or result.get("message_id")
                    or (isinstance(data, dict) and data.get("message_id"))
                ):
                    return DeliveryReceipt(status="SENT")
            return DeliveryReceipt(status="DELIVERY_UNKNOWN")

        async with httpx.AsyncClient(timeout=10) as client:
            res = await client.post(
                API + "/im/v1/messages/" + quote(message.event.message_id, safe="") + "/reply",
                headers=await self._auth(client),
                json={
                    "msg_type": "text",
                    "content": json.dumps({"text": message.text}),
                    "uuid": message.idempotency_key[:48],
                },
            )
            sent = res.is_success and res.json().get("code") == 0
            return DeliveryReceipt(status="SENT" if sent else "DELIVERY_UNKNOWN")
