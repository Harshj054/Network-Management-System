"""Phase 2 exit condition: each role sees only what it is authorised to see.

   role       events visible    detail        verify / anchor   bulk export
   ---------  ----------------  ------------  ----------------  -----------
   admin      all               full          yes               yes
   auditor    all               full          yes               yes
   operator   own only          full          no                own only
   read-only  own only          withheld      no                no

The handlers are called directly with a constructed User rather than over
HTTP. The permission logic lives in the handler, and driving it this way
avoids standing up a TestClient whose event loop would fight the shared one
these fixtures use. What is not covered here is the dependency that resolves
the user, and that is identical for every role.
"""
import pytest
from fastapi import HTTPException

from app import audit
from app.api.routes.audit import (
    EventFilters,
    export_events_csv,
    get_event,
    list_actors,
    list_events,
    object_history,
    verify,
    write_anchor,
)
from app.core.database import AsyncSessionLocal
from app.models.device import Device
from app.models.user import User

ALICE, BOB = 101, 202


def _user(role: str, uid: int = ALICE, name: str = "alice") -> User:
    return User(id=uid, username=name, role=role, is_active=True, hashed_password="x")


@pytest.fixture
def trail(run):
    """Three events: one by alice, one by bob, one by the system."""
    async def go():
        async with AsyncSessionLocal() as db:
            db.add_all([
                User(id=ALICE, username="alice", role="operator",
                     hashed_password="x", is_active=True),
                User(id=BOB, username="bob", role="operator",
                     hashed_password="x", is_active=True),
            ])
            await db.commit()

            with audit.use_actor(audit.AuditActor(
                type=audit.ACTOR_USER, id=ALICE, name="alice", source_ip="10.0.0.1"
            )):
                db.add(Device(ip_address="10.1.1.1", hostname="alice-box",
                              location="Rack 1"))
                await db.commit()

            with audit.use_actor(audit.AuditActor(
                type=audit.ACTOR_USER, id=BOB, name="bob", source_ip="10.0.0.2"
            )):
                db.add(Device(ip_address="10.1.1.2", hostname="bob-box",
                              location="Rack 2"))
                await db.commit()

            # Unattributed: belongs to nobody, so only full-read roles see it.
            db.add(Device(ip_address="10.1.1.3", hostname="system-box"))
            await db.commit()

    run(go())


def _devices(page):
    """Device hostnames in a page.

    Device labels are "hostname (ip)" -- the registry builds them from both
    fields so a row stays identifiable after a rename. The fixture's own
    User inserts also produce events, so the page is narrowed to devices.
    """
    return {
        e.object_label.split(" ")[0]
        for e in page.events
        if e.object_type == "device"
    }


def _device_event(page, hostname):
    return next(
        e for e in page.events
        if e.object_type == "device" and e.object_label.startswith(hostname)
    )


def _page(run, role, uid=ALICE, name="alice", **kw):
    async def go():
        async with AsyncSessionLocal() as db:
            return await list_events(
                before_seq=None, limit=100, filters=EventFilters(**kw),
                db=db, current_user=_user(role, uid, name),
            )

    return run(go())


# ─────────────────────────────── visibility ────────────────────────────────


@pytest.mark.parametrize("role", ["admin", "auditor"])
def test_full_read_roles_see_every_event(run, trail, role):
    page = _page(run, role)
    assert {"alice-box", "bob-box", "system-box"} <= _devices(page)
    assert page.restricted_to_self is False


@pytest.mark.parametrize("role", ["operator", "read-only"])
def test_restricted_roles_see_only_their_own_events(run, trail, role):
    page = _page(run, role)
    assert page.restricted_to_self is True
    assert _devices(page) == {"alice-box"}
    # The flag is what lets the UI say "showing only your own activity"
    # instead of implying the trail is this short.
    assert all(e.actor_id == ALICE for e in page.events)


def test_a_restricted_role_cannot_see_another_users_events_by_filtering(
    run, trail
):
    """The scope is a WHERE clause, not a default.

    Passing actor_id for someone else must narrow the already-scoped set, not
    widen it -- otherwise the restriction is advisory.
    """
    page = _page(run, "operator", actor_id=BOB)
    assert page.events == []


def test_a_restricted_role_cannot_fetch_another_users_event_by_seq(run, trail):
    admin_page = _page(run, "admin")
    bob_seq = _device_event(admin_page, "bob-box").seq

    async def go():
        async with AsyncSessionLocal() as db:
            return await get_event(seq=bob_seq, db=db,
                                   current_user=_user("operator"))

    with pytest.raises(HTTPException) as exc:
        run(go())
    # 404 rather than 403: a 403 would confirm the event exists, which is
    # itself information about what another user did.
    assert exc.value.status_code == 404


def test_object_history_is_scoped_too(run, trail):
    """The drill-down is a second way in; it must not be a way around."""
    admin_page = _page(run, "admin")
    bob = _device_event(admin_page, "bob-box")

    async def go(role):
        async with AsyncSessionLocal() as db:
            return await object_history(
                object_type="device", object_id=bob.object_id, limit=50,
                db=db, current_user=_user(role),
            )

    assert run(go("admin"))
    assert run(go("operator")) == []


