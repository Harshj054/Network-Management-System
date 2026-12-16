"""User-defined inventory fields (Task 6.1, RFP #1).

Definitions are rows in ``custom_field_definitions``; values sit in
``devices.attributes["custom"]`` as ``{key: value}``. The poller rewrites
the rest of ``attributes`` on every fingerprint, so every writer goes through
:func:`merge_vendor_attrs`, which keeps the ``custom`` namespace intact.

CSV imports map headers onto three kinds of target:
  * ``ip``            the address (required)
  * a standard field  display_name, hostname, location, device_type, latitude,
                      longitude, site
  * ``cf:<key>``      a custom field
"""
import ipaddress
import re
from datetime import date

CUSTOM = "custom"
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
FIELD_TYPES = ("text", "number", "boolean", "date", "choice")
MAX_VALUE_LEN = 500

STANDARD_FIELDS = {
    "display_name": ("display name", "name", "device name", "display_name"),
    "hostname": ("hostname", "host", "host name"),
    "location": ("location", "loc"),
    "device_type": ("device type", "type", "device_type", "role"),
    "latitude": ("latitude", "lat"),
    "longitude": ("longitude", "lon", "lng", "long"),
    "site": ("site", "site name"),
}
IP_HEADERS = ("ip", "ip address", "ip_address", "address", "ipaddress", "host ip", "management ip")
DEVICE_TYPES = {"router", "switch", "access_point", "firewall", "server", "pc", "phone",
                "printer", "other"}
_TRUE = {"true", "yes", "y", "1", "on"}
_FALSE = {"false", "no", "n", "0", "off"}


def norm_header(h: str) -> str:
    return re.sub(r"[\s_\-]+", " ", (h or "").strip().lower())


def slug(label: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (label or "").strip().lower()).strip("_")
    if not s or not s[0].isalpha():
        s = f"f_{s}" if s else "field"
    return s[:48]


def merge_vendor_attrs(old: dict | None, new: dict | None) -> dict:
    """Vendor facts replace the old ones; the custom namespace is kept."""
    out = {k: v for k, v in (new or {}).items() if k != CUSTOM}
    kept = (old or {}).get(CUSTOM)
    if isinstance(kept, dict) and kept:
        out[CUSTOM] = kept
    return out


def vendor_attrs(attrs: dict | None) -> dict[str, str]:
    """attributes without the custom namespace, as display strings."""
    return {k: v if isinstance(v, str) else str(v)
            for k, v in (attrs or {}).items() if k != CUSTOM and v is not None}


def coerce(defn, raw):
    """Validate one value against its definition. None or "" clears it.

    Raises ValueError with a message fit for a person.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    t = defn.field_type
    if t == "number":
        try:
            v = float(str(raw).strip().replace(",", ""))
        except ValueError:
            raise ValueError(f"{defn.label}: {raw!r} is not a number")
        if v != v or v in (float("inf"), float("-inf")):
            raise ValueError(f"{defn.label}: {raw!r} is not a number")
        return int(v) if v.is_integer() else v
    if t == "boolean":
        if isinstance(raw, bool):
            return raw
        s = str(raw).strip().lower()
        if s in _TRUE:
            return True
        if s in _FALSE:
            return False
        raise ValueError(f"{defn.label}: {raw!r} is not yes or no")
    if t == "date":
        try:
            return date.fromisoformat(str(raw).strip()[:10]).isoformat()
        except ValueError:
            raise ValueError(f"{defn.label}: {raw!r} is not a date (YYYY-MM-DD)")
    s = str(raw).strip()
    if len(s) > MAX_VALUE_LEN:
        raise ValueError(f"{defn.label}: longer than {MAX_VALUE_LEN} characters")
    if t == "choice":
        choices = list(defn.choices or [])
        match = next((c for c in choices if c.lower() == s.lower()), None)
        if match is None:
            raise ValueError(f"{defn.label}: {s!r} is not one of {', '.join(choices)}")
        return match
    return s


def set_custom(device, values: dict) -> dict:
    """Apply already-coerced {key: value-or-None}; returns {key: (old, new)} changes."""
    attrs = dict(device.attributes or {})
    custom = dict(attrs.get(CUSTOM) or {})
    changes = {}
    for key, value in values.items():
        old = custom.get(key)
        if value is None:
            if key in custom:
                custom.pop(key)
                changes[key] = (old, None)
        elif old != value:
            custom[key] = value
            changes[key] = (old, value)
    if changes:
        if custom:
            attrs[CUSTOM] = custom
        else:
            attrs.pop(CUSTOM, None)
        device.attributes = attrs
    return changes


def suggest_mapping(headers: list[str], defs) -> dict[str, str | None]:
    """{header: target} for a CSV header row; None means "ignore"."""
    by_alias: dict[str, str] = {}
    for d in defs:
        for alias in [d.key, d.label, *(d.csv_aliases or [])]:
            by_alias.setdefault(norm_header(alias), f"cf:{d.key}")
    out: dict[str, str | None] = {}
    taken: set[str] = set()
    for h in headers:
        n = norm_header(h)
        target = None
        if n in {norm_header(x) for x in IP_HEADERS}:
            target = "ip"
        else:
            for field, aliases in STANDARD_FIELDS.items():
                if n in {norm_header(a) for a in aliases}:
                    target = field
                    break
            if target is None:
                target = by_alias.get(n)
        if target in taken:
            target = None
        if target:
            taken.add(target)
        out[h] = target
    return out


def valid_ip(value: str) -> str | None:
    try:
        return str(ipaddress.ip_address((value or "").strip()))
    except ValueError:
        return None


def parse_standard(field: str, raw):
    """Coerce a standard column value; None clears/ignores. Raises ValueError."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    s = str(raw).strip()
    if field in ("latitude", "longitude"):
        try:
            v = float(s)
        except ValueError:
            raise ValueError(f"{field}: {s!r} is not a number")
        limit = 90 if field == "latitude" else 180
        if not -limit <= v <= limit:
            raise ValueError(f"{field}: {v} is outside ±{limit}")
        return v
    if field == "device_type":
        v = s.lower().replace(" ", "_")
        if v not in DEVICE_TYPES:
            raise ValueError(f"device_type: {s!r} is not one of {', '.join(sorted(DEVICE_TYPES))}")
        return v
    return s[:255]
