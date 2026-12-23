"""Build separate evidence and style projections for a single IM turn."""

import json
import re
from collections import Counter

from twinforge.privacy import redact, scopes
from twinforge.storage.fts import reply_matches

from .sections import sections
from .style import sanitize_style_text
from .workbench import relation_label

_PEOPLE = ("person", "people", "owner")
_FACTS = ("职位", "职责", "摘要", "要点", "背景信息", "与主人的往来事实", "历史约定")
_STYLE = (
    "称呼",
    "称呼/语气",
    "语气偏好",
    "表达风格",
    "常用表达",
    "句长偏好",
    "标点与表情",
    "关系亲疏",
    "沟通忌讳",
)
_PEERS = ("同事", "朋友", "下级", "同一部门", "同一项目", "合作")
_TONE = {
    "familiar_peer": "熟悉同事/熟人。用自然日常口吻，极简直接，不默认用「您」「您好」，单句能说完不展开，不写客套收尾。",
    "superior": "上级。尊重得体、先说结论、简洁不卑不亢，避免油腻客套。",
    "external_client": (
        "外部联系人/客户。按本人的说话风格回复，专业、简洁、直接，不透露内部信息。"
        "不默认用「您」「您好」，避免过度客气和客服腔。"
    ),
    "internal_general": "内部协同。自然简洁直接，不默认用「您」「您好」。",
}
_EDGE_ORDER = """ORDER BY CASE verification WHEN 'user_confirmed' THEN 1 WHEN 'org_backed' THEN 2
                   WHEN 'chat_backed' THEN 3 ELSE 4 END, as_of DESC"""


def _resolve_person(db, sender_name, sender_id, zone):
    name = sender_name.strip()
    normalized = re.sub(
        r"(?:\s*[（(【\[][^）)】\]]*[）)】\]])+$", "", name.split("-")[0].strip()
    ).strip()
    for method, value in (("exact", name), ("normalized", normalized), ("sender_id", sender_id)):
        if not value or (method == "normalized" and value == name):
            continue
        clause = "EXISTS (SELECT 1 FROM json_each(aliases_json) WHERE value=?)"
        params = [value]
        if method != "sender_id":
            clause += " OR name=? OR id=?"
            params.extend([value, value])
        rows = db.execute(
            f"""SELECT id,name,type,aliases_json,body FROM entities
                WHERE type IN ('person','people','owner') AND scope IN (?,?,?) AND ({clause}) LIMIT 2""",
            (*scopes(zone), *params),
        ).fetchall()
        if rows:
            return (rows[0], method) if len(rows) == 1 else (None, "unmatched")
    return None, "unmatched"


def _relation(db, owner, person, allowed):
    edges = db.execute(
        """SELECT r.* FROM relationships r JOIN entities e ON e.id=?
           WHERE e.scope IN (?,?,?) AND ((subject_id=? AND object_id=?)
           OR (subject_id=? AND object_id=?)) """
        + _EDGE_ORDER,
        (owner, *allowed, owner, person, person, owner),
    ).fetchall()
    label = relation_label(edges, owner)
    if label == "协同方":
        return next((e["predicate"] for e in edges if e["predicate"] in _PEERS), label)
    return label


def _style_signals(db, person, notes, owner, style, zone, conversation_type):
    internal = zone in ("owner_self", "internal_dm", "internal_group")
    scene = ("内部" if internal else "外部") + ("群聊" if conversation_type == "group" else "单聊")
    label = _relation(db, owner, person["id"], scopes(zone)) if internal and person and owner else ""
    tier = (
        "external_client"
        if not internal or label == "客户"
        else "superior"
        if label == "上级"
        else "familiar_peer"
        if label in _PEERS
        else "internal_general"
    )
    sender = ["对话场景：" + scene]
    guide = ["关系亲疏：" + _TONE[tier]]
    if person:
        sender.append("姓名：" + person["name"])
        if internal:
            aliases = json.loads(person["aliases_json"])[:2]
            if aliases:
                sender.append("常用称呼：" + "、".join(aliases))
            if label:
                sender.append("关系：" + label)
            for field in _STYLE:
                for value in notes.get(field, [])[:2]:
                    if cleaned := sanitize_style_text(value, max_chars=64):
                        guide.append(field + "：" + cleaned)
    summary = {
        "relation_tier": tier,
        "relation_label": label,
        "scene": scene,
        "tone_strategy": _TONE[tier],
        "owner_style_sources": [s["source"] for s in style.get("sources", []) if s["status"] == "ok"],
    }
    return (
        sanitize_style_text("\n".join(sender), max_chars=300),
        sanitize_style_text("\n".join(guide), max_chars=400),
        summary,
    )


