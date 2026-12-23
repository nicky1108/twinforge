import base64
import hashlib
import hmac
import importlib.util
import json
import os
import secrets
import sys
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from twinforge.config import FeishuConfig

from .base import (
    ConnectorCapabilities,
    DeliveryReceipt,
    EventEnvelope,
    IMConnector,
    UnavailableHistory,
    fresh,
    timestamp,
    wire_message_attributes,
)
from .cli_manager import (
    AUTH_FAILURE,
    cli_subprocess_env,
    download_auth_failed,
    real_user_home,
    resolve_cli_binary,
    run_cli_json,
)
from .image_content import feishu_blocks
from .images import ImageError, downloaded_images, read_private

API = "https://open.feishu.cn/open-apis"


class FeishuConnector(IMConnector):
    def __init__(self, workspace_id="default", config=None, *, media=None):
        super().__init__(workspace_id, config or FeishuConfig())
        self.media = media

        self.set_cli_runtime()

    def set_cli_runtime(self, binary_path=None, env=None, identities=(), *, identity=None):
        self._binary_path = binary_path
        self._env = env
        self._cli_identities = tuple(identities)
        self._cli_identity = identity

    async def _run_cli(self, *args, cwd=None, timeout=15):
        exe = self._binary_path or resolve_cli_binary("lark-cli") or "lark-cli"
        as_args = ["--as", self._cli_identity] if self._cli_identity in ("bot", "user") else []
        return await run_cli_json(
            [exe, *args, *as_args, "--format", "json"],
            self._env or cli_subprocess_env(real_user_home()),
            timeout=timeout,
            cwd=cwd,
        )

    def capabilities(self):
        note = "飞书通道暂不支持已读回执。仅接受明确的已读信号，否则按本人回复接管。"
        if self.config.mode == "cli":
            return ConnectorCapabilities(
                takeover_detection_note=note,
                personal_identity="user" in self._cli_identities,
                bot_identity="bot" in self._cli_identities or not self._cli_identities,
                supports_unread_safe_history=True,
                supports_quote_reply=True,
                supports_media_download=True,
            )
        return ConnectorCapabilities(
            takeover_detection_note=note,
            supports_unread_safe_history=bool(self.config.get("owner_id")),
            supports_media_download=True,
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
        msg_type = m.get("message_type") or m.get("msg_type") or "text"
        blocks = feishu_blocks(raw, msg_type, m["message_id"], self.config.mode == "cli")
        text = " ".join(b.text for b in blocks)
        mentions = m.get("mentions") or []
        owner = self.config.get("owner_id")
        ids = {owner, self.config.get("bot_id")} - {""}
        at = any(i.get("id", {}).get("open_id") in ids for i in mentions)
        group = m.get("chat_type") == "group"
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
            sender_display_name=sender.get("name") or sender.get("sender_name") or "",
            is_from_owner=bool(owner and sid == owner),
            is_read=m.get("is_read") is True,
            **wire_message_attributes(msg_type, data, event, m),
            is_mention_owner=at,
            is_mention_all="@_all" in text,
            occurred_at_ms=timestamp(m.get("create_time") or header.get("create_time")),
            trust_zone=("internal_group" if group else "internal_dm")
            if self.config.internal
            else "external",
            blocks=blocks,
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
        msg_type = data.get("message_type") or data.get("msg_type") or "text"
        blocks = feishu_blocks(raw, msg_type, mid, True)
        text = " ".join(b.text for b in blocks)
        mentions = {open_id(m.get("id")) for m in data.get("mentions") or []}
        owner = self.config.get("owner_id")
        ids = {owner, self.config.get("bot_id")} - {""}
        group = data.get("chat_type") == "group"
        return EventEnvelope(
            platform="feishu",
            connector_id="feishu",
            workspace_id=self.workspace_id,
            event_id=data.get("event_id") or mid,
            message_id=mid,
            conversation_id=data["chat_id"],
            conversation_type="group" if group else "dm",
            sender_id=sid,
            sender_display_name=data.get("sender_name") or sender.get("name") or "",
            event_kind="message_recalled" if data.get("deleted") else "message_received",
            is_from_owner=bool(owner and sid == owner),
            is_read=data.get("is_read") is True,
            **wire_message_attributes(msg_type, data),
            is_mention_owner=bool(ids & mentions),
            is_mention_all="@_all" in text or "@_all" in mentions or "all" in mentions,
            blocks=blocks,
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

    async def history_for(self, events):
        event = events[-1]
        return await self.fetch_history(
            event.conversation_id,
            mark_as_read=False,
            conversation_type=event.conversation_type,
            trust_zone=event.trust_zone,
        )

    async def fetch_history(
        self, conv_id, limit=15, *, mark_as_read=False, conversation_type="dm", trust_zone=None
    ):
        await super().fetch_history(conv_id, limit, mark_as_read=mark_as_read)
        zone = trust_zone or (
            ("internal_group" if conversation_type == "group" else "internal_dm")
            if self.config.internal
            else "external"
        )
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
            except (OSError, RuntimeError, ValueError) as exc:
                return UnavailableHistory(exc)
            rows = result.get("data", result) if isinstance(result, dict) else result
            if isinstance(rows, dict):
                rows = rows.get("items") or rows.get("messages")
            if not isinstance(rows, list):
                return UnavailableHistory(ValueError())
            history = []
            for row in rows:
                if not isinstance(row, dict) or row.get("chat_id", conv_id) != conv_id:
                    continue
                try:
                    event = self.parse_cli({"chat_type": conversation_type, **row, "chat_id": conv_id})
                except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    continue
                if isinstance(event, EventEnvelope) and event.conversation_id == conv_id:
                    event.trust_zone = zone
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
                    conversation_type=conversation_type,
                    trust_zone=zone,
                    sender_id=item["sender"]["id"],
                    sender_display_name=item["sender"].get("name") or item.get("sender_name") or "",
                    message_id=item["message_id"],
                    event_id=item["message_id"],
                    is_from_owner=item["sender"]["id"] == owner,
                    **wire_message_attributes(item.get("message_type") or item.get("msg_type"), item),
                    blocks=feishu_blocks(
                        (item.get("body") or {}).get("content") or item.get("content") or "",
                        item.get("message_type") or item.get("msg_type") or "text",
                        item["message_id"],
                        False,
                    ),
                    event_kind="message_recalled" if item.get("deleted") else "message_received",
                    occurred_at_ms=timestamp(item["create_time"]),
                )
                for item in items
                if item.get("chat_id", conv_id) == conv_id
            ]

    async def _cli_download(self, *args, directory, timeout):
        try:
            result = await self._run_cli("im", *args, cwd=directory, timeout=timeout)
        except FileNotFoundError:
            raise ImageError("CLI_UNAVAILABLE") from None
        except RuntimeError as exc:
            if AUTH_FAILURE.search(str(exc)):
                raise ImageError("AUTH_REQUIRED") from None
            raise ImageError("DOWNLOAD_FAILED") from None
        if isinstance(result, dict):
            if download_auth_failed(result):
                raise ImageError("AUTH_REQUIRED")
            if (
                result.get("error")
                or result.get("code") not in (None, 0, "0")
                or result.get("success") is False
            ):
                raise ImageError("DOWNLOAD_FAILED")
            return result.get("data") or result
        return {}

    async def _download_openapi(self, message_id, block, directory, max_bytes, timeout):
        if not block.media_ref:
            raise ImageError("DOWNLOAD_FAILED")
        uri = (
            API
            + "/im/v1/messages/"
            + quote(message_id, safe="")
            + "/resources/"
            + quote(block.media_ref, safe="")
        )
        target = directory / (secrets.token_hex(8) + (".opus" if block.kind == "voice" else ".img"))
        async with (
            httpx.AsyncClient(timeout=timeout) as client,
            client.stream(
                "GET",
                uri,
                headers=await self._auth(client),
                params={"type": "file" if block.kind == "voice" else "image"},
            ) as res,
        ):
            if res.status_code in (401, 403):
                raise ImageError("AUTH_REQUIRED")
            res.raise_for_status()
            with os.fdopen(
                os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
            ) as handle:
                async for chunk in res.aiter_bytes():
                    if handle.tell() + len(chunk) > max_bytes:
                        raise ImageError("TOO_LARGE")
                    handle.write(chunk)
        return target

    async def download_media(self, event, block, directory, *, max_bytes=8 * 1024 * 1024):
        if self.config.mode != "cli":
            return await self._download_openapi(event.message_id, block, directory, max_bytes, 10)
        if block.kind == "image":
            paths = await self.download_message_images(
                event.message_id, event.conversation_id, [block], directory, max_bytes=max_bytes
            )
            return paths[0]
        await self._cli_download(
            "+messages-resources-download",
            "--message-id",
            event.message_id,
            "--file-key",
            block.media_ref,
            "--type",
            "file",
            "--output",
            "./input.opus",
            directory=directory,
            timeout=15,
        )
        return directory / "input.opus"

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
        paths = []
        if self.config.mode != "cli":
            for block in blocks:
                try:
                    paths.append(
                        await self._download_openapi(
                            message_id, block, directory, max_bytes, timeout_sec
                        )
                    )
                except ImageError as error:
                    paths.append(error)
                except PermissionError:
                    paths.append(ImageError("AUTH_REQUIRED"))
                except httpx.TimeoutException:
                    paths.append(ImageError("TIMEOUT"))
                except (OSError, httpx.HTTPError, KeyError, ValueError):
                    paths.append(ImageError("DOWNLOAD_FAILED"))
            return paths

        if all(b.media_ref for b in blocks):
            (directory / "downloads").mkdir(mode=0o700)
            for i, block in enumerate(blocks):
                output = f"./downloads/img-{i}.bin"
                try:
                    data = await self._cli_download(
                        "+messages-resources-download",
                        "--message-id",
                        message_id,
                        "--file-key",
                        block.media_ref,
                        "--type",
                        "image",
                        "--output",
                        output,
                        directory=directory,
                        timeout=timeout_sec,
                    )
                    saved = data.get("saved_path") if isinstance(data, dict) else None
                    found = downloaded_images(
                        directory,
                        "downloads",
                        max_bytes,
                        saved=saved or output,
                        limits=self.media,
                        exclude=paths,
                    )
                    paths.append(found[0])
                except (ValueError, RuntimeError, OSError) as exc:
                    if isinstance(exc, ImageError) and exc.code in ("AUTH_REQUIRED", "CLI_UNAVAILABLE"):
                        raise
                    paths.append(ImageError("DOWNLOAD_FAILED"))
            if not any(isinstance(p, ImageError) for p in paths):
                return paths
        try:
            await self._cli_download(
                "+messages-mget",
                "--message-ids",
                message_id,
                "--download-resources",
                directory=directory,
                timeout=timeout_sec,
            )
            recovered = downloaded_images(directory, "lark-im-resources", max_bytes, limits=self.media)
            if paths:
                # Keep direct successes at their original indices even when mget returns a subset.
                def fingerprint(path):
                    return hashlib.sha256(read_private(path, directory, max_bytes)).digest()

                known = {fingerprint(p) for p in paths if not isinstance(p, ImageError)}
                missing = iter(p for p in recovered if fingerprint(p) not in known)
                return [next(missing, p) if isinstance(p, ImageError) else p for p in paths]
            return recovered
        except (OSError, RuntimeError, ValueError):
            if paths and any(not isinstance(p, ImageError) for p in paths):
                return paths
            raise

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
                remote_id = result.get("message_id") or (
                    data.get("message_id") if isinstance(data, dict) else None
                )
                if code in (0, "0") or remote_id:
                    return DeliveryReceipt(
                        status="SENT", remote_message_id=str(remote_id or "") or None
                    )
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
            payload = res.json() if res.is_success else {}
            data = payload.get("data") or {}
            remote_id = data.get("message_id") if isinstance(data, dict) else None
            return DeliveryReceipt(
                status="SENT" if payload.get("code") == 0 else "DELIVERY_UNKNOWN",
                remote_message_id=str(remote_id or "") or None,
            )
