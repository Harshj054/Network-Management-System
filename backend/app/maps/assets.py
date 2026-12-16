"""Uploaded diagram images (Task 7.1): validated, re-encoded, stored on disk.

Only raster images are accepted (PNG, JPEG, GIF, WebP), recognised by their
bytes rather than their name or declared type, opened with Pillow, checked
for size, and re-encoded: PNG for anything with transparency or a palette,
JPEG otherwise. Re-encoding drops metadata and anything appended to the file
(polyglots, scripts in comments). SVG is refused: it can carry script, and
vendor icons are covered by the built-in stencils. Files are named by their
SHA-256 under storage/map_assets/ and served with nosniff and a CSP that
forbids everything but the image itself.
"""
import hashlib
import io
import os
from pathlib import Path

MAX_BYTES = int(os.environ.get("MAP_ASSET_MAX_BYTES", str(4 * 1024 * 1024)))
MAX_PIXELS = 4096 * 4096
MAX_SIDE = 4096
_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "PNG"),
    (b"\xff\xd8\xff", "JPEG"),
    (b"GIF87a", "GIF"),
    (b"GIF89a", "GIF"),
)


def asset_dir() -> Path:
    root = Path(__file__).resolve().parents[2]
    return Path(os.environ.get("MAP_ASSET_DIR", root / "storage" / "map_assets"))


def sniff(data: bytes) -> str | None:
    for magic, fmt in _MAGIC:
        if data.startswith(magic):
            return fmt
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "WEBP"
    return None


def process(data: bytes) -> dict:
    """Validate and re-encode. Returns {"bytes", "content_type", "ext", "width", "height"}.

    Raises ValueError with a message fit for a person.
    """
    if not data:
        raise ValueError("The file is empty")
    if len(data) > MAX_BYTES:
        raise ValueError(f"Images are limited to {MAX_BYTES // (1024 * 1024)} MB")
    fmt = sniff(data)
    if fmt is None:
        head = data[:256].lstrip().lower()
        if head.startswith(b"<?xml") or b"<svg" in head:
            raise ValueError("SVG images are not accepted; use PNG, JPEG, GIF or WebP")
        raise ValueError("Not a PNG, JPEG, GIF or WebP image")
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()
        img = Image.open(io.BytesIO(data))
        if (img.format or "").upper() != fmt:
            raise ValueError("The file's contents do not match its image type")
        w, h = img.size
        if w < 1 or h < 1 or w > MAX_SIDE or h > MAX_SIDE:
            raise ValueError(f"Images may be at most {MAX_SIDE}×{MAX_SIDE} pixels")
        img.seek(0)
        img = ImageOps.exif_transpose(img)
        alpha = img.mode in ("RGBA", "LA", "P", "PA") or "transparency" in img.info
        out = io.BytesIO()
        if fmt == "JPEG" and not alpha:
            img.convert("RGB").save(out, "JPEG", quality=90, optimize=True)
            ctype, ext = "image/jpeg", "jpg"
        else:
            img.convert("RGBA").save(out, "PNG", optimize=True)
            ctype, ext = "image/png", "png"
    except ValueError:
        raise
    except Exception:
        raise ValueError("The image could not be read")
    return {"bytes": out.getvalue(), "content_type": ctype, "ext": ext,
            "width": img.size[0], "height": img.size[1]}


def store(processed: dict) -> tuple[str, str]:
    """Write once by content hash. Returns (filename, sha256)."""
    digest = hashlib.sha256(processed["bytes"]).hexdigest()
    name = f"{digest}.{processed['ext']}"
    d = asset_dir()
    d.mkdir(parents=True, exist_ok=True)
    path = d / name
    if not path.exists():
        tmp = d / f".{name}.tmp"
        tmp.write_bytes(processed["bytes"])
        os.replace(tmp, path)
    return name, digest


def path_for(filename: str) -> Path | None:
    # Names are ours (hex digest + ext); refuse anything else.
    import re
    if not re.fullmatch(r"[0-9a-f]{64}\.(png|jpg)", filename or ""):
        return None
    p = asset_dir() / filename
    return p if p.is_file() else None
