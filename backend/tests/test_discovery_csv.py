"""Validation for the Discovery CSV upload option."""
import pytest

from app.core.membership import check_scan_method, expand_scan_targets
from app.schemas.topology import ScanRequest


@pytest.fixture(autouse=True)
def clean():
    """Pure helpers; shadow the audit suite's database fixture."""
    yield


@pytest.fixture(autouse=True)
def isolated_anchors():
    yield


def test_csv_method_accepts_plain_addresses():
    check_scan_method("csv", "10.0.0.1\n10.0.0.2")
    assert expand_scan_targets("10.0.0.1\n10.0.0.2") == ["10.0.0.1", "10.0.0.2"]


def test_csv_method_rejects_a_header_or_subnet():
    with pytest.raises(ValueError, match="not a valid IP address"):
        check_scan_method("csv", "ip\n10.0.0.1")
    with pytest.raises(ValueError, match="Every CSV line"):
        check_scan_method("csv", "10.0.0.0/24")


def test_scan_request_accepts_targets_list():
    request = ScanRequest(method="csv", targets=["10.0.0.1", "10.0.0.2"], subnet=None)
    assert request.targets == ["10.0.0.1", "10.0.0.2"]
    assert request.subnet is None
