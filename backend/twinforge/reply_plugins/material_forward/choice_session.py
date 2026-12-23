"""One short-lived, single-use list per requester in a workspace engine."""

import re
from dataclasses import dataclass
from uuid import uuid4

from twinforge.connectors.base import ChoiceOption
from twinforge.storage import now_ms

from .retrieval import MaterialCandidate


@dataclass(frozen=True, repr=False)
class MaterialChoice:
    option: ChoiceOption
    item: MaterialCandidate
    score: int

    @classmethod
    def create(cls, index, score, item):
        version = item.version if re.fullmatch(r"[\w.-]{1,32}", item.version) else ""
        option = ChoiceOption(id=uuid4().hex, index=index, title=item.title, version=version)
        return cls(option, item, score)

    @property
    def line(self):
        option = self.option
        suffix = f"（{option.version}）" if option.version else ""
        return f"{option.index}. 《{option.title}》{suffix}"


@dataclass(frozen=True, repr=False)
class PendingChoices:
    choices: tuple[MaterialChoice, ...]
    expires_at_ms: int
    account: str
    message_ids: frozenset[str]
    live_items: tuple

    def resolve(self, event):
        if event.event_kind == "message_received":
            index = event.primary_text
            if (
                re.fullmatch("[1-9]", index)
                and int(index) <= len(self.choices)
                and all(b.kind in ("text", "quote") for b in event.blocks)
            ):
                return self.choices[int(index) - 1]
            return None
        if event.event_kind != "card_action":
            return None
        data = event.action_context
        if event.action_name:
            if event.action_name not in (
                "material_choice",
                "material_forward.choice",
                "select_material",
            ):
                return None
        elif not data.keys() & {"choice_index", "choiceIndex", "choice_id", "choiceId"}:
            return None
        indices = {str(data[k]) for k in ("choice_index", "choiceIndex", "index") if k in data}
        ids = {str(data[k]) for k in ("choice_id", "choiceId") if k in data}
        targets = {str(data[k]) for k in ("target_id", "targetId", "target") if k in data}
        if not (indices or ids or targets):
            return None
        matches = [
            choice
            for choice in self.choices
            if indices <= {str(choice.option.index)}
            and ids <= {choice.option.id}
            and targets <= {choice.item.target_id}
        ]
        return matches[0] if len(matches) == 1 else None


def _key(event):
    return (
        event.connector_id,
        event.conversation_id,
        event.sender_id,
        event.conversation_type,
        event.trust_zone,
    )


class ChoiceSessions:
    def __init__(self):
        self.pending: dict[tuple, PendingChoices] = {}

    def remember(self, turn):
        ctx, choices = turn.ctx, turn.plan.choices
        self._expire()
        self.discard(ctx.event)
        if len(self.pending) >= 100:
            self.pending.pop(next(iter(self.pending)))
        nodes = {c.item.target_id for c in choices if c.item.source == "live"}
        self.pending[_key(ctx.event)] = PendingChoices(
            choices,
            now_ms() + ctx.ws.reply_plugins.material_forward.options.confirmation_ttl_sec * 1000,
            ctx.account,
            turn.message_ids,
            tuple(row for row in ctx.live_items if row.get("node_id") in nodes),
        )

    def _expire(self):
        now = now_ms()
        for key, session in list(self.pending.items()):
            if session.expires_at_ms <= now:
                self.pending.pop(key)

    def active_options(self, cid, conversation):
        self._expire()
        return {
            c.option.id: session.expires_at_ms
            for key, session in self.pending.items()
            if key[:2] == (cid, conversation)
            for c in session.choices
        }

    def match(self, event):
        self._expire()
        session = self.pending.get(_key(event))
        return session.resolve(event) if session else None

    def take(self, ctx):
        if not (choice := self.match(ctx.event)):
            return None
        session = self.pending.pop(_key(ctx.event))
        if ctx.account != session.account:
            ctx.grant = None
        # Reuse only the selected source metadata. The new turn supplies its own grant.
        item = choice.item
        ctx.live_items = tuple(
            row for row in session.live_items if row.get("node_id") == item.target_id
        )
        ctx.dws_items = ()
        if item.source in ("dws_doc", "dws_drive"):
            ctx.dws_items = (
                {
                    "source": item.source,
                    "node_id": item.target_id,
                    "title": item.title,
                    "extension": item.extension,
                },
            )
        return choice, session

    def discard(self, event):
        self.pending.pop(_key(event), None)

    def cancel(self, cid=None, conversation=None, mid=None, *, history=False):
        for key, session in list(self.pending.items()):
            if (cid and key[0] != cid) or (conversation and key[1] != conversation):
                continue
            if history and not any(c.item.source == "history" for c in session.choices):
                continue
            if (
                not mid
                or mid in session.message_ids
                or any(
                    c.item.kind == "forward_message" and c.item.target_id == mid
                    for c in session.choices
                )
            ):
                self.pending.pop(key)
