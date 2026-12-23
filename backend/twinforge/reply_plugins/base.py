"""Trusted extension boundary. Model output is only ever a text draft."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from twinforge.config import PluginConfig, Workspace
from twinforge.connectors.base import EventEnvelope, IMConnector
from twinforge.storage import Audit

from .policy import RecipientGrant

if TYPE_CHECKING:
    from .material_forward.choice_session import MaterialChoice

PluginId = Literal["material_forward", "gif_reply"]
MediaKind = Literal["forward_message", "emotion"]


@dataclass(frozen=True)
class Manifest:
    id: PluginId
    name: str
    description: str
    capabilities: frozenset[str]
    config_schema: type[PluginConfig]
    version: str = "1.0"
    api_version: int = 1


@dataclass(frozen=True)
class PluginAuditRecord:
    """Only controlled codes and counts. Never include source or model data."""

    plugin_id: PluginId
    decision: str
    reason: str
    delivery_kind: str = ""
    candidate_count: int = 0
    filtered_count: int = 0
    eligible_count: int = 0
    top_score: int = 0
    ec_lead: bool = False


@dataclass(frozen=True)
class ReplyPlan:
    audit: PluginAuditRecord
    text: str = ""
    resource: Any = field(default=None, repr=False)
    gif_only: bool = False
    choices: tuple["MaterialChoice", ...] = field(default=(), repr=False)


# References are process-local, single-target capabilities. No deserialization
# path exists in the model schema, workspace, simulator input or management API.
_SEAL = object()


@dataclass(frozen=True, repr=False)
class _ResourceRef:
    seal: object
    target: tuple
    kind: MediaKind
    primary: str
    secondary: str


def _target(event):
    return (
        event.workspace_id,
        event.connector_id,
        event.conversation_id,
        event.sender_id,
        event.message_id,
        event.conversation_type,
    )


@dataclass(frozen=True, repr=False)
class OutboundAction:
    event: EventEnvelope
    kind: MediaKind
    idempotency_key: str
    resource_ref: _ResourceRef

    def resolve(self, connector_id, workspace_id):
        ref = self.resource_ref
        if (
            not isinstance(ref, _ResourceRef)
            or ref.seal is not _SEAL
            or self.event.connector_id != connector_id
            or self.event.workspace_id != workspace_id
            or ref.kind != self.kind
            or ref.target != _target(self.event)
        ):
            raise ValueError("无效的投递引用")
        return ref.primary, ref.secondary


def _mint_action(event, kind, key, primary, secondary=""):
    return OutboundAction(
        event, kind, key, _ResourceRef(_SEAL, _target(event), kind, primary, secondary)
    )


@dataclass
class ReplyContext:
    ws: Workspace
    audit: Audit
    conn: IMConnector
    event: EventEnvelope
    batch_id: str
    text: str
    account: str
    grant: RecipientGrant | None
    relation: str
    knowledge: Any = None
    live_items: tuple = ()
    history: str = ""
    ec_text: str = field(default="", repr=False)
    preview: bool = False
    draft: str = ""
    must_reply: tuple = ()
    material_request: bool = False
    context_state: str = "unknown"
    dws_items: tuple[dict, ...] | None = field(default=None, repr=False)


class ReplyPlugin(Protocol):
    manifest: Manifest

    def start(self) -> None: ...
    async def prefetch(self, ctx: ReplyContext, live_kb) -> None: ...
    def prepare(self, ctx: ReplyContext) -> Any: ...
    def plan(self, ctx: ReplyContext, evidence: Any) -> ReplyPlan: ...
    def valid(self, ctx: ReplyContext, plan: ReplyPlan) -> bool: ...
    def stop(self) -> None: ...


class StatelessPlugin:
    def start(self):
        pass

    async def prefetch(self, ctx, live_kb):
        pass

    def stop(self):
        pass
