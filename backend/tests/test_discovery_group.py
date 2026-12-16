"""Tests for assigning discovery results to a group."""
import asyncio

import pytest

from app.schemas.topology import ScanRequest
from discovery_worker import _pin_devices_to_group


@pytest.fixture(autouse=True)
def clean():
    """Pure helpers; shadow the audit suite's database fixture."""
    yield


@pytest.fixture(autouse=True)
def isolated_anchors():
    yield


class _Entry:
    def __init__(self, device_id, group_id):
        self.device_id = device_id
        self.group_id = group_id


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def scalars(self):
        return self.rows


class _Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.added = []

    async def execute(self, *args, **kwargs):
        return _Result(self.responses.pop(0))

    def add(self, obj):
        self.added.append(obj)


def test_scan_request_accepts_group_id():
    request = ScanRequest(subnet="10.0.0.0/30", group_id=7)
    assert request.group_id == 7


def test_pin_devices_adds_missing_and_moves_existing():
    already = _Entry(1, 9)
    elsewhere = _Entry(2, 4)
    session = _Session([
        [],                       # advisory lock
        [1, 2, 3],                # device ids by address
        [already, elsewhere],     # existing pinned entries
    ])

    added, moved = asyncio.run(
        _pin_devices_to_group(session, ["10.0.0.1", "10.0.0.2", "10.0.0.3"], 9)
    )

    assert (added, moved) == (1, 1)
    assert already.group_id == 9
    assert elsewhere.group_id == 9
    assert [(e.device_id, e.group_id) for e in session.added] == [(3, 9)]
