"""Map XML export and import (Task 7.1, RFP #31).

Two formats:

* ``nms``    this system's own, lossless: devices (by id and IP), links,
             shapes with style, stencils, and images by content hash.
* ``drawio`` an uncompressed diagrams.net (draw.io) mxfile, so a map opens
             in diagrams.net/Visio-style tools; images and stencils are
             embedded as data URIs. Import reads both, including draw.io's
             compressed diagrams.

Parsing never resolves entities: a document with a DOCTYPE is refused before
it reaches the parser, and input is capped in size.
"""
import base64
import json
import re
import urllib.parse
import zlib
from datetime import datetime, timezone
from xml.etree import ElementTree as ET

MAX_XML_BYTES = 5 * 1024 * 1024
MAX_ITEMS = 5000
SHAPE_KINDS = ("rect", "ellipse", "cloud", "zone", "text", "line", "arrow", "image", "stencil")
_COLOR = re.compile(r"^(#[0-9a-fA-F]{3,8}|none|transparent)$")
STYLE_KEYS = {
    "fill": "color", "stroke": "color", "color": "color",
    "stroke_width": "num", "opacity": "num", "font_size": "num",
    "dash": "bool", "bold": "bool", "italic": "bool",
    "align": ("left", "center", "right"), "valign": ("top", "middle", "bottom"),
}


def clean_style(style: dict | None) -> dict:
    """Keep only known keys with sane values; drop everything else."""
    out = {}
    for k, v in (style or {}).items():
        kind = STYLE_KEYS.get(k)
        if kind is None:
            continue
        if kind == "color":
            if isinstance(v, str) and _COLOR.match(v.strip()):
                out[k] = v.strip()
        elif kind == "num":
            try:
                f = float(v)
            except (TypeError, ValueError):
                continue
            limits = {"stroke_width": (0, 50), "opacity": (0, 1), "font_size": (6, 200)}[k]
            out[k] = min(max(f, limits[0]), limits[1])
        elif kind == "bool":
            out[k] = bool(v) and v not in ("0", "false")
        elif isinstance(kind, tuple) and v in kind:
            out[k] = v
    return out


