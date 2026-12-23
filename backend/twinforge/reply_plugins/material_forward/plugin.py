import asyncio
from dataclasses import replace

from twinforge.config import MaterialForwardConfig

from ..base import Manifest, PluginAuditRecord, ReplyPlan, StatelessPlugin
from ..policy import effective_scope
from .intent import detect_intent
from .ranking import rank
from .retrieval import authorize, candidates, ec_filename

FALLBACK = "没找到能确认的版本，方便给个文件名或关键词吗？"


class MaterialForward(StatelessPlugin):
    manifest = Manifest(
        "material_forward",
        "材料检索转发",
        "查找已授权的文档链接或本人发送过的原件",
        frozenset({"doc_link", "forward_message"}),
        MaterialForwardConfig,
    )

    def _request(self, ctx):
        intent = detect_intent(
            ctx.text,
            group=ctx.event.conversation_type == "group",
            addressed=ctx.event.is_mention_owner,
            history=ctx.history,
        )
        ctx.material_request = intent is not None
        if intent and not intent.denied and not intent.topic and (title := ec_filename(ctx.ec_text)):
            intent = replace(intent, topic=title, ec_lead=True)
        if (
            not intent
            or intent.denied
            or effective_scope(ctx, self.manifest.id) == "deny"
            or not intent.topic
        ):
            return intent, ""
        return intent, intent.topic

    async def prefetch(self, ctx, live_kb):
        _, topic = self._request(ctx)
        ctx.dws_items = ()
        if not topic:
            return
        simulator = ctx.event.connector_id == "simulator"
        if simulator and not ctx.conn.material_access:
            return

        async def live_metadata():
            # Real turns already have the scheduler's live results. Simulations only
            # need structured hits, never a document body or a new model context block.
            if not simulator or not live_kb or ctx.live_items:
                return ctx.live_items
            spaces = [
                s.id
                for s in ctx.ws.live_knowledge_spaces
                if s.enabled and (not s.cli_profile or s.cli_profile == ctx.ws.dingtalk.cli_profile)
            ]
            if not spaces:
                return ()
            try:
                async with asyncio.timeout(7):
                    result = await live_kb.search(
                        topic, zone=ctx.event.trust_zone, space_ids=spaces, read_body=False
                    )
                    return tuple(result["items"])
            except (OSError, RuntimeError, ValueError, TimeoutError):
                return ()

        metadata, ctx.live_items = await asyncio.gather(
            asyncio.to_thread(ctx.conn.search_material_metadata, topic), live_metadata()
        )
        ctx.dws_items = tuple(metadata)

    def prepare(self, ctx):
        intent, topic = self._request(ctx)
        return intent, list(candidates(ctx, topic)) if topic else []

    def plan(self, ctx, evidence):
        intent, found = evidence
        plugin_id = self.manifest.id
        scope = effective_scope(ctx, plugin_id)
        if not intent:
            return ReplyPlan(PluginAuditRecord(plugin_id, "skip", "NO_REQUEST"))
        if intent.denied or scope == "deny":
            return ReplyPlan(PluginAuditRecord(plugin_id, "deny", intent.denied or "SCOPE_DENIED"))
        ranked, filtered = rank(ctx, intent, found)
        top = ranked[0][0] if ranked else 0
        summary = {
            "candidate_count": len(found),
            "filtered_count": filtered,
            "eligible_count": len(ranked),
            "top_score": top,
            "ec_lead": intent.ec_lead,
        }
        if top < 65:
            return ReplyPlan(PluginAuditRecord(plugin_id, "fallback", "NO_MATCH", **summary), FALLBACK)
        options = ctx.ws.reply_plugins.material_forward.options
        item = ranked[0][1]
        ambiguous = len(ranked) > 1 and top - ranked[1][0] < options.min_score_gap
        review = (
            scope == "review"
            or intent.ec_lead
            or item.kind not in options.auto_actions
            or top < options.min_auto_score
            or ambiguous
        )
        if not ctx.preview and (reason := ctx.audit.actions.limited(ctx, plugin_id)):
            return ReplyPlan(PluginAuditRecord(plugin_id, "deny", reason, **summary))
        text = (
            "这份文档的链接是 https://alidocs.dingtalk.com/i/nodes/" + item.target_id
            if item.kind == "doc_link"
            else "我转一下原文件。"
        )
        return ReplyPlan(
            PluginAuditRecord(
                plugin_id,
                "review" if review else "auto_send",
                "AMBIGUOUS" if ambiguous else "CONFIRM_REQUIRED" if review else "AUTHORIZED_MATCH",
                item.kind,
                **summary,
            ),
            text,
            item,
        )

    def valid(self, ctx, plan):
        item = plan.resource
        if not item:
            return plan.audit.decision == "fallback"
        return any(authorize(ctx, fresh) == item for fresh in candidates(ctx, item.title))
