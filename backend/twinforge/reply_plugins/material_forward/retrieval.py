"""Resolve structured material targets without reading links from replies, excerpts or EC."""

import re
from dataclasses import dataclass, replace
from pathlib import Path

from twinforge.config import digest
from twinforge.connectors.simulator import Simulator
from twinforge.privacy import scopes
from twinforge.storage.fts import expression, terms

from ..policy import REFERENCE_PATTERN, MaterialGrant, account_scope
from .history_index import search_history
from .intent import restricted, strip_kinds

_NODE_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,255}")


def ec_filename(block):
    # A single plain filename can seed a separate authorized lookup for review.
    # Reject URL/path lines entirely, even when they end in a file extension.
    names = set()
    for line in block[:4500].splitlines():
        if not restricted(line) and (
            match := re.fullmatch(
                r"(?:[-*] |文件名[：:]\s*)?([\w -]{2,80})\.(?:pdf|pptx?|xlsx?|docx?)",
                line.strip(),
                re.IGNORECASE,
            )
        ):
            names.add(match[1])
    return strip_kinds(names.pop()).strip() if len(names) == 1 else ""


@dataclass(frozen=True)
class MaterialCandidate:
    title: str
    source: str
    source_hash: str
    disclosure_scope: str
    kind: str = "doc_link"
    target_id: str = ""
    version: str = ""
    extension: str = ""
    sent_at_ms: int = 0
    owner_sent: bool = False
    same_conversation: bool = False
    approval: MaterialGrant | None = None

    @property
    def usage_key(self):
        return self.source_hash

    @property
    def is_search_document(self):
        return (
            self.kind == "doc_link"
            and self.source in ("live", "dws_doc", "dws_drive")
            and isinstance(self.target_id, str)
            and bool(_NODE_ID.fullmatch(self.target_id))
        )


def _history(ctx, topic):
    config = ctx.ws.reply_plugins.material_forward.options.history
    if not config.enabled:
        return []
    account = ctx.account
    if ctx.event.connector_id == "simulator":
        # Look up the configured account's index, still limited to this conversation.
        account = account_scope(ctx.ws, ctx.audit) or account
    return search_history(ctx.audit, account, config.backfill_days, topic, ctx.event.conversation_id)


def local_catalog(knowledge, query, audit):
    match = expression(query)
    if not match or not knowledge:
        return
    # Only metadata is projected from registered local sources. A reviewed
    # mapping to a document node is required, never send a local path.
    for row in knowledge.rows(
        """SELECT DISTINCT c.title,c.source_id,s.disclosure_scope,st.content_hash
           FROM chunks_fts f JOIN chunks c ON c.rowid=f.rowid
           JOIN sources s ON s.id=c.source_id JOIN source_sync_state st
           ON st.source_id=c.source_id AND st.doc_uri=c.doc_uri
           WHERE chunks_fts MATCH ? LIMIT 30""",
        ("title : (" + match + ")",),
    ):
        yield MaterialCandidate(
            row["title"],
            "local",
            audit.hash(digest("local", row["source_id"], row["content_hash"])),
            row["disclosure_scope"],
            extension=Path(row["title"]).suffix.lstrip("."),
        )
    if not knowledge.rows("SELECT 1 FROM sqlite_master WHERE type='table' AND name='material_catalog'"):
        return
    for row in knowledge.rows(
        """SELECT m.*,s.disclosure_scope FROM material_catalog m JOIN sources s ON s.id=m.source_id
           WHERE instr(lower(title),lower(?))>0 LIMIT 30""",
        (query,),
    ):
        path = Path(row["doc_uri"])
        try:
            stat = path.stat()
            if path.is_symlink() or (stat.st_size, stat.st_mtime_ns) != (row["size"], row["modified"]):
                continue
        except OSError:
            continue
        fingerprint = digest(
            "catalog", row["source_id"], row["doc_uri"], str(row["size"]), str(row["modified"])
        )
        yield MaterialCandidate(
            row["title"],
            "local",
            audit.hash(fingerprint),
            row["disclosure_scope"],
            extension=path.suffix.lstrip("."),
        )


