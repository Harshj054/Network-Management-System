"""Automatic capture: does the trail actually record what changed?"""
from sqlalchemy import select

from app import audit
from app.models.credential import Credential
from app.models.device import Device


def _device(**kw):
    base = dict(ip_address="10.0.0.1", hostname="sw-01", vendor="Cisco",
                location="Rack 4", status="up", snmp_status="on")
    base.update(kw)
    return Device(**base)


def test_create_is_recorded_with_values(run, session, events, as_user):
    async def go():
        db = session()
        with as_user():
            db.add(_device())
            await db.commit()

    run(go())
    evs = events()
    assert len(evs) == 1
    e = evs[0]
    assert e.action == "device.create"
    assert e.actor_type == "user" and e.actor_name == "alice" and e.actor_id == 7
    assert e.source_ip == "10.1.2.3"
    assert e.outcome == "success"
    assert e.object_type == "device"
    assert e.object_label == "sw-01 (10.0.0.1)"
    # The id is only known after the flush; proving it is filled in is the
    # whole reason capture is split across before_flush and after_flush.
    assert e.object_id is not None and e.object_id.isdigit()
    assert e.detail["values"]["location"] == "Rack 4"


def test_update_records_before_and_after(run, session, events, as_user):
    async def go():
        db = session()
        dev = _device()
        db.add(dev)
        await db.commit()
        with as_user():
            dev.location = "Rack 7"
            dev.hostname = "sw-01-renamed"
            await db.commit()

    run(go())
    evs = events()
    assert [e.action for e in evs] == ["device.create", "device.update"]
    changed = evs[1].detail["changed"]
    assert changed["location"] == {"from": "Rack 4", "to": "Rack 7"}
    assert changed["hostname"] == {"from": "sw-01", "to": "sw-01-renamed"}
    # Unchanged fields must not appear, or every edit reads as a rewrite.
    assert "vendor" not in changed


def test_update_touching_only_unaudited_columns_is_not_an_event(
    run, session, events
):
    """Device.updated_at moves on every write via onupdate.

    If that counted, every poller status write would produce an audit row and
    the trail would be unreadable.
    """
    async def go():
        db = session()
        dev = _device()
        db.add(dev)
        await db.commit()
        dev.updated_at = dev.updated_at.replace(microsecond=0)
        await db.commit()

    run(go())
    assert [e.action for e in events()] == ["device.create"]


def test_setting_a_field_to_its_current_value_is_not_an_event(
    run, session, events
):
    async def go():
        db = session()
        dev = _device()
        db.add(dev)
        await db.commit()
        dev.location = "Rack 4"
        await db.commit()

    run(go())
    assert [e.action for e in events()] == ["device.create"]


def test_delete_records_the_final_state(run, session, events, as_user):
    async def go():
        db = session()
        dev = _device()
        db.add(dev)
        await db.commit()
        with as_user():
            await db.delete(dev)
            await db.commit()

    run(go())
    evs = events()
    assert evs[-1].action == "device.delete"
    # The row is gone from devices; the trail is the only remaining record of
    # what it was, so the values have to be in the event.
    assert evs[-1].detail["values"]["ip_address"] == "10.0.0.1"
    assert evs[-1].object_label == "sw-01 (10.0.0.1)"


def test_credential_link_changes_are_recorded(run, session, events, as_user):
    """PUT /devices/{id} replaces the whole credential list.

    An SNMP profile silently detached as a side effect of attaching an SSH
    one is the change nobody remembers making.
    """
    async def go():
        db = session()
        snmp = Credential(name="snmp-ro", type="snmp_v2c")
        ssh = Credential(name="ssh-core", type="ssh", username="admin")
        dev = _device()
        db.add_all([snmp, ssh, dev])
        await db.commit()

        # Re-selected rather than reused: Device.credentials is lazy="selectin",
        # so it is populated by a query and unloaded on a bare flushed object.
        # Assigning to it then fires a lazy load. This is the path
        # _attach_credentials actually takes in devices.py.
        dev = (await db.execute(
            select(Device).where(Device.id == dev.id)
        )).scalar_one()
        dev.credentials = [snmp]
        await db.commit()

        dev = (await db.execute(
            select(Device).where(Device.id == dev.id)
        )).scalar_one()
        with as_user():
            dev.credentials = [ssh]
            await db.commit()

    run(go())
    links = [e for e in events() if "links" in (e.detail or {})]
    assert links, "expected a link-change event"
    delta = links[-1].detail["links"]["credentials"]
    assert [c["label"] for c in delta["attached"]] == ["ssh-core"]
    assert [c["label"] for c in delta["detached"]] == ["snmp-ro"]


