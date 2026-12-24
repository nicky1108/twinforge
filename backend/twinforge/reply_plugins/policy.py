"""Verify recipients from connector identity and trust zone, then apply console policy."""

from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from twinforge.config import Config, digest
from twinforge.config import ReplyPluginMode as Mode
from twinforge.storage import now_ms

REFERENCE_PATTERN = r"^[a-zA-Z0-9_@+][a-zA-Z0-9_@+=.-]{0,255}$"
Reference = Annotated[str, Field(pattern=REFERENCE_PATTERN)]


class MaterialGrant(Config):
    """One checked source and delivery target. A search hit cannot attest official status."""

    source_hash: str
    kind: Literal["doc_link", "forward_message"]
    target_id: Reference
    disclosure_scope: Literal["workspace_internal", "external_safe"]
    reviewed: Literal[True]
    official: bool = False


class RecipientGrant(Config):
    account_scope: str
    conversation_hash: str
    sender_hash: str
    zone: Literal["internal_dm", "internal_group"]
    expires_at_ms: int
    members_verified: bool = False
    materials: list[MaterialGrant] = Field(default_factory=list)


def current_grants(audit, account, conversation_id):
    """Read optional legacy material mappings for the current account and conversation."""
    path = audit.folder / "reply_grants.json"
    try:
        if not account or path.is_symlink() or path.stat().st_size > 1_000_000:
            return []
        grants = TypeAdapter(list[RecipientGrant]).validate_json(path.read_bytes(), strict=True)
    except (OSError, ValueError):
        return []
    return [
        g
        for g in grants
        if g.account_scope == account
        and g.conversation_hash == audit.hash(conversation_id)
        and g.expires_at_ms > now_ms()
        and (g.zone == "internal_dm" or g.members_verified)
    ]


def account_scope(ws, audit, cid="dingtalk"):
    if cid == "simulator":
        return audit.hash(digest(ws.workspace_id, cid))
    cfg = ws.dingtalk
    owner = cfg.get("owner_id")
    if cid != "dingtalk" or not cfg.cli_profile or not owner:
        return ""
    return audit.hash(digest(ws.workspace_id, cid, cfg.cli_profile, owner))


def verified_zone(event):
    expected = "internal_group" if event.conversation_type == "group" else "internal_dm"
    if (
        event.trust_zone != expected
        or event.sender_id == "unknown"
        or (event.connector_id == "dingtalk" and not event.sender_open_id_verified)
        or event.is_from_owner
        or event.is_bot
        or event.is_mention_all
        or (expected == "internal_group" and not event.is_mention_owner)
    ):
        return None
    return expected


def verify_recipient(ws, audit, conn, event, account):
    zone = verified_zone(event)
    if not account or not zone:
        return None
    if event.connector_id == "simulator":
        return conn.simulated_grant(event, account, audit)
    if (
        event.connector_id != "dingtalk"
        or not ws.dingtalk.internal
        or event.sender_id == ws.dingtalk.get("owner_id")
        or not conn.connected
    ):
        return None
    sender = audit.hash(event.sender_id)
    matches = [
        g
        for g in current_grants(audit, account, event.conversation_id)
        if g.sender_hash == sender and g.zone == zone
    ]
    return RecipientGrant(
        account_scope=account,
        conversation_hash=audit.hash(event.conversation_id),
        sender_hash=sender,
        zone=zone,
        members_verified=zone == "internal_group",
        expires_at_ms=2**63 - 1,
        materials=matches[0].materials if len(matches) == 1 else [],
    )


def effective_scope(ctx, plugin_id, *, safe=True, within_limit=True):
    config = getattr(ctx.ws.reply_plugins, plugin_id)
    cid = ctx.event.connector_id
    scope = config.scopes.get(cid)
    if not (config.enabled and scope and scope.enabled and safe and within_limit and ctx.grant):
        return "deny"
    grant = ctx.grant
    if (
        grant.account_scope != ctx.account
        or grant.sender_hash != ctx.audit.hash(ctx.event.sender_id)
        or grant.conversation_hash != ctx.audit.hash(ctx.event.conversation_id)
        or grant.zone != ctx.event.trust_zone
        or grant.expires_at_ms <= now_ms()
        or ctx.relation == "external_client"
    ):
        return "deny"
    if cid != "simulator" and (
        cid != "dingtalk"
        or not ctx.ws.dingtalk.enabled
        or ctx.ws.dingtalk.mode != "dws"
        or config.mode == Mode.DRY_RUN
    ):
        return "deny"
    caps = ctx.conn.capabilities()
    if plugin_id == "gif_reply" and not caps.supports_emotion:
        return "deny"
    if plugin_id == "material_forward" and not (
        caps.supports_doc_link or caps.supports_forward_message
    ):
        return "deny"
    return getattr(scope, ctx.grant.zone, "deny")
