from datetime import datetime

from pydantic import BaseModel


class AuditEventOut(BaseModel):
    seq: int
    occurred_at: datetime
    actor_type: str
    actor_id: int | None
    actor_name: str
    source_ip: str | None
    user_agent: str | None
    action: str
    object_type: str | None
    object_id: str | None
    object_label: str | None
    outcome: str
    detail: dict
    # Exposed so an operator can quote a row's position and fingerprint in a
    # finding, and so the UI can show that the row is part of the chain.
    prev_hash: str
    row_hash: str

    model_config = {"from_attributes": True}


class AuditEventPage(BaseModel):
    """Keyset page, newest first.

    No total count and no offset. The table only grows and is never pruned,
    so OFFSET deep into it degrades without limit, and COUNT(*) over the
    whole trail would be run on every page view.
    """

    events: list[AuditEventOut]
    next_before_seq: int | None = None
    has_more: bool = False
    # True when the caller is only permitted to see their own events, so the
    # UI can say so rather than implying the trail is this short.
    restricted_to_self: bool = False


class ChainStatus(BaseModel):
    event_count: int
    head_seq: int | None
    head_hash: str | None
    head_occurred_at: datetime | None
    genesis_hash: str
    anchors: dict


class VerifyResult(BaseModel):
    ok: bool
    events_checked: int
    head_seq: int | None
    head_hash: str | None
    first_break_seq: int | None = None
    first_break_reason: str | None = None
    # Spelled out in the response, not just in the docs: a caller that shows
    # `ok` as "the trail is complete" is making a claim this check does not
    # support.
    proves: str
    does_not_prove: str
    anchors: dict


class ActionCount(BaseModel):
    action: str
    count: int


class ActorCount(BaseModel):
    """One actor seen in the trail.

    `actor_id` is null for system components and for anonymous attempts, so
    the name is the identity here -- it is the denormalised value stored on
    the row, which is also what survives the user being deleted.
    """

    actor_id: int | None
    actor_name: str
    actor_type: str
    count: int
    last_seen: datetime
