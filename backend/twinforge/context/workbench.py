"""Read-only projections of the current workspace's Markdown index."""

from collections import Counter, defaultdict
from pathlib import Path

from twinforge.config import digest
from twinforge.privacy import redact

from .ledger_extractor import TAGS, normalize_title
from .sections import BRANCHES, brief, first, sections, work_items
from .style import habit_views

ROLES = {
    "上级": ("superior", "#E8B84A"),
    "下级": ("subordinate", "#8B6CF7"),
    "客户": ("customer", "#4C8DFF"),
    "协同方": ("peer", "#2FBE8F"),
    "同事": ("peer", "#2FBE8F"),
}
PARTICIPANT = ("id", "name", "initial", "title", "role_label", "role_group", "color")
KINDS = {"people": "person", "projects": "project", "orgs": "org", "organization": "org"}
STATUS = {
    "active": "进行中",
    "draft": "草稿",
    "paused": "已暂停",
    "done": "已完成",
    "completed": "已完成",
}


def kind(page):
    return KINDS.get(page["type"], page["type"])


def resolve_owner(people, meta, configured=""):
    def found(page, method):
        return {"owner_id": page["id"], "owner_name": page["name"], "method": method, "hint": ""}

    for method, ref in (
        ("config", configured),
        ("index_md", meta.get("index_owner_ref")),
        ("format_md", meta.get("format_owner_ref")),
        ("people_owner", "people/owner"),
    ):
        if not ref:
            continue
        matches = [p for p in people if ref in (p["id"], p["rel_path"], p["rel_path"][:-3])]
        if not matches and method != "people_owner":
            matches = [
                p
                for p in people
                if ref.casefold()
                in {s.casefold() for s in (p["name"], Path(p["rel_path"]).stem, *p["aliases"])}
            ]
        if len(matches) == 1:
            return found(matches[0], method)
    marked = [
        p
        for p in people
        if p["type"] == "owner"
        or meta.get("owner_marker:" + p["id"])
        or {"我", "主人", "owner", "me", "self"} & {s.casefold() for s in (p["name"], *p["aliases"])}
    ]
    if len(marked) == 1:
        return found(marked[0], "alias")
    return {
        "owner_id": "",
        "owner_name": "",
        "method": "unmatched",
        "hint": "请在来源设置中指定中心人物，或在 index.md 标注中心人物链接。",
    }


def relation_label(edges, owner):
    for edge in edges:
        label = edge["predicate"]
        if label not in ROLES or owner not in (edge["subject_id"], edge["object_id"]):
            continue
        # "A 上级 B" means B is A's superior.
        if edge["object_id"] == owner:
            return {"上级": "下级", "下级": "上级"}.get(label, label)
        return label
    return "协同方"


def person(page, owner, parts):
    uid = page["id"]
    label = relation_label(page["relations"], owner)
    role, color = ROLES[label]
    if uid == owner:
        label, role, color = "我", "owner", "#354156"
    return {
        **page,
        "initial": "我" if uid == owner else page["name"][:1],
        "role_group": role,
        "role_label": label,
        "color": color,
        "title": first(parts, "职位", "职责") or label,
    }


def project(page, status, notes, branches, persons):
    linked = dict.fromkeys(edge["id"] for edge in page["relations"])
    participants = [{key: persons[uid][key] for key in PARTICIPANT} for uid in linked if uid in persons]
    return {
        **page,
        **branches,
        "participants": participants,
        "kind": "project" if kind(page) == "project" else "customer",
        "status": first(notes, "状态") or STATUS.get(status, status),
    }


def merge_ledger(vault, knowledge, recent, external, limit: int | None):
    ledger = {}
    sources = []
    total = 0
    bucket_totals = {}
    data = {
        "vault": [*vault, *knowledge],
        "recent_messages": recent,
        "external_ledger": external.entries,
    }
    document_ids = {row["id"] for row in knowledge}
    for key, label in (
        ("vault", "图谱页面"),
        ("recent_messages", "近期消息"),
        ("external_ledger", "外部台账"),
    ):
        rows = data[key]
        info = {"source": key, "label": label, "status": "ok" if rows else "empty", "warning": ""}
        if key == "external_ledger":
            info.update(external.info())
        info["count"] = len(rows)
        info["updated_at"] = max([row["updated_at"] for row in rows] + [info.get("updated_at", "")])
        sources.append(info)

    for bucket in TAGS:

        def newest(rows, bucket=bucket):
            return sorted(
                (row for row in rows if row["bucket"] == bucket),
                key=lambda row: (row["updated_at"], row.get("updated_at_ms", 0)),
                reverse=True,
            )

        unique = {}
        for key, rows in data.items():
            for row in newest(rows):
                title = normalize_title(row["title"]) or row["title"]
                if title in unique:
                    continue
                if key == "vault":
                    unique[title] = {k: v for k, v in row.items() if k != "bucket"}
                else:
                    unique[title] = {
                        **{
                            k: row[k] for k in ("title", "summary", "tag", "updated_at", "source_label")
                        },
                        "id": digest(key, bucket, title)[:16],
                        "source": key,
                        "entity_id": "",
                        "entity_name": row["source_label"],
                        "clickable": False,
                    }
        total += len(unique)
        bucket_totals[bucket] = len(unique)
        # Apply both caps after deduplication so repeated minutes cannot crowd out distinct tasks.
        ordered = sorted(unique.values(), key=lambda row: row["updated_at"], reverse=True)
        ledger[bucket] = []
        document_count = 0
        for item in ordered:
            if item["id"] in document_ids:
                document_count += 1
                if limit is not None and document_count > 40:
                    continue
            ledger[bucket].append(item)
            if len(ledger[bucket]) >= (limit or 1000):
                break
    kept = sum(map(len, ledger.values()))
    ledger["updated_at"] = max(
        [rows[0]["updated_at"] for rows in ledger.values() if rows] + [external.updated_at]
    )
    return ledger, {
        "bucket_totals": bucket_totals,
        "sources": sources,
        "total_before_limit": total,
        "truncated": kept < total,
    }


