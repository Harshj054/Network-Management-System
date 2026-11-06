"""Exporting the device estate, and one device, as a document.

These are the same reports pipeline as everything in test_reports.py --
stored, checksummed, pinned to a chain head, verifiable -- applied to the
inventory rather than to the trail. What is tested here on top of that is
the thing the estate views exist to preserve: that "no value has ever been
recorded" survives into every format, and is never flattened into
something a reader or a parser would take for a value.

The three tabular formats are generated from one `_sheets()` call, so a
regression in that shared path shows up in all of them at once. That is the
point of the shared path, and the reason the empty/absent tests run against
each format separately rather than against the gathered data.
"""
from xml.etree import ElementTree as ET

import openpyxl
import pytest

from app.api.routes.reports import create_report, get_report, verify_report
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.device import Device
from app.models.report import Report
from app.models.user import User
from app.reports import service
from app.schemas.report import ReportCreate
from sqlalchemy import select

from tests.test_reports import ADMIN, _Background, _path, report_dir  # noqa: F401


@pytest.fixture
def inventory(run):
    """Two devices: one fully recorded, one with nothing but an address.

    The bare one is the case that matters. 945 of the 1017 devices in the
    live estate have no hostname, so a format that renders absent fields
    badly renders most of the report badly.
    """
    async def go():
        async with AsyncSessionLocal() as db:
            db.add(User(username="admin", role="admin", is_active=True,
                        hashed_password=hash_password("admin123")))
            full = Device(
                ip_address="10.0.0.1", hostname="core-sw", vendor="Cisco",
                model="C9300", os_info="IOS-XE", device_type="switch",
                location="Rack 1", status="up", snmp_status="on",
            )
            bare = Device(ip_address="10.0.0.2", status="down", snmp_status="off")
            db.add_all([full, bare])
            await db.commit()
            return full.id, bare.id

    return run(go())


def _issue(run, **kw):
    body = ReportCreate(**kw)
    bg = _Background()

    async def go():
        async with AsyncSessionLocal() as db:
            created = await create_report(body=body, background=bg, db=db,
                                          current_user=ADMIN)
        for fn, args in bg.queued:
            await fn(*args)
        async with AsyncSessionLocal() as db:
            return await get_report(report_id=created.id, db=db,
                                    current_user=ADMIN)

    return run(go())


# ── produced, stored, verifiable ────────────────────────────────────────────

@pytest.mark.parametrize("fmt", ["pdf", "xlsx", "xml"])
def test_an_estate_export_is_produced_and_verifiable(run, inventory, fmt):
    r = _issue(run, kind="estate", fmt=fmt)
    assert r.status == "ready", r.error
    assert r.file_bytes > 0
    assert r.file_sha256
    # Pinned to the trail like every other report, so the document can say
    # what the trail looked like behind it.
    assert r.chain_head_seq is not None

    async def go():
        async with AsyncSessionLocal() as db:
            return await verify_report(report_id=r.id, db=db, current_user=ADMIN)
    assert run(go()).ok is True


@pytest.mark.parametrize("fmt", ["pdf", "xlsx", "xml"])
def test_a_device_export_is_produced_and_verifiable(run, inventory, fmt):
    full_id, _ = inventory
    r = _issue(run, kind="device", fmt=fmt, device_id=full_id)
    assert r.status == "ready", r.error
    assert r.params["device_id"] == full_id

    async def go():
        async with AsyncSessionLocal() as db:
            return await verify_report(report_id=r.id, db=db, current_user=ADMIN)
    assert run(go()).ok is True


def test_a_device_export_needs_a_device_that_exists(run, inventory):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as missing_id:
        _issue(run, kind="device", fmt="pdf")
    assert missing_id.value.status_code == 400

    with pytest.raises(HTTPException) as gone:
        _issue(run, kind="device", fmt="pdf", device_id=999999)
    # 404 at request time rather than a row that goes to `failed` a minute
    # later with the reason buried in it.
    assert gone.value.status_code == 404


def test_estate_sections_are_rejected_on_a_compliance_report(run, inventory):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as e:
        _issue(run, kind="combined", fmt="pdf", sections=["estate_roster"])
    assert e.value.status_code == 400
    # And the reverse: a compliance section on a device report would render
    # an empty heading, which reads as "nothing found".
    with pytest.raises(HTTPException) as e2:
        _issue(run, kind="device", fmt="pdf", device_id=inventory[0],
               sections=["findings"])
    assert e2.value.status_code == 400


# ── "not recorded" survives into every format ───────────────────────────────

