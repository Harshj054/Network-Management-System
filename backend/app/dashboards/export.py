"""PDF and XLSX exports of a dashboard (Task 9.1).

Both take the widgets with their data already computed, so an export shows
exactly what the screen showed under the same filters. Charts become small
inline SVG line charts (PDF) or their data points (XLSX); tables, tiles and
KPI zones keep their Green/Amber/Red colouring.
"""
from __future__ import annotations

import io
from datetime import datetime, timezone

from jinja2 import Environment, select_autoescape

from app.metrics.tiers import IST

LEVEL_COLOURS = {"green": "#1f9d55", "amber": "#d69e2e", "red": "#e53e3e", "info": "#3182ce"}
LEVEL_FILLS = {"green": "C6EFCE", "amber": "FFEB9C", "red": "FFC7CE", "info": "DDEBF7"}
PALETTE = ("#3182ce", "#dd6b20", "#38a169", "#805ad5", "#d53f8c", "#319795", "#718096",
           "#b7791f", "#2b6cb0", "#c53030")

_TEMPLATE = """<!doctype html><html><head><meta charset="utf-8"><style>
@page { size: A4 landscape; margin: 12mm; @bottom-right { content: counter(page) " / " counter(pages); font-size: 8pt; color: #777; } }
body { font-family: sans-serif; font-size: 9pt; color: #222; }
h1 { font-size: 16pt; margin: 0 0 2mm; } .meta { color: #666; margin-bottom: 4mm; }
.w { border: 1px solid #ddd; border-radius: 2mm; padding: 3mm; margin-bottom: 4mm; page-break-inside: avoid; }
.w h2 { font-size: 11pt; margin: 0 0 2mm; }
.val { font-size: 22pt; font-weight: bold; } .unit { font-size: 10pt; color: #666; }
.chip { display: inline-block; padding: 0.5mm 2mm; border-radius: 1.5mm; color: #fff; font-size: 8pt; }
table { border-collapse: collapse; width: 100%; } th, td { border-bottom: 1px solid #eee; padding: 1mm 1.5mm; text-align: left; }
th { background: #f5f5f5; } .lv { width: 3mm; padding: 0; } .muted { color: #888; }
</style></head><body>
<h1>{{ name }}</h1>
<div class="meta">Generated {{ generated }} IST by {{ by }}{% if filters %} · Filters: {{ filters }}{% endif %}</div>
{% for w in widgets %}<div class="w"><h2>{{ w.title }}</h2>
{% set d = w.data %}
{% if d.error %}<div class="muted">{{ d.error }}</div>
{% elif d.kind == 'value' %}<span class="val" {% if d.level %}style="color: {{ colours.get(d.level, '#222') }}"{% endif %}>{{ fmt(d.value) }}</span> <span class="unit">{{ d.unit or '' }}</span>
  {% if d.zone %}<span class="chip" style="background: {{ colours.get(d.zone, '#999') }}">{{ d.zone|upper }}</span> target {{ fmt(d.target) }} · amber {{ fmt(d.amber) }} · red {{ fmt(d.red) }}{% endif %}
{% elif d.kind == 'series' %}{% if d.series %}{{ svg(d)|safe }}{% else %}<div class="muted">No data in this period.</div>{% endif %}
{% elif d.kind == 'rows' %}{% if d.rows %}<table><tr><th class="lv"></th>{% for c in d.columns %}<th>{{ c.label }}</th>{% endfor %}</tr>
  {% for r in d.rows[:200] %}<tr><td class="lv" style="background: {{ colours.get(r.level, 'transparent') }}"></td>{% for c in d.columns %}<td>{{ fmt(r.get(c.key)) }}</td>{% endfor %}</tr>{% endfor %}</table>
  {% else %}<div class="muted">No rows.</div>{% endif %}
{% elif d.kind == 'map' %}<table><tr><th>Site</th><th>Status</th><th>Devices</th></tr>{% for s in d.sites %}<tr><td>{{ s.name }}</td><td>{{ s.status }}</td><td>{{ s.device_count if s.device_count is defined else '' }}</td></tr>{% endfor %}</table>
  <div class="muted">{{ d.devices|length }} placed device(s).</div>
{% endif %}</div>{% endfor %}
</body></html>"""


def fmt(v) -> str:
    if v is None:
        return "—"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        return f"{v:,.2f}" if abs(v) < 1e6 else f"{v:,.0f}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


