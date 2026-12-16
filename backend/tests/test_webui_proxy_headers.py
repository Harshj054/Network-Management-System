"""Regression tests for headers the device web UI proxy forwards upstream."""
import pytest

pytest.importorskip("aiohttp")

from webui_proxy import _upstream_headers


class _Request:
    def __init__(self, headers, cookies=None):
        self.headers = headers
        self.cookies = cookies or {}


@pytest.fixture(autouse=True)
def clean():
    """Pure header logic; shadow the audit suite's database fixture."""
    yield


@pytest.fixture(autouse=True)
def isolated_anchors():
    yield


def _session(**overrides):
    session = {"proxy_port": 3100, "up_scheme": "https", "ip": "192.168.2.1", "up_port": 2443}
    session.update(overrides)
    return session


def test_login_post_keeps_content_length():
    request = _Request({"Content-Type": "text/plain", "Content-Length": "42", "Host": "nms:3100"})
    out = _upstream_headers(request, _session())
    assert out["Content-Length"] == "42"
    assert "Transfer-Encoding" not in out
    assert out["Host"] == "192.168.2.1:2443"


def test_device_cookies_are_unprefixed_and_auth_cookie_is_dropped():
    request = _Request({"Cookie": 'nmsw3100_c_APSCOOKIE="abc"; nmsw3100_auth=token'})
    out = _upstream_headers(request, _session())
    assert out["Cookie"] == 'APSCOOKIE="abc"'


def test_quoted_cookie_values_are_preserved():
    request = _Request({
        "Cookie": 'nmsw3100_c_APSCOOKIE="Era%3D0"; nmsw3100_c_ccsrftoken_2443="ABC"',
    })
    out = _upstream_headers(request, _session())
    assert out["Cookie"] == 'APSCOOKIE="Era%3D0"; ccsrftoken_2443="ABC"'


def test_cookie_values_may_contain_equals():
    request = _Request({"Cookie": 'nmsw3100_c_foo="a=b"; nmsw3100_c_bar=baz'})
    out = _upstream_headers(request, _session())
    assert out["Cookie"] == 'foo="a=b"; bar=baz'


def test_other_ports_cookies_are_not_forwarded():
    request = _Request({"Cookie": "nmsw3101_c_foo=bar; nmsw3100_c_baz=qux"})
    out = _upstream_headers(request, _session())
    assert out["Cookie"] == "baz=qux"
