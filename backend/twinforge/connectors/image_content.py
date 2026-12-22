"""Extract platform references and captions. Never dereference a rendered link."""

import json
import re

from .base import AttachmentMeta, ContentBlock

_IMAGE = {"image", "img", "picture", "photo"}
_RICH = {"richtext", "rich_text", "mixed"}
_NON_IMAGE = {
    "file",
    "audio",
    "voice",
    "video",
    "short_video",
    "card",
    "interactivecard",
    "actioncard",
    "link",
    "oa",
}
_DING_TAG = re.compile(
    r"!\[[^\]\n]{0,120}\]\(([^)\s]{0,512})\)|\[(?:图片消息|图片|image|photo|picture)\]|<img\b[^>]{0,512}>",
    re.IGNORECASE,
)
_LARK_TAG = re.compile(
    r"!\[[^\]\n]{0,120}\]\((img_[a-zA-Z0-9_-]{1,128})\)|(?<!!)\[(?:图片消息|图片|image)\]",
    re.IGNORECASE,
)
_MEDIA_REF = re.compile(r"[a-zA-Z0-9@$+_=][a-zA-Z0-9@$+_=.:-]{0,511}")
# At most eight images can be loaded. Bound the number of extra audit entries for hostile inputs.
_MAX_MARKERS = 64


def _parse_json(raw):
    if isinstance(raw, str) and raw.lstrip().startswith("{"):
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            pass
    return raw


def _ref(value):
    if isinstance(value, str) and _MEDIA_REF.fullmatch(value) and ".." not in value:
        return value


def _image(typ, key, mid, source, origin="body"):
    ref_type = {
        "dws_resource": "mediaId",
        "lark_resource": "file_key",
        "feishu_openapi": "file_key",
    }.get(source, "message_mget")
    meta = AttachmentMeta(
        message_id=mid, source=source, ref_type=ref_type, media_ref=key, origin=origin
    )
    if source == "unknown":
        meta.status, meta.error_code = "failed", "DOWNLOAD_UNSUPPORTED"
    return ContentBlock(kind="image", raw_type=typ, media_ref=key, attachment=meta)


def ding_blocks(data, mid, dws, origin="body"):
    typ = (
        str(data.get("msgtype") or data.get("message_type") or data.get("msgType") or "text")
        .strip()
        .lower()
    )
    raw = _parse_json(data.get("richText") or data.get("text") or data.get("content") or "")
    if isinstance(data.get("content"), dict) and data["content"].get("richText"):
        raw = data["content"]
    ref = _ref(data.get("mediaId") or data.get("media_id"))
    if typ in ("voice", "audio"):
        key = ref or (raw.get("mediaId") if isinstance(raw, dict) else None)
        if key and dws:
            return [ContentBlock(kind="voice", media_ref=key, raw_type=typ)]
    if typ not in _IMAGE | _RICH | {"text", "1", "markdown"}:
        return [ContentBlock(kind="unsupported", raw_type=typ)]
    refs = []
    resource_keys = []
    texts = []

    def add(key):
        if len(refs) < _MAX_MARKERS and (not key or key not in refs):
            refs.append(key)

    def replace(match):
        target = match[1] or ""
        add(_ref(target) if target.startswith(("@", "$")) else None)
        return ""

    def walk(value, image=False, depth=0):
        if depth > 20:
            return
        if isinstance(value, str):
            texts.append(_DING_TAG.sub(replace, value))
        elif isinstance(value, list):
            for part in value:
                walk(part, image, depth + 1)
        elif isinstance(value, dict):
            kind = str(
                value.get("type") or value.get("msgtype") or value.get("resourceType") or ""
            ).lower()
            if kind in _NON_IMAGE:
                return
            image = image or kind in _IMAGE
            key = _ref(
                value.get("media_id") or value.get("mediaId") or (image and value.get("resourceId"))
            )
            before = len(refs)
            for field, child in value.items():
                if field == "resourceRefs":
                    # Metadata may describe the same pictures already rendered as markers.
                    start = len(refs)
                    walk(child, image, depth + 1)
                    resource_keys.extend(refs[start:])
                    del refs[start:]
                elif (
                    field
                    in (
                        "text",
                        "content",
                        "title",
                        "caption",
                        "richText",
                        "rich_text",
                        "children",
                    )
                    or field in _IMAGE
                ):
                    walk(child, image or field in _IMAGE, depth + 1)
                elif isinstance(child, (dict, list)) and field.lower() not in _NON_IMAGE:
                    walk(child, image, depth + 1)
            if key and len(refs) > before and refs[before] is None:
                refs[before] = key
            elif key or (
                before == len(refs)
                and (image or value.get("downloadCode") or value.get("pictureDownloadCode"))
            ):
                add(key)

    walk(raw, typ in _IMAGE and isinstance(raw, dict))
    if data.get("resourceRefs"):
        walk({"resourceRefs": data["resourceRefs"]})
    for key in resource_keys:
        if key and key in refs:
            continue
        if key and None in refs:
            refs[refs.index(None)] = key
        elif key or not refs:
            add(key)
    if ref and refs and refs[0] is None:
        refs[0] = ref
    elif ref or (typ in _IMAGE and not refs):
        add(ref)
    caption = "".join(texts).strip()
    if (
        not refs
        and typ not in _RICH
        and not data.get("richText")
        and not (isinstance(raw, dict) and "richText" in raw)
    ):
        value = data.get("text") or data.get("content") or ""
        if isinstance(value, dict):
            value = value.get("content") or value.get("text", "")
        caption = str(value).strip()
    blocks = [ContentBlock(text=caption, raw_type=typ)] if caption or not refs else []
    images = [
        _image(typ, key, mid, ("dws_resource" if key else "dws_mget") if dws else "unknown", origin)
        for key in refs
    ]
    return images + blocks if typ in _IMAGE else blocks + images


