"""Read-only suggestions and bounded, structured proposals for local curation."""

import asyncio
import json
from collections import Counter
from datetime import date
from typing import Literal
from uuid import uuid4

from pydantic import Field

from twinforge.agents.acp import sanitize
from twinforge.agents.base import AgentRequest
from twinforge.config import Config
from twinforge.privacy import credential_field, credential_values, redact

MAX_SOURCE = 12000


def _safe_proposal(value):
    if isinstance(value, str):
        return redact(value)[:2000]
    if isinstance(value, dict):
        return {redact(k): _safe_proposal(v) for k, v in value.items() if not credential_field(k)}
    if isinstance(value, list):
        return [_safe_proposal(v) for v in value[:100]]
    return value


class GraphCurator:
    def __init__(self, graph, hosting):
        self.graph = graph
        self.hosting = hosting

    async def curate(self, source_text, focus="entities_and_relations", agent_id=None):
        text = redact(source_text)[:MAX_SOURCE]
        blocks = self.graph.assemble_context(text, max_tokens=2400)["blocks"]
        request = AgentRequest(
            workspace_id=self.hosting.twin_id,
            trace_id=uuid4().hex,
            session="graph_curation",
            role="graph_curation",
            model_role="graph",
            system_instructions=(
                "根据所给材料与已有图谱提出梳理建议，标明实体、关系、洞察与证据，禁止直接修改文件。"
                "各类建议分别放入 proposals 下的数组，reply_text 为简短摘要。"
            ),
            context_blocks=[{**b, "text": redact(b["text"])} for b in blocks if b["layer"] == "graph"],
            user_payload=f"关注范围 {redact(focus)[:100]}\n{text}",
        )
        result = await self.hosting.generate_for_role("graph", request, agent_id=agent_id)
        proposals = result.proposals if result.action == "reply" else {}
        return {
            **result.metadata(request.workspace_id),
            "summary": redact(result.reply_text) if result.action == "reply" else "",
            "proposals": {
                k: _safe_proposal(proposals.get(k, []))
                for k in ("entities", "relationships", "insights")
            },
        }

    def _source(self, audit, knowledge, focus):
        pages = self.graph.rows("""SELECT id, type, name, aliases_json, substr(body,1,160) AS body
                                FROM entities ORDER BY updated_date DESC,id LIMIT 40""")
        edges = self.graph.rows("""SELECT subject_id,predicate,object_id FROM relationships
                                ORDER BY as_of DESC LIMIT 60""")
        recent = audit.recent(30)
        counts = {key: len(recent[key]) for key in ("events", "decisions", "outbound")}
        channels = Counter(r["connector_id"] for r in recent["events"])
        query = (
            focus
            if focus and focus != "entities_and_relations"
            else " ".join(r["name"] for r in pages[:5])
        )
        hits = knowledge.search(query or focus, zone="owner_self", limit=15)
        source = [f"关注范围 {clean(focus, 100)}", f"近期统计 {counts}，通道分布 {dict(channels)}"]
        for hit in hits[:15]:
            source.append("知识 " + clean(hit["snippet"], 220))
        for r in edges:
            source.append("关系 " + clean(" ".join(r.values()), 120))
        for r in pages:
            aliases = json.loads(r.pop("aliases_json"))
            source.append(
                "实体 " + clean(json.dumps({**r, "aliases": aliases}, ensure_ascii=False), 400)
            )
        return "\n".join(source)[:MAX_SOURCE]

    async def curate_workspace(
        self, audit, knowledge, *, focus="entities_and_relations", agent_id=None
    ):
        agent_id = agent_id if agent_id is not None else self.hosting.role_agent("graph")
        payload = await asyncio.to_thread(self._source, audit, knowledge, focus)
        if not self.hosting.is_running(agent_id):
            raise RuntimeError("收集语料期间 Agent 已切换")
        request = AgentRequest(
            workspace_id=self.hosting.twin_id,
            trace_id=uuid4().hex,
            session="graph_auto_curation",
            role="graph_curation",
            model_role="graph",
            system_instructions=(
                "依据图谱、交互统计和知识片段提取有依据的新信息，避免重复已有内容。禁止调用工具或写文件。"
                "严格返回 JSON，reply_text 为摘要，proposals 下含三个数组。"
                "entities 含 type(person/org/project/topic/knowledge/source)、name、slug、aliases、summary、facts、"
                "disclosure_scope(owner_only/workspace_internal/external_safe)。"
                "relationships 含 subject、predicate、object、evidence、confidence、as_of，主体与客体使用实体名或 ID。"
                "insights 含 title、summary、related_entities、confidence。不得输出凭据。合法谓词为 "
                + "、".join(sorted(self.graph.predicates))
            ),
            user_payload=payload,
        )
        result = await self.hosting.generate_for_role("graph", request, agent_id=agent_id)
        if result.action != "reply":
            raise RuntimeError("Agent 未生成梳理结果")
        proposals, warnings = clean_proposals(result.proposals, self.graph.predicates)
        return {
            **result.metadata(request.workspace_id),
            "summary": clean(result.reply_text, 2000),
            "proposals": proposals,
            "warnings": warnings,
        }


