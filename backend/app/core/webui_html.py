"""HTML rewrites for device pages shown in the NMS web UI viewer.

Kept apart from the proxy transport so the rewrite can be tested without an
HTTP client, Redis, or a device.
"""
import gzip
import re
import zlib

HTML_TYPES = {"text/html", "application/xhtml+xml"}
REWRITTEN_DROP_HEADERS = {"content-encoding", "etag", "last-modified", "vary"}

# FortiGate's logout and login pages navigate with top.location, which the
# viewer's iframe sandbox blocks. Keep those jumps inside the frame.
_TOP_LOCATION = re.compile(rb"(?<![\w.])top\.location\b")


def rewrite_html(body: bytes) -> bytes:
    """Turn top.location jumps into frame-local navigation."""
    return _TOP_LOCATION.sub(b"window.location", body)


def decompress(body: bytes, encoding: str) -> bytes | None:
    """Return the plain body, or None when it cannot be decoded safely."""
    try:
        if encoding == "gzip":
            return gzip.decompress(body)
        if encoding == "deflate":
            for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
                try:
                    return zlib.decompress(body, wbits)
                except zlib.error:
                    continue
    except (OSError, EOFError, zlib.error):
        pass
    return None