def build_workbench(entities, edges, profile, meta, config, external, recent, *, full_ledger=False):
    pages = {e["id"]: e for e in entities}
    people = [e for e in entities if kind(e) in ("person", "owner")]
    resolution = resolve_owner(people, meta, config.owner_entity_id)
    owner = resolution["owner_id"]
    habits, style_profile = habit_views(profile, pages.get(owner), entities, external)
    links = defaultdict(list)
    for edge in edges:
        a, b = edge["subject_id"], edge["object_id"]
        edge["evidence"] = redact(edge["evidence"])
        for src, dst in ((a, b), (b, a)):
            links[src].append(
                {**edge, "id": dst, "name": pages[dst]["name"], "type": pages[dst]["type"]}
            )

    parts = {}
    details = {}
    for item in entities:
        uid = item["id"]
        if kind(item) not in ("person", "owner", "project", "org", "customer", "task", "item"):
            continue
        parts[uid] = sections(item["body"])
        summary = first(
            parts[uid], "要点", "摘要", "简介", "概述", "主人对该人的总结", "", item["name"]
        )
        details[uid] = {
            **{
                k: item[k]
                for k in ("id", "type", "name", "aliases", "rel_path", "body", "updated_date")
            },
            "summary": brief(summary),
            "relations": links[uid],
        }

    persons = {p["id"]: person(details[p["id"]], owner, parts[p["id"]]) for p in people}
    center = persons.get(owner) or {
        "id": "",
        "name": "我",
        "initial": "我",
        "role_group": "owner",
        "role_label": "我",
        "color": "#354156",
        "type": "person",
        "title": "Owner",
        "summary": "",
        "rel_path": "",
        "updated_date": "",
        "aliases": [],
        "body": "",
        "relations": [],
    }
    projects = {"owner": center, "items": [], "customers": []}
    vault, knowledge = [], []
    if not owner and profile.get("ledger"):
        for _, bucket, entry in work_items(sections(profile["ledger"]), center):
            vault.append({**entry, "bucket": bucket})
    for uid, page in details.items():
        category = kind(page)
        if uid != owner and category in ("person", "owner"):
            continue
        notes = parts[uid]
        if uid == owner:
            for key, lines in sections(profile.get("ledger", "")).items():
                notes[key].extend(lines)
        entries = list(work_items(notes, page))
        if category in ("task", "item") and not entries:
            done = pages[uid]["status"] in ("completed", "done")
            notes["已完成" if done else "事项"].append(page["name"])
            entries = list(work_items(notes, page))

        branches = {key: [] for key in BRANCHES.values()}
        for branch, bucket, entry in entries:
            if bucket:
                vault.append({**entry, "bucket": bucket})
            branches[branch].append(entry)
        if category in ("project", "org", "customer"):
            group = "items" if category == "project" else "customers"
            projects[group].append(project(page, pages[uid]["status"], notes, branches, persons))

    targets = {p["id"]: p for p in [*projects["items"], *projects["customers"]]}
    for page in sorted(entities, key=lambda p: p["updated_date"], reverse=True):
        if page["id"] in details or not (
            page["type"] in ("knowledge", "meeting", "document")
            or page["rel_path"].startswith("knowledge/")
        ):
            continue
        for branch, bucket, entry in work_items(
            sections(page["body"]), {**page, "summary": ""}, knowledge=True
        ):
            knowledge.append({**entry, "bucket": bucket})
            for edge in links[page["id"]]:
                if target := targets.get(edge["id"]):
                    rows = target[branch]
                    if len(rows) < 30 and not any(
                        normalize_title(r["title"]) == normalize_title(entry["title"]) for r in rows
                    ):
                        rows.append(entry)
    ledger, ledger_meta = merge_ledger(
        vault,
        knowledge,
        recent,
        external["ledger"],
        None if full_ledger else config.ledger_max_items_per_bucket,
    )
    nodes = [p for uid, p in persons.items() if uid != owner]
    other_ids = persons.keys() - {owner}
    return {
        "habits": habits,
        "owner_resolution": resolution,
        "style_profile": style_profile,
        "ledger_meta": ledger_meta,
        "people": {
            "owner": center,
            "nodes": nodes,
            "edges": [e for e in edges if e["subject_id"] in other_ids and e["object_id"] in other_ids],
        },
        "projects": projects,
        "ledger": ledger,
        "entity_stats": Counter(e["type"] for e in entities),
    }