def test_actor_list_is_scoped_too(run, trail):
    """Otherwise the filter dropdown enumerates every user to everyone."""
    async def go(role):
        async with AsyncSessionLocal() as db:
            return await list_actors(since=None, db=db,
                                     current_user=_user(role))

    names = {a.actor_name for a in run(go("admin"))}
    assert {"alice", "bob"} <= names

    restricted = run(go("operator"))
    assert {a.actor_name for a in restricted} == {"alice"}


# ──────────────────────────────── detail ───────────────────────────────────


@pytest.mark.parametrize("role", ["admin", "auditor", "operator"])
def test_detail_is_visible_to_everyone_except_read_only(run, trail, role):
    page = _page(run, role)
    own = _device_event(page, "alice-box")
    assert own.detail["values"]["location"] == "Rack 1"


def test_read_only_sees_the_fact_but_not_the_content(run, trail):
    page = _page(run, "read-only")
    event = _device_event(page, "alice-box")
    # The fact and the subject stay visible -- "you changed this device" is
    # not sensitive.
    assert event.action == "device.create"
    assert event.object_label == "alice-box (10.1.1.1)"
    assert event.actor_name == "alice"
    # The before/after payload does not.
    assert "_withheld" in event.detail
    assert "values" not in event.detail
    assert "Rack 1" not in str(event.detail)


def test_read_only_detail_is_withheld_on_the_single_event_route_too(run, trail):
    page = _page(run, "read-only")
    seq = page.events[0].seq

    async def go():
        async with AsyncSessionLocal() as db:
            return await get_event(seq=seq, db=db,
                                   current_user=_user("read-only"))

    assert "_withheld" in run(go()).detail


# ───────────────────────────── chain operations ────────────────────────────


@pytest.mark.parametrize("role", ["admin", "auditor"])
def test_verify_is_allowed_for_full_read_roles(run, trail, role):
    async def go():
        async with AsyncSessionLocal() as db:
            return await verify(request=None, db=db,
                                current_user=_user(role))

    result = run(go())
    assert result.ok
    # The response carries its own limits so a caller cannot honestly present
    # `ok` as proof of completeness.
    assert "missing from the end" in result.does_not_prove


@pytest.mark.parametrize("role", ["operator", "read-only"])
def test_verify_and_anchor_are_refused_to_restricted_roles(run, trail, role):
    async def go(fn):
        async with AsyncSessionLocal() as db:
            if fn is verify:
                return await verify(request=None, db=db,
                                    current_user=_user(role))
            return await write_anchor(db=db, current_user=_user(role))

    for fn in (verify, write_anchor):
        with pytest.raises(HTTPException) as exc:
            run(go(fn))
        assert exc.value.status_code == 403


# ──────────────────────────────── export ───────────────────────────────────


def _csv(run, role, uid=ALICE, **kw):
    async def go():
        async with AsyncSessionLocal() as db:
            resp = await export_events_csv(
                filters=EventFilters(**kw), db=db,
                current_user=_user(role, uid),
            )
            return resp, b"".join([chunk async for chunk in resp.body_iterator])

    return run(go())


@pytest.mark.parametrize("role", ["admin", "auditor"])
def test_export_contains_every_event_for_full_read_roles(run, trail, role):
    resp, body = _csv(run, role)
    text = body.decode()
    assert "alice-box" in text and "bob-box" in text and "system-box" in text
    assert resp.headers["X-Audit-Export-Rows"] == str(len(text.strip().splitlines()) - 1)


def test_export_is_scoped_for_an_operator(run, trail):
    _, body = _csv(run, "operator")
    text = body.decode()
    assert "alice-box" in text
    assert "bob-box" not in text


def test_export_is_refused_to_read_only(run, trail):
    """Refused, not stripped.

    A paginated read of one's own events is a different act from pulling the
    set down as a file, and the second is the one that shows up in
    exfiltration.
    """
    with pytest.raises(HTTPException) as exc:
        _csv(run, "read-only")
    assert exc.value.status_code == 403


def test_taking_an_export_is_itself_recorded(run, trail, events):
    before = len(events())
    _csv(run, "admin")
    after = events()
    assert len(after) == before + 1
    rec = after[-1]
    assert rec.action == "audit.export"
    assert rec.detail["rows"] == before
    assert rec.detail["scope"] == "all events"
    # Pins the file to the chain state it was taken from.
    assert rec.detail["chain_head_seq"] == before


def test_export_records_the_filter_it_honoured(run, trail, events):
    _csv(run, "admin", action="device.create", outcome="success")
    rec = events()[-1]
    assert rec.detail["filters"] == {
        "action": "device.create", "outcome": "success",
    }


def test_oversized_export_is_refused_rather_than_truncated(
    run, trail, monkeypatch
):
    """A file cut off at the cap, with nothing in it to say so, is a
    misleading document -- and misleading documents are the thing this
    feature exists to prevent."""
    import app.api.routes.audit as mod

    monkeypatch.setattr(mod, "MAX_EXPORT_ROWS", 1)
    with pytest.raises(HTTPException) as exc:
        _csv(run, "admin")
    assert exc.value.status_code == 413
    assert "refused rather than truncated" in exc.value.detail
