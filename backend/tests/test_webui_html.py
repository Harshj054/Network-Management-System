"""Regression tests for the device-HTML rewrite used by the web UI proxy."""
import gzip
import zlib

import pytest

from app.core.webui_html import decompress, rewrite_html


@pytest.fixture(autouse=True)
def clean():
    """These are pure helpers; shadow the audit suite's database fixture."""
    yield


@pytest.fixture(autouse=True)
def isolated_anchors():
    yield


def test_fortigate_logout_redirect_stays_inside_the_frame():
    logout = b'<script language="javascript">\ntop.location="/login?redir=%2F";\n</script>'
    assert rewrite_html(logout) == logout.replace(b"top.location", b"window.location")


def test_fortigate_login_frame_check_is_neutralised():
    login = b"<script>if (top.location != window.location) top.location.reload();</script>"
    assert rewrite_html(login) == login.replace(b"top.location", b"window.location")


def test_other_expressions_are_not_rewritten():
    original = b'window.top.location.href = "/"; mytop.location = "/";'
    assert rewrite_html(original) == original


def test_compressed_html_is_decoded_before_rewriting():
    body = b'<script>top.location="/login?redir=%2F";</script>'
    assert decompress(gzip.compress(body), "gzip") == body
    assert decompress(zlib.compress(body), "deflate") == body
    assert b"top.location" not in rewrite_html(decompress(gzip.compress(body), "gzip"))


def test_broken_compression_is_left_alone():
    assert decompress(b"not gzip", "gzip") is None