class CurationStatus(Config):
    status: Literal[
        "idle", "running", "completed", "skipped_readonly", "skipped_disabled", "failed"
    ] = "idle"
    run_id: str = ""
    trigger: Literal["", "agent_start", "manual"] = ""
    agent_id: str = ""
    model_used: str = ""
    model_slot: Literal["graph_model"] = "graph_model"
    started_at_ms: int | None = None
    finished_at_ms: int | None = None
    duration_ms: int = 0
    summary: str = ""
    entities_created: int = 0
    entities_updated: int = 0
    relationships_added: int = 0
    insights_count: int = 0
    written_files: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: str = ""


def clean(value, limit=500):
    if not isinstance(value, str):
        return ""
    secrets = credential_values()
    text = sanitize(value, secrets).replace("\x00", "").replace("<!--", "&lt;!--")
    return " ".join(text.split())[:limit]


def _strings(values, limit=80):
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(v for item in values[:30] if (v := clean(item, limit))))


def clean_proposals(raw, predicates):
    proposals = {"entities": [], "relationships": [], "insights": []}
    warnings = []
    today = date.today().isoformat()

    def rows(key):
        return (r for r in raw.get(key, [])[:100] if isinstance(r, dict))

    for item in rows("entities"):
        kind = item.get("type")
        name = clean(item.get("name"), 81)
        if (
            not name
            or len(name) > 80
            or kind not in ("person", "org", "project", "topic", "knowledge", "source")
        ):
            warnings.append("已忽略名称或类型无效的实体")
            continue
        scope = item.get("disclosure_scope")
        proposals["entities"].append(
            {
                "type": kind,
                "name": name,
                "slug": clean(item.get("slug"), 100),
                "aliases": _strings(item.get("aliases")),
                "summary": clean(item.get("summary"), 1000),
                "facts": _strings(item.get("facts"), 300),
                "disclosure_scope": scope
                if scope in ("owner_only", "workspace_internal", "external_safe")
                else "workspace_internal",
            }
        )
    for item in rows("relationships"):
        subject, predicate, obj = (clean(item.get(k), 160) for k in ("subject", "predicate", "object"))
        if not subject or not obj or predicate not in predicates:
            warnings.append("已忽略主体、客体或谓词无效的关系")
            continue
        try:
            as_of = date.fromisoformat(clean(item.get("as_of"))).isoformat()
        except ValueError:
            as_of = today
        proposals["relationships"].append(
            {
                "subject": subject,
                "predicate": predicate,
                "object": obj,
                "evidence": clean(item.get("evidence")) or f"{today} · 自动梳理推断",
                "confidence": "low" if item.get("confidence") == "low" else "medium",
                "status": "inferred",
                "verification": "inferred",
                "as_of": as_of,
            }
        )
    for item in rows("insights"):
        if title := clean(item.get("title"), 100):
            confidence = item.get("confidence")
            proposals["insights"].append(
                {
                    "title": title,
                    "summary": clean(item.get("summary"), 1000),
                    "related_entities": _strings(item.get("related_entities")),
                    "confidence": confidence if confidence in ("low", "medium", "high") else "medium",
                }
            )
    return proposals, warnings