def _neighbors(db, uid, allowed):
    return db.execute(
        """SELECT r.*, e.id,e.name,e.type,e.body FROM relationships r
           JOIN entities e ON e.id=CASE WHEN subject_id=? THEN object_id ELSE subject_id END
           WHERE (subject_id=? OR object_id=?) AND e.scope IN (?,?,?) """
        + _EDGE_ORDER
        + ",e.id LIMIT 6",
        (uid, uid, uid, *allowed),
    )


def _facts(notes):
    return " · ".join(
        f"{field}：{value[:80]}" for field in _FACTS for value in notes.get(field, [])[:2]
    )


def _ranked_pages(db, person, query, history_text, allowed):
    """Direct mentions outrank incidental body matches even when a short query is very common."""
    hits = {}
    scores = Counter()
    for text, weight in ((query, 2), (history_text, 1)):
        for rank, page in enumerate(reply_matches(db, text, allowed)):
            uid = page["id"]
            hits[uid] = page
            direct = any(
                name and name in text for name in (page["name"], *json.loads(page["aliases_json"]))
            )
            scores[uid] += (4 if direct else 0) + weight / (1 + rank / 10)
    if person:
        uid = person["id"]
        hits[uid], scores[uid] = person, float("inf")
    return {uid: hits[uid] for uid, _ in scores.most_common(6)}


def _excerpt(row, internal):
    if row["type"] in _PEOPLE:
        return _facts(sections(row["body"])) if internal else ""
    return row["body"].strip()


def retrieve_signals(
    db,
    query,
    sender_name,
    *,
    sender_id,
    history_text,
    zone,
    conversation_type,
    knowledge,
    max_tokens,
    owner,
    style,
):
    allowed = scopes(zone)
    internal = zone in ("owner_self", "internal_dm", "internal_group")
    person, method = _resolve_person(db, sender_name, sender_id, zone)
    notes = sections(person["body"]) if internal and person else {}
    sender, guide, style_summary = _style_signals(
        db, person, notes, owner, style, zone, conversation_type
    )
    blocks = []
    remaining = max_tokens
    budget = {"hot": 700, "sender_fact": 500, "graph": 1300, "knowledge": 1500}

    def add(layer, uid, text):
        nonlocal remaining
        separator = int(bool(blocks))
        room = min(remaining, budget[layer]) - separator
        if room <= 0:
            return False
        text = redact(text).encode()[:room].decode(errors="ignore").strip()
        if not text:
            return False
        cost = separator + len(text.encode())
        remaining -= cost
        budget[layer] -= cost
        blocks.append({"layer": layer, "id": uid, "text": text})
        return True

    if internal:
        for row in db.execute("SELECT * FROM profile WHERE name!='style' ORDER BY rowid"):
            add("hot", row["name"], row["content"])
        if person and (facts := _facts(notes)):
            add("sender_fact", "sender:" + person["id"], person["name"] + " · " + facts)

    ranked = _ranked_pages(db, person, query, history_text, allowed)
    entities, edges = set(), set()
    for uid, row in ranked.items():
        if person and uid == person["id"]:
            excerpt = ""
        else:
            excerpt = _excerpt(row, internal)[:48]
        if add("graph", uid, row["name"] + (" · " + excerpt if excerpt else "")):
            entities.add(uid)
    roots = [uid for uid in ranked if not person or uid != person["id"]][:3]
    if person:
        roots.insert(0, person["id"])
    for uid in roots:
        if budget["graph"] <= 1 or remaining <= 1:
            break
        for edge in _neighbors(db, uid, allowed):
            key = (edge["subject_id"], edge["predicate"], edge["object_id"])
            if key in edges or (
                not internal and (ranked[uid]["type"] in _PEOPLE or edge["type"] in _PEOPLE)
            ):
                continue
            direction = "→" if uid == edge["subject_id"] else "←"
            evidence = redact(edge["evidence"])[:60]
            text = f"{ranked[uid]['name']} {direction} {edge['predicate']} {direction} {edge['name']} · 依据：{evidence}"
            if edge["id"] not in entities and (excerpt := _excerpt(edge, internal)):
                text += " · " + excerpt[:60]
            if add("graph", edge["id"], text):
                entities.add(edge["id"])
                edges.add(key)
    for chunk in knowledge:
        if chunk.get("disclosure_scope") and chunk["disclosure_scope"] in allowed:
            add("knowledge", chunk["chunk_id"], chunk["snippet"])
    content_summary = {
        "sender_matched": bool(person),
        "sender_match_method": method,
        "history_expanded": bool(history_text.strip()),
        "entity_count": len(entities),
        "relation_count": len(edges),
        "layer_counts": dict(Counter(b["layer"] for b in blocks)),
    }
    return {
        "blocks": blocks,
        "tokens": max_tokens - remaining,
        "max_tokens": max_tokens,
        "owner_style": style.get("summary", ""),
        "sender_context": sender,
        "style_guide": guide,
        "graph_summary": {"content_signals": content_summary, "style_signals": style_summary},
    }
