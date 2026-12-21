"""Produce read-only suggestions. Only the owner can change the Markdown vault."""

from uuid import uuid4

from twinforge.agents.base import AgentRequest
from twinforge.privacy import redact

MAX_SOURCE = 12000


def _safe_proposal(value):
    if isinstance(value, str):
        return redact(value)[:2000]
    if isinstance(value, dict):
        return {redact(k): _safe_proposal(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_safe_proposal(v) for v in value[:100]]
    return value


class GraphCurator:
    def __init__(self, graph, hosting):
        self.graph = graph
        self.hosting = hosting

    async def curate(self, source_text, focus="entities_and_relations"):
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
        result = await self.hosting.generate_for_role("graph", request)
        proposals = result.proposals if result.action == "reply" else {}
        return {
            **result.metadata(request.workspace_id),
            "summary": redact(result.reply_text) if result.action == "reply" else "",
            "proposals": {
                k: _safe_proposal(proposals.get(k, []))
                for k in ("entities", "relationships", "insights")
            },
        }