def feishu_blocks(raw, typ, mid, cli):
    typ = str(typ).strip().lower()
    raw = _parse_json(raw)
    obj = raw if isinstance(raw, dict) else {}
    text = obj.get("text", "") if obj else raw if isinstance(raw, str) else ""
    if typ == "audio":
        return [
            ContentBlock(kind="voice", media_ref=_ref(obj.get("file_key")), text=text if obj else "")
        ]
    if typ not in ("text", "image", "post"):
        return [ContentBlock(kind="unsupported", raw_type=typ)]

    keys = []

    def add(key):
        if len(keys) < _MAX_MARKERS and (not key or key not in keys):
            keys.append(key)

    def replace(match):
        if not match[1] and typ == "text":
            return match[0]
        add(match[1])
        return ""

    def rendered(value):
        return _LARK_TAG.sub(replace, value) if isinstance(value, str) else ""

    if typ == "post" and obj and "text" not in obj:
        post = obj.get("post", obj)
        if not isinstance(post, dict):
            return [ContentBlock(kind="unsupported", raw_type=typ)]
        if "content" not in post and "title" not in post:
            post = post.get("zh_cn") or next((v for v in post.values() if isinstance(v, dict)), {})
        if not isinstance(post, dict):
            return [ContentBlock(kind="unsupported", raw_type=typ)]
        lines = [rendered(post.get("title"))]
        for row in post.get("content") or []:
            parts = []
            for node in row if isinstance(row, list) else [row]:
                if not isinstance(node, dict):
                    continue
                tag = node.get("tag")
                if tag == "img":
                    add(_ref(node.get("image_key") or node.get("file_key")))
                elif tag == "at" and node.get("user_id") in ("all", "@_all"):
                    parts.append("@_all")
                elif tag in ("text", "a", "at"):
                    parts.append(
                        rendered(node.get("text") or node.get("user_name") or node.get("href"))
                    )
            lines.append("".join(parts))
        text = "\n".join(lines).strip()
    else:
        text = rendered(text)
    if typ == "image":
        key = _ref(obj.get("image_key") or obj.get("file_key"))
        if not keys and re.fullmatch(r"img_[a-zA-Z0-9_-]{1,128}", text):
            key, text = text, ""
        if key and keys and keys[0] is None:
            keys[0] = key
        elif key or not keys:
            add(key)
    blocks = [ContentBlock(text=text.strip() if keys else text)] if text.strip() or not keys else []
    for key in keys:
        source = ("lark_resource" if key else "lark_mget") if cli else "feishu_openapi"
        blocks.append(_image(typ, key, mid, source))
    return blocks
