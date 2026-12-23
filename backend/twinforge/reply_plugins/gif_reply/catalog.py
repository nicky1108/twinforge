"""Private per-account catalog. Raw platform references are write-only in the console."""

import json
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, TypeAdapter, field_validator

from twinforge.config import Config, Slug, atomic_write
from twinforge.privacy import redact

from ..policy import Reference

Label = Annotated[str, Field(min_length=1, max_length=48, pattern=r"^[\w .-]+$")]


class Emotion(Config):
    id: Slug = Field(default_factory=lambda: uuid4().hex)
    name: Label
    tags: list[Label] = Field(default_factory=list, max_length=16)
    emotion: Label = "positive"
    scenes: list[Literal["casual_chat", "celebration", "thanks"]] = Field(
        default_factory=lambda: ["casual_chat"]
    )
    relation_tiers: list[Literal["familiar_peer", "internal_general"]] = Field(
        default_factory=lambda: ["familiar_peer"]
    )
    intensity: int = Field(2, ge=1, le=5)
    weight: float = Field(1, gt=0, le=100)
    enabled: bool = False
    reviewed: bool = False
    media_id: Reference | None = Field(None, repr=False)
    emotion_id: Reference | None = Field(None, repr=False)

    @field_validator("name", "emotion", "media_id", "emotion_id", "id")
    @classmethod
    def clean(cls, value):
        if value and (not value.strip() or redact(value) != value):
            raise ValueError("请使用安全的表情元数据")
        return value

    @property
    def usage_key(self):
        return self.emotion_id

    def public(self):
        return {
            **self.model_dump(exclude={"media_id", "emotion_id"}),
            "bound": bool(self.media_id and self.emotion_id),
        }


class EmotionCatalog:
    def __init__(self, folder, account):
        self.path = folder / "reply_emotions.json"
        self.account = account or "unbound"

    def _read(self):
        if not self.path.exists():
            return {}
        if self.path.is_symlink() or self.path.stat().st_size > 4_000_000:
            raise ValueError("表情库不可用")
        return TypeAdapter(dict[str, dict[str, dict]]).validate_json(self.path.read_bytes())

    def list(self):
        return [Emotion.model_validate(item) for item in self._read().get(self.account, {}).values()]

    def save(self, changes, uid=None):
        data = self._read()
        rows = data.setdefault(self.account, {})
        if uid is not None and uid not in rows:
            raise ValueError("表情不存在")
        previous = rows.get(uid, {})
        if uid and any(
            k in changes and changes[k] != previous.get(k) for k in ("media_id", "emotion_id")
        ):
            # A new binding cannot inherit review of the old asset.
            changes = {"reviewed": False, **changes}
        item = Emotion.model_validate({**previous, **changes, **({"id": uid} if uid else {})})
        if uid is None and (item.id in rows or len(rows) >= 500):
            raise ValueError("表情已存在或表情库已满")
        if (item.emotion_id or item.media_id) and (
            self.account == "unbound" or not (item.emotion_id and item.media_id)
        ):
            raise ValueError("请先绑定账号，并同时填写两个收藏标识")
        rows[item.id] = item.model_dump()
        atomic_write(self.path, json.dumps(data, ensure_ascii=False))
        return item

    def delete(self, uid):
        data = self._read()
        if not data.get(self.account, {}).pop(uid, None):
            raise ValueError("表情不存在")
        atomic_write(self.path, json.dumps(data, ensure_ascii=False))