def test_actor_defaults_to_the_component_outside_a_request(
    run, session, events
):
    """Nothing is ever attributed to a human by default."""
    async def go():
        db = session()
        db.add(_device())
        await db.commit()

    run(go())
    e = events()[0]
    assert e.actor_type == "system"
    assert e.actor_name == "system:pytest"
    assert e.actor_id is None


def test_explicit_record_joins_the_callers_transaction(run, session, events):
    async def go():
        db = session()
        await audit.record(
            db, "auth.login.failed",
            actor=audit.anonymous_actor(source_ip="192.0.2.9", claimed="root"),
            outcome=audit.OUTCOME_FAILURE,
            detail={"reason": "bad password"},
        )
        await db.commit()

    run(go())
    e = events()[0]
    assert e.action == "auth.login.failed"
    assert e.actor_type == "anonymous" and e.actor_name == "anonymous:root"
    assert e.outcome == "failure"
    assert e.source_ip == "192.0.2.9"


def test_alert_creation_by_the_poller_is_not_audited(run, session, events, as_user):
    """Threshold alerts are telemetry; only human handling of them is audited."""
    from app.models.active_alert import ActiveAlert

    async def go():
        db = session()
        dev = _device()
        db.add(dev)
        await db.flush()
        alert = ActiveAlert(device_id=dev.id, message="CPU > 90", severity="critical")
        db.add(alert)
        await db.commit()
        return alert

    alert = run(go())
    assert [e.action for e in events()] == ["device.create"]

    # The poller clearing the alert itself is telemetry too, on its own
    # schedule across the whole estate. Observed in production as
    # "alert.update by system:poller", which reads exactly like somebody
    # changed the alert.
    async def auto_resolve():
        db = session()
        merged = await db.merge(alert)
        from datetime import datetime, timezone
        merged.resolved_at = datetime.now(timezone.utc)
        await db.commit()
        return merged

    merged = run(auto_resolve())
    assert [e.action for e in events()] == ["device.create"]

    # An operator acknowledging one is an act, and that request carries a
    # user actor.
    async def ack(obj):
        db = session()
        obj = await db.merge(obj)
        obj.severity = "warning"
        await db.commit()

    with as_user():
        run(ack(merged))
    assert [e.action for e in events()] == ["device.create", "alert.update"]


def test_poller_status_churn_produces_no_events(run, session, events):
    """The regression test that keeps the trail readable.

    poller_worker rewrites status and snmp_status for every device on every
    cycle. With ~1000 devices on a 30-second interval, auditing those columns
    would add thousands of machine-authored rows a day and bury the few that
    a person caused. Availability belongs in metrics, not in the audit.
    """
    async def go():
        db = session()
        dev = _device()
        db.add(dev)
        await db.commit()
        for state in ("down", "up", "down", "up"):
            dev.status = state
            dev.snmp_status = "off" if state == "down" else "on"
            await db.commit()

    run(go())
    assert [e.action for e in events()] == ["device.create"]


def test_poller_enrichment_is_still_recorded(run, session, events):
    """Excluding telemetry must not blind the trail to inventory changes.

    The same poller that writes status also fills in vendor, model and
    os_info from SNMP. Those are facts about what the device *is*, they
    change rarely, and "when did this box start reporting a different OS"
    is a real audit question.
    """
    async def go():
        db = session()
        dev = _device(vendor=None)
        db.add(dev)
        await db.commit()
        dev.vendor = "Cisco"
        dev.os_info = "IOS 15.2"
        await db.commit()

    run(go())
    evs = events()
    assert [e.action for e in evs] == ["device.create", "device.update"]
    assert evs[1].actor_name == "system:pytest"
    assert evs[1].detail["changed"]["os_info"] == {"from": None, "to": "IOS 15.2"}


def test_repeated_install_does_not_double_the_trail(run, session, events):
    """app.models installs capture on import and app.main calls install()
    again in its lifespan. Two live registrations would write every event
    twice, which in an append-only table cannot be cleaned up."""
    audit.install()
    audit.install()

    async def go():
        db = session()
        db.add(_device())
        await db.commit()

    run(go())
    assert len(events()) == 1


def test_service_start_is_recorded_once_per_quiet_window(run, session, events):
    """A crash-looping supervisor must not be able to fill the trail.

    run-backend-v2.sh respins uvicorn three seconds after it exits, and these
    rows are append-only and kept indefinitely -- so a loop would write
    thousands of events a day that nobody could ever remove. Repeats inside
    the window are collapsed; the loop is still visible, just not as a flood.
    """
    from app.main import _record_service_start

    async def go(n):
        db = session()
        for _ in range(n):
            await _record_service_start(db, "test")
            await db.commit()

    run(go(5))
    starts = [e for e in events() if e.action == "service.start"]
    assert len(starts) == 1
    assert starts[0].detail["component"] == "pytest"
    assert starts[0].detail["repeat_suppression_seconds"] == 300