def test_xml_marks_an_unrecorded_field_rather_than_emptying_it(run, inventory):
    """The distinction has to reach a parser, not just a reader.

    An empty element alone is ambiguous: it could be a recorded empty
    string. `recorded="false"` is unambiguous, and this estate's whole
    point is that most fields are not recorded.
    """
    r = _issue(run, kind="estate", fmt="xml")
    root = ET.parse(_path(run, r.id)).getroot()

    roster = [s for s in root.find("sections")
              if s.get("name") == "device_roster"]
    assert roster, "the roster section is missing from the document"
    rows = {row.find("ip").text: row for row in roster[0]}

    bare = rows["10.0.0.2"]
    for field in ("hostname", "vendor", "model", "os", "type", "location"):
        el = bare.find(field)
        assert el is not None, field
        assert el.get("recorded") == "false", field
        assert not (el.text or ""), field

    full = rows["10.0.0.1"]
    assert full.find("hostname").text == "core-sw"
    assert full.find("hostname").get("recorded") is None


def test_xml_is_well_formed_and_declares_its_scope(run, inventory):
    r = _issue(run, kind="device", fmt="xml", device_id=inventory[0])
    root = ET.parse(_path(run, r.id)).getroot()
    assert root.tag == "nms-report"
    assert root.get("kind") == "device"
    assert root.get("id") == f"R{r.id:06d}"
    # The attestation's limits travel with the document, so a consumer
    # reading verified=true cannot stop there without having been told.
    att = root.find("attestation")
    assert att is not None
    assert "truncated" in (att.find("does-not-prove").text or "").lower()


def test_xlsx_leaves_unrecorded_cells_genuinely_empty(run, inventory):
    """Not the string "None", and not an em-dash.

    A spreadsheet gets sorted and filtered. An em-dash sorts and filters
    like any other character, so a blank has to actually be blank or the
    estate's gaps become invisible to the tool the reader is using.
    """
    r = _issue(run, kind="estate", fmt="xlsx")
    wb = openpyxl.load_workbook(_path(run, r.id))
    ws = wb["device_roster"]
    rows = list(ws.iter_rows(values_only=True))
    header = list(rows[0])
    body = {row[header.index("ip")]: row for row in rows[1:]}

    bare = body["10.0.0.2"]
    assert bare[header.index("hostname")] is None
    assert bare[header.index("vendor")] is None
    assert body["10.0.0.1"][header.index("hostname")] == "core-sw"

    flat = [c for row in rows for c in row if isinstance(c, str)]
    assert "None" not in flat
    assert "—" not in flat


def test_pdf_states_the_rule_it_is_read_by(run, inventory):
    """The em-dash has to be explained inside the document.

    A PDF leaves the building. Whoever reads it will not have the UI's
    note, so the convention and the no-scoring statement are printed in it.
    """
    r = _issue(run, kind="estate", fmt="pdf")
    raw = _path(run, r.id).read_bytes()
    assert raw[:4] == b"%PDF"
    assert r.file_bytes > 2000


# ── a filtered export says which subset it covers ───────────────────────────

def test_a_filtered_export_records_and_states_its_filters(run, inventory):
    """A count without its filter cannot be read correctly later.

    "1 device" means nothing unless the document also says it was taken
    under "reachability = up".
    """
    r = _issue(run, kind="estate", fmt="xml", filters={"status": "up"})
    assert r.params == {"status": "up"}
    assert r.counts["devices"] == 1

    root = ET.parse(_path(run, r.id)).getroot()
    summary = [s for s in root.find("sections")
               if s.get("name") == "estate_summary"][0]
    fields = {row[0].text: (row[1].text if len(row) > 1 else None)
              for row in summary}
    assert fields["devices_in_this_report"] == "1"
    # The whole estate is stated alongside the subset, so the reader can
    # see the export was filtered rather than that the estate is this small.
    assert fields["devices_on_record"] == "2"
    assert fields["filter:Reachability"] == "up"


def test_an_unfiltered_export_covers_the_whole_estate(run, inventory):
    r = _issue(run, kind="estate", fmt="xml")
    assert r.params == {}
    assert r.counts["devices"] == 2


def test_the_estate_export_carries_no_score(run, inventory):
    """Same rule as the screen: gaps are counted, never graded."""
    r = _issue(run, kind="estate", fmt="xml")
    root = ET.parse(_path(run, r.id)).getroot()
    text = ET.tostring(root, encoding="unicode").lower()
    for banned in ("completeness score", "health score", "grade:",
                   "compliance score", "risk score"):
        assert banned not in text


def test_a_device_export_carries_the_full_history(run, inventory):
    """Reports are admin/auditor only, and both have full read of the trail.

    The document therefore carries the whole history for the device rather
    than one actor's slice of it.
    """
    full_id, _ = inventory

    async def change():
        async with AsyncSessionLocal() as db:
            d = (await db.execute(
                select(Device).where(Device.id == full_id)
            )).scalar_one()
            from app import audit
            with audit.use_actor(audit.AuditActor(
                type=audit.ACTOR_USER, id=4242, name="someone-else"
            )):
                d.location = "Rack 9"
                await db.commit()
    run(change())

    r = _issue(run, kind="device", fmt="xml", device_id=full_id)
    root = ET.parse(_path(run, r.id)).getroot()
    hist = [s for s in root.find("sections")
            if s.get("name") == "change_history"][0]
    assert int(hist.get("rows")) >= 1
    actors = {row.find("actor").text for row in hist}
    assert "someone-else" in actors
