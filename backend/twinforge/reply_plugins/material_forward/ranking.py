import re
from pathlib import Path

from twinforge.storage import now_ms
from twinforge.storage.fts import terms

from .intent import strip_kinds
from .retrieval import authorize


def normalized(text):
    return re.sub(r"[\W_]+", "", text.casefold())


def _overlap(topic, title):
    # Four adjacent characters or at least two thirds of the query's words/CJK bigrams.
    core, name = normalized(topic), normalized(title)
    if len(core) < 4:
        return False
    if any(name[i : i + 4] in core for i in range(len(name) - 3)):
        return True
    tokens = set(terms(topic, query=True))
    common = tokens.intersection(terms(title, query=True))
    return len(common) >= 2 and len(common) * 3 >= len(tokens) * 2


def score(intent, item):
    if not item.approval:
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
    query = strip_kinds(intent.topic)
    stem = re.sub(
        r"(?:最新版|正式版|演示版|v\d+(?:\.\d+)*)", "", Path(item.title).stem, flags=re.IGNORECASE
    )
    name = strip_kinds(stem)
    topic, title = normalized(query), normalized(name)
    if not topic or not title:
        return 0
    exact = topic == title
    contained = len(topic) >= 2 and topic in title
    if not exact and not contained and not _overlap(query, name):
        return 0
    # Only award type and provenance bonuses after matching the core topic.
    kind_match = bool(intent.material_type and intent.material_type.casefold() in item.title.casefold())
    recent = item.sent_at_ms >= now_ms() - 7 * 86_400_000
    value = 65 if exact else 62 if contained else 60
    value += 15 if official else 7 if recent else 0
    value += 5 * kind_match
    value += 10 * item.owner_sent + 10 * item.same_conversation
    value += 5 if item.kind == "doc_link" or item.same_conversation else 0
    # An exact, specific node match can reach the default threshold without
    # implying that this is the official or latest version.
    if (
        exact
        and len(topic) >= 4
        and item.is_search_document
        and (kind_match or intent.material_type.casefold() in ("", "链接", "下载地址", "link"))
    ):
        value = max(value, 85)
    needs_version = intent.version in ("最新", "最新版") and not official
    precise = exact or (contained and len(topic) >= 4 and official and kind_match)
    return min(100 if precise and not needs_version else 84, value)


def rank(ctx, intent, found):
    allowed = [a for item in found if (a := authorize(ctx, item))]
    unique = {}
    for item in allowed:
        # A node can surface via several sources. Never let an unapproved
        # occurrence hide an independently authorized one.
        key = (item.kind, item.target_id or item.source_hash)
        value = score(intent, item)
        if value and (key not in unique or unique[key][0] < value):
            unique[key] = (value, item)
    return sorted(unique.values(), key=lambda pair: -pair[0]), len(found) - len(allowed)
