"""Read-only projections of the current workspace's Markdown index."""

import re
from collections import Counter, defaultdict

from twinforge.config import digest
from twinforge.privacy import redact

HABITS = (
    ("expression", "表达风格", "style"),
    ("pace", "工作节奏", "habits"),
    ("decision", "决策偏好", "boundaries"),
    ("focus", "关注焦点", "ledger"),
)
ROLES = {
    "上级": ("superior", "#E8B84A"),
    "下级": ("subordinate", "#8B6CF7"),
    "客户": ("customer", "#4C8DFF"),
    "协同方": ("peer", "#2FBE8F"),
}
BRANCHES = {
    "里程碑": "milestones",
    "决策": "decisions",
    "风险": "risks",
    "事项": "tasks",
}
SECTIONS = {
    "待办": "事项",
    "待办事项": "事项",
    "我要处理的": "事项",
    "需要关注的": "风险",
    "风险与阻塞": "风险",
    "我已完成的": "已完成",
    "完成事项": "已完成",
    "关键决策": "决策",
    "近期事件": "动态",
}
BUCKETS = {"事项": "todo", "已完成": "done", "风险": "watch", "动态": "watch", "里程碑": "watch"}
LABELS = {
    *BRANCHES,
    *SECTIONS,
    *BUCKETS,
    "职责",
    "职位",
    "状态",
    "摘要",
    "要点",
    *(h[1] for h in HABITS),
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


def sections(text):
    """Accept ATX headings, labelled lines and ordinary Markdown list items."""
    result = defaultdict(list)
    heading = ""
    fence = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(("~~~", "```")):
            if fence is None or line.startswith(fence):
                fence = None if fence else line[:3]
            continue
        if not line or fence:
            continue
        if match := re.match(r"^#{1,6}\s+(.+)", line):
            heading = match[1].strip(" #*：:")
            continue
        line = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", line).replace("**", "").strip()
        key = heading
        if match := re.match(r"^([^：:]{1,10})[：:]\s*(.*)", line):
            label = match[1].strip()
            if label in LABELS:
                key, line = label, match[2]
        if line:
            result[SECTIONS.get(key, key)].append(line)
    return result


def first(parts, *labels):
    return next((parts[key][0] for key in labels if parts.get(key)), "")


def display_text(text):
    # Resolve the visible label before reading the title | summary separator.
    return re.sub(r"\[\[([^\]]+)\]\]", lambda m: m[1].split("|")[-1], text)


def brief(text, length=100):
    text = display_text(text)
    return text if len(text) <= length else text[: length - 1] + "…"


def habits(profile, owner_parts):
    notes = {k: sections(v) for k, v in profile.items()}
    cards = []
    for key, title, source in HABITS:
        text = next(
            (group[title][0] for group in [*notes.values(), owner_parts] if group.get(title)),
            first(notes.get(source, {}), ""),
        )
        cards.append({"key": key, "title": title, "text": brief(text, 42) or f"尚未记录{title}"})
    return cards


def kind(page):
    return KINDS.get(page["type"], page["type"])


def owner_id(people):
    for page in people:
        if page["id"] == "people/owner" or page["rel_path"] == "people/owner.md":
            return page["id"]
    for page in people:
        if page["type"] == "owner" or {"我", "主人", "owner"} & {page["name"], *page["aliases"]}:
            return page["id"]
    return ""


def person(page, owner, parts):
    uid = page["id"]
    label = "协同方"
    for edge in page["relations"]:
        if edge["id"] != owner or edge["predicate"] not in ("上级", "下级", "客户"):
            continue
        # "A 上级 B" means B is A's superior. Reverse the role for an incoming link to owner.
        label = edge["predicate"]
        if edge["object_id"] == owner:
            label = {"上级": "下级", "下级": "上级"}.get(label, label)
        break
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


def work_items(parts, page):
    """Checkboxes take precedence over section defaults. A planned milestone isn't completed."""
    for section, lines in parts.items():
        for index, line in enumerate(lines):
            check = re.match(r"^\[([ xX])\]\s*", line)
            if check:
                line = line[check.end() :]
            elif section not in BRANCHES and section not in BUCKETS:
                continue
            branch = BRANCHES.get(section, "tasks")
            if check:
                bucket = "done" if check[1].lower() == "x" else "todo"
            else:
                bucket = BUCKETS.get(section)
            date = page["updated_date"]
            if match := re.match(r"^(\d{4}-\d{2}-\d{2})\s+", line):
                date, line = match[1], line[match.end() :]
            title, _, summary = display_text(line).replace("｜", "|", 1).partition("|")
            if not title.strip():
                continue
            yield (
                branch,
                bucket,
                {
                    "id": digest(page["id"], section, str(index), title)[:16],
                    "title": title.strip(),
                    "summary": summary.strip() or page["summary"],
                    "tag": section if section in BRANCHES else "事项" if check else section,
                    "entity_id": page["id"],
                    "entity_name": page["name"],
                    "updated_at": date,
                },
            )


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


def build_workbench(entities, edges, profile):
    pages = {e["id"]: e for e in entities}
    people = [e for e in entities if kind(e) in ("person", "owner")]
    owner = owner_id(people)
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
        "aliases": [],
        "body": "",
        "relations": [],
    }
    projects = {"owner": center, "items": [], "customers": []}
    ledger = {"todo": [], "watch": [], "done": []}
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
                ledger[bucket].append(entry)
            branches[branch].append(entry)
        if category in ("project", "org", "customer"):
            group = "items" if category == "project" else "customers"
            projects[group].append(project(page, pages[uid]["status"], notes, branches, persons))

    for entries in ledger.values():
        entries.sort(key=lambda entry: entry["updated_at"], reverse=True)
    ledger["updated_at"] = max(
        (entries[0]["updated_at"] for entries in ledger.values() if entries), default=""
    )
    nodes = [p for uid, p in persons.items() if uid != owner]
    other_ids = persons.keys() - {owner}
    return {
        "habits": habits(profile, parts.get(owner, {})),
        "people": {
            "owner": center,
            "nodes": nodes,
            "edges": [e for e in edges if e["subject_id"] in other_ids and e["object_id"] in other_ids],
        },
        "projects": projects,
        "ledger": ledger,
        "entity_stats": Counter(e["type"] for e in entities),
    }
