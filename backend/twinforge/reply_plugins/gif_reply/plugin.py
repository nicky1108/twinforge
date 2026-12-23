from twinforge.config import GifReplyConfig

from ..base import Manifest, PluginAuditRecord, ReplyPlan, StatelessPlugin
from ..material_forward.intent import detect_intent
from ..policy import effective_scope
from .catalog import EmotionCatalog
from .selector import gif_only, scene_for, select


class GifReply(StatelessPlugin):
    manifest = Manifest(
        "gif_reply",
        "GIF 表情回复",
        "从已审核的本人收藏中选择表情",
        frozenset({"emotion"}),
        GifReplyConfig,
    )

    def prepare(self, ctx):
        return ctx.material_request or bool(detect_intent(ctx.text))

    def catalog(self, ctx):
        if ctx.event.connector_id == "simulator":
            return ctx.conn.simulated_emotions()
        try:
            return EmotionCatalog(ctx.audit.folder, ctx.account).list()
        except (ValueError, OSError):
            return []

    def plan(self, ctx, evidence):
        plugin_id = self.manifest.id
        scene, reason = scene_for(
            ctx.text, ctx.draft, material_request=evidence, signals=ctx.must_reply
        )
        if ctx.context_state in (
            "open_question",
            "action_request",
            "schedule_change",
            "follow_up_pending",
        ):
            reason = "BUSINESS_TODO"
        if not reason and effective_scope(ctx, plugin_id) != "auto":
            reason = "SCOPE_DENIED"
        if reason:
            return ReplyPlan(PluginAuditRecord(plugin_id, "skip", reason))
        item, reason = select(ctx, scene, self.catalog(ctx))
        if not item:
            return ReplyPlan(PluginAuditRecord(plugin_id, "skip", reason))
        only = gif_only(ctx)
        return ReplyPlan(
            PluginAuditRecord(plugin_id, "gif_only" if only else "text_then_gif", reason, "emotion"),
            ctx.draft,
            item,
            only,
        )

    def valid(self, ctx, plan):
        return (not plan.gif_only or gif_only(ctx)) and plan.resource in self.catalog(ctx)