def svg_chart(d: dict, width: int = 760, height: int = 160) -> str:
    pts_all = [(p[0], p[1]) for s in d["series"] for p in s["points"] if p[1] is not None]
    if not pts_all:
        return ""
    times = sorted({t for t, _ in pts_all})
    t_index = {t: i for i, t in enumerate(times)}
    vmax = max(v for _, v in pts_all) or 1
    vmin = min(0, min(v for _, v in pts_all))
    pad_l, pad_b = 46, 14
    w, h = width - pad_l - 4, height - pad_b - 4

    def xy(t, v):
        x = pad_l + (t_index[t] / max(1, len(times) - 1)) * w
        y = 4 + h - (v - vmin) / ((vmax - vmin) or 1) * h
        return f"{x:.1f},{y:.1f}"
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height + 14 * ((len(d["series"]) + 3) // 4)}">',
             f'<line x1="{pad_l}" y1="{4 + h}" x2="{pad_l + w}" y2="{4 + h}" stroke="#ccc"/>',
             f'<text x="2" y="12" font-size="8" fill="#666">{fmt(vmax)}</text>',
             f'<text x="2" y="{4 + h}" font-size="8" fill="#666">{fmt(vmin)}</text>',
             f'<text x="{pad_l}" y="{height - 2}" font-size="8" fill="#666">{times[0][:16].replace("T", " ")}</text>',
             f'<text x="{pad_l + w - 80}" y="{height - 2}" font-size="8" fill="#666">{times[-1][:16].replace("T", " ")}</text>']
    from markupsafe import escape
    for i, s in enumerate(d["series"]):
        c = PALETTE[i % len(PALETTE)]
        pts = " ".join(xy(t, v) for t, v in s["points"] if v is not None)
        parts.append(f'<polyline fill="none" stroke="{c}" stroke-width="1.2" points="{pts}"/>')
        lx, ly = pad_l + (i % 4) * 180, height + 10 + 14 * (i // 4)
        parts.append(f'<rect x="{lx}" y="{ly - 7}" width="8" height="8" fill="{c}"/>'
                     f'<text x="{lx + 11}" y="{ly}" font-size="8">{escape(s["label"])[:40]}</text>')
    parts.append("</svg>")
    return "".join(parts)


def _describe(filters: dict | None) -> str:
    return ", ".join(f"{k}={v}" for k, v in (filters or {}).items() if v not in (None, "", []))


def render_html(name, widgets, filters, generated_by) -> str:
    env = Environment(autoescape=select_autoescape(default=True, default_for_string=True))
    return env.from_string(_TEMPLATE).render(
        name=name, widgets=widgets, filters=_describe(filters), by=generated_by,
        generated=datetime.now(timezone.utc).astimezone(IST).strftime("%Y-%m-%d %H:%M"),
        colours=LEVEL_COLOURS, fmt=fmt, svg=svg_chart)


def export_pdf(dashboard_name: str, widgets_with_data: list[dict], filters: dict | None,
               generated_by: str) -> bytes:
    from weasyprint import HTML     # heavy: imported only when exporting
    return HTML(string=render_html(dashboard_name, widgets_with_data, filters,
                                   generated_by)).write_pdf()


def _sheet_title(title: str, used: set) -> str:
    bad = '[]:*?/\\'
    base = "".join("_" if ch in bad else ch for ch in title)[:28].strip() or "Widget"
    name, n = base, 2
    while name.lower() in used:
        name, n = f"{base[:25]} {n}", n + 1
    used.add(name.lower())
    return name


def export_xlsx(dashboard_name: str, widgets_with_data: list[dict], filters: dict | None,
                generated_by: str) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    fills = {k: PatternFill("solid", fgColor=v) for k, v in LEVEL_FILLS.items()}
    bold = Font(bold=True)
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    summary.append([dashboard_name])
    summary["A1"].font = Font(bold=True, size=14)
    summary.append(["Generated (IST)",
                    datetime.now(timezone.utc).astimezone(IST).strftime("%Y-%m-%d %H:%M"),
                    "by", generated_by])
    summary.append(["Filters", _describe(filters) or "none"])
    summary.append([])
    summary.append(["Widget", "Type", "Value", "Unit", "Level / zone", "Rows"])
    for c in summary[5]:
        c.font = bold
    used = {"summary"}
    for w in widgets_with_data:
        d = w.get("data") or {}
        level = d.get("zone") or d.get("level")
        summary.append([w["title"], w["type"], d.get("value") if d.get("kind") == "value" else None,
                        d.get("unit"), level,
                        len(d.get("rows") or d.get("series") or d.get("devices") or [])])
        if level in fills:
            summary.cell(row=summary.max_row, column=5).fill = fills[level]
        if d.get("kind") == "value":
            continue
        ws = wb.create_sheet(_sheet_title(w["title"], used))
        if d.get("error"):
            ws.append([d["error"]])
        elif d.get("kind") == "rows":
            cols = d.get("columns") or []
            ws.append([c["label"] for c in cols] + ["Level"])
            for c in ws[1]:
                c.font = bold
            for r in (d.get("rows") or [])[:5000]:
                vals = [r.get(c["key"]) for c in cols]
                ws.append([v if isinstance(v, (int, float, str)) or v is None else str(v)
                           for v in vals] + [r.get("level")])
                if r.get("level") in fills:
                    for cell in ws[ws.max_row]:
                        cell.fill = fills[r["level"]]
        elif d.get("kind") == "series":
            ws.append(["Series", "Time", "Value"])
            for c in ws[1]:
                c.font = bold
            for s in d.get("series") or []:
                for t, v in s["points"][:10000]:
                    ws.append([s["label"], t, v])
        elif d.get("kind") == "map":
            ws.append(["Site", "Status"])
            for s in d.get("sites") or []:
                ws.append([s.get("name"), s.get("status")])
        ws.freeze_panes = "A2"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
