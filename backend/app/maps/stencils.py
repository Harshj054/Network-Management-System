"""Built-in vendor stencils for the diagram builder (Task 7.1, RFP #32).

Each stencil is a small, self-contained SVG generated here from fixed
templates, so nothing user-supplied is ever rendered as SVG. The UI shows
them as <img src="data:image/svg+xml,..."> and stores only the key.
"""
from functools import lru_cache
from xml.sax.saxutils import escape

VENDORS = {
    "generic": ("Generic", "#475569"),
    "cisco": ("Cisco", "#049fd9"),
    "juniper": ("Juniper", "#84b135"),
    "fortinet": ("Fortinet", "#da291c"),
    "aruba": ("Aruba / HPE", "#ff8300"),
    "paloalto": ("Palo Alto", "#fa582d"),
    "mikrotik": ("MikroTik", "#293239"),
    "microsoft": ("Microsoft", "#0078d4"),
    "vmware": ("VMware", "#607078"),
}

# Glyphs drawn in a 64x64 box, white on the vendor colour.
GLYPHS = {
    "router": ('<circle cx="32" cy="32" r="26" fill="{c}"/>'
               '<path d="M20 26h18l-5-5M44 38H26l5 5M32 14v12M32 50V38" stroke="#fff" '
               'stroke-width="3.5" fill="none" stroke-linecap="round" stroke-linejoin="round"/>'),
    "switch": ('<rect x="6" y="18" width="52" height="28" rx="4" fill="{c}"/>'
               '<path d="M16 27h26l-5-4M48 37H22l5 4" stroke="#fff" stroke-width="3.5" '
               'fill="none" stroke-linecap="round" stroke-linejoin="round"/>'),
    "firewall": ('<rect x="8" y="12" width="48" height="40" rx="3" fill="{c}"/>'
                 '<path d="M8 25h48M8 38h48M24 12v13M40 25v13M24 38v14" stroke="#fff" stroke-width="3"/>'),
    "server": ('<rect x="16" y="6" width="32" height="52" rx="3" fill="{c}"/>'
               '<path d="M22 18h20M22 28h20M22 38h20" stroke="#fff" stroke-width="3"/>'
               '<circle cx="40" cy="49" r="3" fill="#fff"/>'),
    "access_point": ('<circle cx="32" cy="44" r="6" fill="{c}"/>'
                     '<path d="M20 32a17 17 0 0 1 24 0M13 24a27 27 0 0 1 38 0" stroke="{c}" '
                     'stroke-width="4.5" fill="none" stroke-linecap="round"/>'),
    "load_balancer": ('<rect x="6" y="18" width="52" height="28" rx="14" fill="{c}"/>'
                      '<path d="M18 32h10l8-8h10M36 40h10M28 32l8 8" stroke="#fff" stroke-width="3" fill="none"/>'),
    "storage": ('<ellipse cx="32" cy="16" rx="22" ry="8" fill="{c}"/>'
                '<path d="M10 16v32c0 4.4 9.8 8 22 8s22-3.6 22-8V16" fill="{c}"/>'
                '<path d="M10 28c0 4.4 9.8 8 22 8s22-3.6 22-8M10 40c0 4.4 9.8 8 22 8s22-3.6 22-8" '
                'stroke="#fff" stroke-width="2.5" fill="none"/>'),
    "pc": ('<rect x="8" y="10" width="48" height="32" rx="3" fill="{c}"/>'
           '<rect x="13" y="15" width="38" height="22" fill="#fff" opacity=".85"/>'
           '<path d="M24 52h16M32 42v10" stroke="{c}" stroke-width="4"/>'),
    "phone": ('<rect x="14" y="8" width="36" height="48" rx="5" fill="{c}"/>'
              '<rect x="19" y="13" width="26" height="12" fill="#fff" opacity=".85"/>'
              '<path d="M22 33h4M30 33h4M38 33h4M22 41h4M30 41h4M38 41h4M22 49h4M30 49h4M38 49h4" '
              'stroke="#fff" stroke-width="3"/>'),
    "printer": ('<rect x="18" y="6" width="28" height="16" fill="#fff" stroke="{c}" stroke-width="3"/>'
                '<rect x="6" y="22" width="52" height="24" rx="4" fill="{c}"/>'
                '<rect x="18" y="38" width="28" height="18" fill="#fff" stroke="{c}" stroke-width="3"/>'),
    "cloud": ('<path d="M18 48h30a11 11 0 0 0 1-22 15 15 0 0 0-29-3 12 12 0 0 0-2 25z" fill="{c}"/>'),
    "internet": ('<circle cx="32" cy="32" r="25" fill="{c}"/>'
                 '<path d="M7 32h50M32 7c-9 8-9 42 0 50M32 7c9 8 9 42 0 50M12 18h40M12 46h40" '
                 'stroke="#fff" stroke-width="2.5" fill="none"/>'),
    "wlc": ('<rect x="6" y="26" width="52" height="24" rx="4" fill="{c}"/>'
            '<path d="M22 20a14 14 0 0 1 20 0M16 13a22 22 0 0 1 32 0" stroke="{c}" stroke-width="4" '
            'fill="none" stroke-linecap="round"/><circle cx="32" cy="38" r="4" fill="#fff"/>'),
    "camera": ('<rect x="8" y="20" width="36" height="22" rx="4" fill="{c}"/>'
               '<path d="M44 26l12-6v22l-12-6z" fill="{c}"/><circle cx="26" cy="31" r="6" fill="#fff"/>'),
}
GLYPH_LABELS = {
    "router": "Router", "switch": "Switch", "firewall": "Firewall", "server": "Server",
    "access_point": "Access point", "load_balancer": "Load balancer", "storage": "Storage",
    "pc": "Workstation", "phone": "IP phone", "printer": "Printer", "cloud": "Cloud",
    "internet": "Internet", "wlc": "Wireless controller", "camera": "IP camera",
}
# Which glyphs each vendor offers (generic offers everything).
VENDOR_GLYPHS = {
    "cisco": ["router", "switch", "firewall", "access_point", "wlc", "phone", "server", "camera"],
    "juniper": ["router", "switch", "firewall", "access_point"],
    "fortinet": ["firewall", "switch", "access_point", "router"],
    "aruba": ["switch", "access_point", "wlc"],
    "paloalto": ["firewall"],
    "mikrotik": ["router", "switch", "access_point"],
    "microsoft": ["server", "pc", "cloud"],
    "vmware": ["server", "storage", "cloud"],
}


def svg(vendor: str, glyph: str) -> str:
    _, colour = VENDORS[vendor]
    body = GLYPHS[glyph].replace("{c}", colour)
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">'
            + body + "</svg>")


@lru_cache(maxsize=1)
def catalog() -> list[dict]:
    out = []
    for vendor, (vlabel, colour) in VENDORS.items():
        glyphs = list(GLYPHS) if vendor == "generic" else VENDOR_GLYPHS.get(vendor, [])
        for g in glyphs:
            out.append({"key": f"{vendor}.{g}", "vendor": vendor, "vendor_label": vlabel,
                        "glyph": g, "label": f"{vlabel} {GLYPH_LABELS[g].lower()}"
                        if vendor != "generic" else GLYPH_LABELS[g],
                        "color": colour, "svg": svg(vendor, g)})
    return out


def is_stencil(key: str | None) -> bool:
    return bool(key) and any(s["key"] == key for s in catalog())


def label(key: str) -> str:
    return escape(next((s["label"] for s in catalog() if s["key"] == key), key))