def _safe_parse(data: bytes | str) -> ET.Element:
    raw = data.encode() if isinstance(data, str) else data
    if len(raw) > MAX_XML_BYTES:
        raise ValueError("The file is larger than 5 MB")
    head = raw[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in raw.lower():
        raise ValueError("Documents with a DOCTYPE or entities are not accepted")
    try:
        return ET.fromstring(raw)
    except ET.ParseError as e:
        raise ValueError(f"Not well-formed XML: {e}")


def _f(v, default=0.0) -> float:
    try:
        x = float(v)
        return x if x == x and abs(x) < 1e6 else default
    except (TypeError, ValueError):
        return default


# ── export ──────────────────────────────────────────────────────────────────

def export_nms(tmap, nodes, edges, shapes, assets_by_id: dict) -> bytes:
    root = ET.Element("nmsMap", version="1", name=tmap.name,
                      exported=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    if tmap.description:
        ET.SubElement(root, "description").text = tmap.description
    if tmap.background:
        ET.SubElement(root, "background").text = json.dumps(tmap.background)
    en = ET.SubElement(root, "nodes")
    for n in nodes:
        ET.SubElement(en, "node", key=f"n{n.id}", deviceId=str(n.device_id),
                      ip=n.device.ip_address, label=n.device.label,
                      x=f"{n.x:g}", y=f"{n.y:g}")
    ee = ET.SubElement(root, "edges")
    for e in edges:
        attrs = {"source": f"n{e.source_node_id}", "target": f"n{e.target_node_id}"}
        if e.source_handle:
            attrs["sourceHandle"] = e.source_handle
        if e.target_handle:
            attrs["targetHandle"] = e.target_handle
        ET.SubElement(ee, "edge", **attrs)
    es = ET.SubElement(root, "shapes")
    for s in shapes:
        attrs = {"kind": s.kind, "x": f"{s.x:g}", "y": f"{s.y:g}", "w": f"{s.w:g}",
                 "h": f"{s.h:g}", "rotation": f"{s.rotation:g}", "z": str(s.z)}
        if s.stencil:
            attrs["stencil"] = s.stencil
        if s.asset_id and s.asset_id in assets_by_id:
            attrs["assetSha256"] = assets_by_id[s.asset_id].sha256
            attrs["assetName"] = assets_by_id[s.asset_id].name
        el = ET.SubElement(es, "shape", **attrs)
        if s.text:
            ET.SubElement(el, "text").text = s.text
        if s.style:
            ET.SubElement(el, "style").text = json.dumps(s.style, sort_keys=True)
        if s.points:
            ET.SubElement(el, "points").text = " ".join(f"{p[0]:g},{p[1]:g}" for p in s.points)
    ET.indent(root)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8")


def _dstyle(d: dict) -> str:
    return ";".join(k if v is None else f"{k}={v}" for k, v in d.items()) + ";"


def _style_to_drawio(style: dict) -> dict:
    out = {}
    if "fill" in style:
        out["fillColor"] = style["fill"]
    if "stroke" in style:
        out["strokeColor"] = style["stroke"]
    if "stroke_width" in style:
        out["strokeWidth"] = f"{style['stroke_width']:g}"
    if style.get("dash"):
        out["dashed"] = "1"
    if "opacity" in style:
        out["opacity"] = f"{style['opacity'] * 100:g}"
    if "font_size" in style:
        out["fontSize"] = f"{style['font_size']:g}"
    if "color" in style:
        out["fontColor"] = style["color"]
    if "align" in style:
        out["align"] = style["align"]
    return out


def export_drawio(tmap, nodes, edges, shapes, asset_bytes: dict, stencil_svg: dict) -> bytes:
    mxfile = ET.Element("mxfile", host="NetOrbit NMS", type="device")
    diagram = ET.SubElement(mxfile, "diagram", name=tmap.name, id=f"nms-map-{tmap.id}")
    model = ET.SubElement(diagram, "mxGraphModel", grid="1", gridSize="10", page="0")
    root = ET.SubElement(model, "root")
    ET.SubElement(root, "mxCell", id="0")
    ET.SubElement(root, "mxCell", id="1", parent="0")
    for s in sorted(shapes, key=lambda x: x.z):
        sid = f"s{s.id}"
        style = _style_to_drawio(s.style or {})
        if s.kind in ("line", "arrow"):
            pts = s.points or [[s.x, s.y], [s.x + s.w, s.y + s.h]]
            st = {"endArrow": "classic" if s.kind == "arrow" else "none", "html": "1", **style}
            cell = ET.SubElement(root, "mxCell", id=sid, value=s.text or "", style=_dstyle(st),
                                 edge="1", parent="1")
            geo = ET.SubElement(cell, "mxGeometry", relative="1", **{"as": "geometry"})
            ET.SubElement(geo, "mxPoint", x=f"{pts[0][0]:g}", y=f"{pts[0][1]:g}", **{"as": "sourcePoint"})
            ET.SubElement(geo, "mxPoint", x=f"{pts[-1][0]:g}", y=f"{pts[-1][1]:g}", **{"as": "targetPoint"})
            if len(pts) > 2:
                arr = ET.SubElement(geo, "Array", **{"as": "points"})
                for p in pts[1:-1]:
                    ET.SubElement(arr, "mxPoint", x=f"{p[0]:g}", y=f"{p[1]:g}")
            continue
        base = {
            "rect": {"rounded": "0", "whiteSpace": "wrap"},
            "ellipse": {"ellipse": None, "whiteSpace": "wrap"},
            "cloud": {"ellipse": None, "shape": "cloud", "whiteSpace": "wrap"},
            "zone": {"rounded": "1", "dashed": "1", "fillColor": "none", "verticalAlign": "top",
                     "align": "left", "spacingLeft": "6"},
            "text": {"text": None, "align": "center", "verticalAlign": "middle", "strokeColor": "none",
                     "fillColor": "none"},
        }.get(s.kind)
        if s.kind in ("image", "stencil"):
            data, mime = None, None
            if s.kind == "image" and s.asset_id in asset_bytes:
                data, mime = asset_bytes[s.asset_id]
            elif s.kind == "stencil" and s.stencil in stencil_svg:
                data, mime = stencil_svg[s.stencil].encode(), "image/svg+xml"
            if data is None:
                base = {"rounded": "0", "whiteSpace": "wrap", "dashed": "1"}
            else:
                base = {"shape": "image", "aspect": "fixed", "imageAspect": "1",
                        "verticalLabelPosition": "bottom", "verticalAlign": "top",
                        "image": f"data:{mime},{base64.b64encode(data).decode()}"}
        st = {**base, "html": "0", **style}
        if s.rotation:
            st["rotation"] = f"{s.rotation:g}"
        cell = ET.SubElement(root, "mxCell", id=sid, value=s.text or "", style=_dstyle(st),
                             vertex="1", parent="1")
        ET.SubElement(cell, "mxGeometry", x=f"{s.x:g}", y=f"{s.y:g}", width=f"{s.w:g}",
                      height=f"{s.h:g}", **{"as": "geometry"})
    for n in nodes:
        obj = ET.SubElement(root, "UserObject", id=f"n{n.id}",
                            label=f"{n.device.label}\n{n.device.ip_address}",
                            nmsDeviceId=str(n.device_id), nmsDeviceIp=n.device.ip_address)
        cell = ET.SubElement(obj, "mxCell", style="rounded=1;whiteSpace=wrap;html=0;"
                             "fillColor=#dbeafe;strokeColor=#2563eb;", vertex="1", parent="1")
        ET.SubElement(cell, "mxGeometry", x=f"{n.x:g}", y=f"{n.y:g}", width="140", height="50",
                      **{"as": "geometry"})
    for e in edges:
        cell = ET.SubElement(root, "mxCell", id=f"e{e.id}", style="endArrow=none;html=1;",
                             edge="1", parent="1", source=f"n{e.source_node_id}",
                             target=f"n{e.target_node_id}")
        ET.SubElement(cell, "mxGeometry", relative="1", **{"as": "geometry"})
    ET.indent(mxfile)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(mxfile, encoding="utf-8")


# ── import ──────────────────────────────────────────────────────────────────

def parse(data: bytes) -> dict:
    """{"format", "name", "description", "background", "nodes", "edges", "shapes", "images"}.

    nodes:  {"key", "device_id", "ip", "label", "x", "y"}
    edges:  {"source", "target", "source_handle", "target_handle"}  (node keys)
    shapes: shape dicts ready for MapShapeIn, plus "asset_sha256" / "image_data"
    """
    root = _safe_parse(data)
    tag = root.tag.split("}")[-1]
    if tag == "nmsMap":
        return _parse_nms(root)
    if tag in ("mxfile", "mxGraphModel"):
        return _parse_drawio(root)
    raise ValueError("Not an NMS map or draw.io file")


def _parse_nms(root) -> dict:
    out = {"format": "nms", "name": (root.get("name") or "Imported map")[:100],
           "description": (root.findtext("description") or None), "background": {},
           "nodes": [], "edges": [], "shapes": []}
    bg = root.findtext("background")
    if bg:
        try:
            v = json.loads(bg)
            out["background"] = v if isinstance(v, dict) else {}
        except ValueError:
            pass
    for n in root.iter("node"):
        out["nodes"].append({"key": n.get("key"), "device_id": int(n.get("deviceId"))
                             if (n.get("deviceId") or "").isdigit() else None,
                             "ip": n.get("ip"), "label": n.get("label"),
                             "x": _f(n.get("x")), "y": _f(n.get("y"))})
    for e in root.iter("edge"):
        out["edges"].append({"source": e.get("source"), "target": e.get("target"),
                             "source_handle": (e.get("sourceHandle") or None),
                             "target_handle": (e.get("targetHandle") or None)})
    for s in root.iter("shape"):
        kind = s.get("kind")
        if kind not in SHAPE_KINDS:
            continue
        style = {}
        if s.findtext("style"):
            try:
                style = json.loads(s.findtext("style"))
            except ValueError:
                style = {}
        pts = None
        if s.findtext("points"):
            pts = []
            for pair in s.findtext("points").split():
                a, _, b = pair.partition(",")
                pts.append([_f(a), _f(b)])
        out["shapes"].append({
            "kind": kind, "x": _f(s.get("x")), "y": _f(s.get("y")),
            "w": _f(s.get("w"), 120), "h": _f(s.get("h"), 80),
            "rotation": _f(s.get("rotation")), "z": int(_f(s.get("z"))),
            "text": (s.findtext("text") or None), "style": clean_style(style),
            "points": pts[:200] if pts else None, "stencil": s.get("stencil"),
            "asset_sha256": s.get("assetSha256"),
        })
    _cap(out)
    return out


def _style_dict(style: str) -> dict:
    d = {}
    for part in (style or "").split(";"):
        if not part:
            continue
        k, eq, v = part.partition("=")
        d[k.strip()] = v if eq else None
    return d


def _style_from_drawio(d: dict) -> dict:
    s = {}
    if d.get("fillColor"):
        s["fill"] = d["fillColor"]
    if d.get("strokeColor"):
        s["stroke"] = d["strokeColor"]
    if d.get("strokeWidth"):
        s["stroke_width"] = d["strokeWidth"]
    if d.get("dashed") == "1":
        s["dash"] = True
    if d.get("opacity"):
        s["opacity"] = _f(d["opacity"], 100) / 100
    if d.get("fontSize"):
        s["font_size"] = d["fontSize"]
    if d.get("fontColor"):
        s["color"] = d["fontColor"]
    if d.get("align") in ("left", "center", "right"):
        s["align"] = d["align"]
    return clean_style(s)


def _strip_html(v: str | None) -> str | None:
    if not v:
        return None
    v = re.sub(r"<br\s*/?>", "\n", v, flags=re.I)
    v = re.sub(r"<[^>]+>", "", v)
    v = (v.replace("&nbsp;", " ").replace("&lt;", "<").replace("&gt;", ">")
         .replace("&amp;", "&"))
    return v.strip()[:2000] or None


def _inflate(text: str) -> bytes:
    raw = base64.b64decode(text.strip())
    xml = zlib.decompress(raw, -15).decode("utf-8")
    return urllib.parse.unquote(xml).encode()


def _parse_drawio(root) -> dict:
    name = "Imported diagram"
    if root.tag == "mxfile":
        diagram = root.find("diagram")
        if diagram is None:
            raise ValueError("The draw.io file has no diagram")
        name = diagram.get("name") or name
        model = diagram.find("mxGraphModel")
        if model is None:
            if not (diagram.text or "").strip():
                raise ValueError("The draw.io diagram is empty")
            try:
                model = _safe_parse(_inflate(diagram.text))
            except (ValueError, zlib.error, UnicodeDecodeError) as e:
                raise ValueError(f"Could not read the compressed diagram: {e}")
    else:
        model = root
    rootcell = model.find("root")
    if rootcell is None:
        raise ValueError("The draw.io diagram has no cells")
    out = {"format": "drawio", "name": name[:100], "description": None, "background": {},
           "nodes": [], "edges": [], "shapes": []}

    cells = []
    for el in rootcell:
        if el.tag == "mxCell":
            cells.append((el, el.attrib))
        elif el.tag in ("UserObject", "object"):
            inner = el.find("mxCell")
            if inner is not None:
                attrs = {**inner.attrib, **el.attrib}
                attrs.setdefault("value", el.get("label"))
                cells.append((inner, attrs))
    geom = {}
    for el, a in cells:
        g = el.find("mxGeometry")
        if a.get("vertex") == "1" and g is not None:
            geom[a.get("id")] = (_f(g.get("x")), _f(g.get("y")), _f(g.get("width"), 120),
                                 _f(g.get("height"), 60))
    for el, a in cells:
        cid = a.get("id")
        style = _style_dict(a.get("style", ""))
        label = _strip_html(a.get("value"))
        g = el.find("mxGeometry")
        if a.get("vertex") == "1" and cid in geom:
            x, y, w, h = geom[cid]
            if a.get("nmsDeviceIp") or a.get("nmsDeviceId"):
                out["nodes"].append({"key": cid, "device_id": int(a["nmsDeviceId"])
                                     if (a.get("nmsDeviceId") or "").isdigit() else None,
                                     "ip": a.get("nmsDeviceIp"), "label": label, "x": x, "y": y,
                                     "match_label": False})
                continue
            if "text" in style:
                kind = "text"
            elif style.get("shape") == "cloud":
                kind = "cloud"
            elif "ellipse" in style:
                kind = "ellipse"
            elif style.get("shape") == "image" and (style.get("image") or "").startswith("data:"):
                kind = "image"
            elif style.get("dashed") == "1" and style.get("fillColor") == "none":
                kind = "zone"
            else:
                kind = "rect"
            shape = {"kind": kind, "x": x, "y": y, "w": w, "h": h,
                     "rotation": _f(style.get("rotation")), "z": len(out["shapes"]),
                     "text": label, "style": _style_from_drawio(style), "points": None,
                     "stencil": None, "key": cid}
            if kind == "image":
                img = style["image"]
                head, _, payload = img.partition(",")
                try:
                    shape["image_data"] = base64.b64decode(payload, validate=False)
                except ValueError:
                    shape["kind"] = "rect"
            # A plain labelled box may stand for a device: matched on import.
            if kind == "rect" and label:
                out["nodes"].append({"key": cid, "device_id": None, "ip": None, "label": label,
                                     "x": x, "y": y, "match_label": True, "shape": shape})
                continue
            out["shapes"].append(shape)
        elif a.get("edge") == "1":
            src, tgt = a.get("source"), a.get("target")
            pts = []
            if g is not None:
                sp = g.find("mxPoint[@as='sourcePoint']")
                tp = g.find("mxPoint[@as='targetPoint']")
                arr = g.find("Array[@as='points']")
                mids = [[_f(p.get("x")), _f(p.get("y"))]
                        for p in (list(arr) if arr is not None else [])]
                start = ([_f(sp.get("x")), _f(sp.get("y"))] if sp is not None else
                         _centre(geom.get(src)))
                end = ([_f(tp.get("x")), _f(tp.get("y"))] if tp is not None else
                       _centre(geom.get(tgt)))
                if start and end:
                    pts = [start, *mids, end]
            out["edges"].append({"source": src, "target": tgt, "source_handle": None,
                                 "target_handle": None, "points": pts,
                                 "arrow": style.get("endArrow", "classic") != "none",
                                 "style": _style_from_drawio(style), "text": label})
    _cap(out)
    return out


def _centre(g):
    if not g:
        return None
    x, y, w, h = g
    return [x + w / 2, y + h / 2]


def _cap(out: dict) -> None:
    total = len(out["nodes"]) + len(out["edges"]) + len(out["shapes"])
    if total > MAX_ITEMS:
        raise ValueError(f"The diagram has {total} items; the limit is {MAX_ITEMS}")
