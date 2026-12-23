"""Static DingTalk A2UI choices. Only opaque, single-use IDs cross the card boundary."""

import json
from collections.abc import Sequence
from uuid import uuid4

from .base import ChoiceOption

CATALOG = "https://dingtalk.com/card/a2ui/catalogs/public/catalog.json"


def _clean(text: str, limit: int) -> str:
    value = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def choice_messages(options: Sequence[ChoiceOption], prompt: str) -> list[dict]:
    children = ["prompt"]
    components = [
        {"id": "root", "component": "Column", "align": "stretch", "children": children},
        {"id": "prompt", "component": "Text", "text": _clean(prompt, 100)},
    ]
    for option in options:
        button, label = f"button{option.index}", f"label{option.index}"
        children.append(button)
        title = _clean(option.title, 60) or "未命名材料"
        version = _clean(option.version, 32)
        event = {
            "name": "material_choice",
            "context": {"choiceIndex": option.index, "choice_id": option.id},
        }
        components.append(
            {"id": button, "component": "Button", "child": label, "action": {"event": event}}
        )
        text = f"《{title}》" + (f"（{version}）" if version else "")
        components.append({"id": label, "component": "Text", "text": text})
    surface = {
        "surfaceId": "materials-" + uuid4().hex[:12],
        "catalogId": CATALOG,
        "dataModel": {},
        "components": components,
    }
    return [{"version": "v1.0", "createSurface": surface}]


def choice_payload(options: Sequence[ChoiceOption]) -> str:
    # +messages-send takes an array of serialized messages.
    messages = choice_messages(options, "找到多份接近的材料，请点击选择")
    return json.dumps([json.dumps(m, ensure_ascii=False) for m in messages], ensure_ascii=False)