def candidates(ctx, topic):
    yield from local_catalog(ctx.knowledge, topic, ctx.audit)
    spaces = {s.id: s for s in ctx.ws.live_knowledge_spaces if s.enabled}
    for item in ctx.live_items:
        space = spaces.get(item.get("space_id"))
        node = item.get("node_id", "")
        if (
            not space
            or not node
            or item.get("extension") == "folder"
            or (space.cli_profile and space.cli_profile != ctx.ws.dingtalk.cli_profile)
            or restricted(item.get("excerpt", ""))
        ):
            continue
        version = item.get("version", "")
        yield MaterialCandidate(
            item["title"],
            "live",
            ctx.audit.hash(digest("live", space.id, node, version)),
            space.disclosure_scope,
            target_id=node,
            version=version,
            extension=item.get("extension", ""),
        )
    for row in _history(ctx, topic):
        yield MaterialCandidate(
            row["title"],
            "history",
            row["source_hash"],
            "workspace_internal",
            kind=row["kind"],
            target_id=row.get("target_id", ""),
            version=row["version"],
            sent_at_ms=row["sent_at_ms"],
            owner_sent=True,
            same_conversation=True,
        )
    # Keep the same metadata snapshot for reauthorization at dispatch, as for live_items.
    if ctx.dws_items is None:
        ctx.dws_items = tuple(ctx.conn.search_material_metadata(topic))
    seen = set()
    for item in ctx.dws_items:
        node, title = item["node_id"], item["title"]
        # Both searches can return the very same metadata and grant identity.
        # Distinct grants (including live spaces) stay separate until authorization.
        fingerprint = ctx.audit.hash(digest("dws", node, title))
        extension = item.get("extension") or item.get("doc_type", "")
        if (fingerprint, extension) in seen:
            continue
        seen.add((fingerprint, extension))
        yield MaterialCandidate(
            title,
            item["source"],
            fingerprint,
            "workspace_internal",
            target_id=node,
            extension=extension,
        )
    if ctx.event.connector_id == "simulator":
        query = set(terms(topic, query=True))
        for item in ctx.conn.simulated_materials():
            if query.intersection(terms(item.title)):
                yield item


def _material_grants(ctx, candidate):
    # Prefer an existing mapping, including any explicit official-version metadata.
    yield from ctx.grant.materials
    cid = ctx.event.connector_id
    if cid == "dingtalk":
        original = candidate.kind == "forward_message" and candidate.source == "history"
        if not (candidate.is_search_document or original):
            return
    elif not (
        cid == "simulator"
        and isinstance(ctx.conn, Simulator)
        and ctx.conn.material_access
        and candidate.disclosure_scope == "workspace_internal"
        and candidate.is_search_document
    ):
        return
    yield MaterialGrant(
        source_hash=candidate.source_hash,
        kind=candidate.kind,
        target_id=candidate.target_id,
        disclosure_scope=candidate.disclosure_scope,
        reviewed=True,
        official=False,
    )


def authorize(ctx, candidate):
    if (
        not ctx.grant
        or not candidate.disclosure_scope
        or candidate.disclosure_scope not in scopes(ctx.grant.zone)
        or restricted(candidate.title + " " + candidate.version)
        or re.search(r"[\\/:?\x00-\x1f]", candidate.title)
    ):
        return None
    caps = ctx.conn.capabilities()
    if candidate.kind == "doc_link" and not caps.supports_doc_link:
        return None
    if candidate.kind == "forward_message" and not (
        caps.supports_forward_message
        and candidate.owner_sent
        and candidate.same_conversation
        and isinstance(candidate.target_id, str)
        and re.fullmatch(REFERENCE_PATTERN, candidate.target_id)
    ):
        return None
    for grant in _material_grants(ctx, candidate):
        if (
            grant.source_hash != candidate.source_hash
            or grant.kind != candidate.kind
            or grant.disclosure_scope not in scopes(ctx.grant.zone)
            or not grant.reviewed
            or (candidate.target_id and candidate.target_id != grant.target_id)
        ):
            continue
        if candidate.kind == "doc_link":
            if not _NODE_ID.fullmatch(grant.target_id):
                continue
        elif candidate.kind == "forward_message":
            conv = ctx.event.conversation_id
            if (
                candidate.source == "history"
                and ctx.audit.hash(digest("history", conv, grant.target_id)) != candidate.source_hash
            ):
                continue
            if any(
                chat == conv and mid == grant.target_id and reason == "RECALLED"
                for chat, mid, _, reason in ctx.conn.signals
            ):
                continue
            if candidate.source == "history" and ctx.audit.rows(
                """SELECT 1 FROM events WHERE connector_id='dingtalk' AND conv_hash=?
                   AND msg_hash=? AND event_kind='message_recalled' LIMIT 1""",
                (ctx.audit.hash(conv), ctx.audit.hash(grant.target_id)),
            ):
                continue
        else:
            continue
        return replace(candidate, approval=grant, target_id=grant.target_id)
    return None
