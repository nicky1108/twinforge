import re
from pathlib import Path

from twinforge.storage import now_ms

from .retrieval import authorize


def normalized(text):
    return re.sub(r"[\W_]+", "", text.casefold())


def score(intent, item):
    topic = normalized(intent.topic)
    title = normalized(
        re.sub(
            r"(?:最新版|正式版|演示版|v\d+(?:\.\d+)*)", "", Path(item.title).stem, flags=re.IGNORECASE
        )
    )
    if not topic or not title or not item.approval:
        return 0
    if intent.delivery_preference and intent.delivery_preference != item.kind:
        return 0
    if (
        intent.format
        and intent.format != (item.extension or Path(item.title).suffix.lstrip(".")).lower()
    ):
        return 0
    official = item.approval.official
    if intent.version in ("正式", "正式版") and not official:
        return 0
    if (
        intent.version
        and intent.version not in ("正式", "正式版", "最新", "最新版")
        and intent.version.casefold() != item.version.casefold()
    ):
        return 0
    exact = topic == title
    if not exact and (len(topic) < 2 or topic not in title):
        return 0
    # Exact title, compatible type/version, authority/freshness, sent before,
    # same conversation and matching delivery scene. Partial names need review.
    recent = item.sent_at_ms >= now_ms() - 7 * 86_400_000
    value = (45 if exact else 28) + 20 + (15 if official else 7 if recent else 0)
    value += 10 * item.owner_sent + 10 * item.same_conversation
    value += 5 if item.kind == "doc_link" or item.same_conversation else 0
    needs_version = intent.version in ("最新", "最新版") and not official
    return min(100 if exact and not needs_version else 84, value)


def rank(ctx, intent, found):
    allowed = [a for item in found if (a := authorize(ctx, item))]
    unique = {}
    for item in allowed:
        key = (item.kind, item.target_id, item.version)
        value = score(intent, item)
        if key not in unique or unique[key][0] < value:
            unique[key] = (value, item)
    return sorted(unique.values(), key=lambda pair: -pair[0]), len(found) - len(allowed)
