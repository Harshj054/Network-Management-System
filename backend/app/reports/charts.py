"""Inline SVG figures for the printed report.

SVG rather than a plotting library because the PDF is produced by
WeasyPrint from HTML: an `<svg>` written straight into the document is
vector in the output, needs no fonts beyond the ones the stylesheet
already loads, and adds no dependency to an estate that has to install
this thing. Each function returns markup to be dropped into the template
with `|safe`.

Coordinates are user units at four to the millimetre, so a figure asked
for 170mm wide gets a 680-unit viewBox and the numbers below read as
roughly pixels at print scale.
"""
from __future__ import annotations

from xml.sax.saxutils import escape

# Status colours, fixed and not themed: these mark a state, not a series.
UP_COLOUR = "#0ca30c"
DOWN_COLOUR = "#d03b3b"
INK = "#1a1a19"
INK_MUTED = "#6b6b66"
RULE = "#d8d8d2"
SURFACE = "#ffffff"

UNITS_PER_MM = 4


def _fmt_pct(value: float) -> str:
    """Enough decimals to tell 99.9% from 99.99%, no more.

    An availability figure rounded to one decimal cannot distinguish eight
    hours of downtime a year from eighty, which is the difference between
    two SLA tiers.
    """
    if value is None:
        return "—"
    if value >= 99.9 or value <= 0.1:
        return f"{value:.3f}".rstrip("0").rstrip(".") + "%"
    return f"{value:.2f}%"


def proportion_bar(up_pct: float, down_pct: float, width_mm: float = 170.0) -> str:
    """Uptime against downtime as one bar split in two.

    A part at zero draws nothing rather than being nudged up to a visible
    sliver: on a healthy estate the downtime block is genuinely invisible,
    and widening it so the reader can see it would misstate the one number
    the figure exists to show. The legend and the table beside it carry the
    value in that case.

    The downtime block is hatched as well as coloured. Green against red
    is the one pair that red-green colour blindness collapses -- measured
    at a deuteranopic Delta E of 4.1, against a floor of 8 -- so on a
    document that will also be printed in black and white, colour cannot
    be the thing that tells the two halves apart. The hatch, the in-block
    labels and the legend each carry that on their own.
    """
    w = width_mm * UNITS_PER_MM
    h = 28.0
    gap = 2.0
    r = 4.0

    up = max(min(up_pct or 0.0, 100.0), 0.0)
    down = max(min(down_pct or 0.0, 100.0), 0.0)
    total = up + down
    if total <= 0:
        return ""

    up_w = w * up / total
    down_w = w - up_w
    if up_w > 0 and down_w > 0:
        up_w = max(up_w - gap / 2, 0.0)
        down_w = max(down_w - gap / 2, 0.0)

    parts = [
        # A seamless 45-degree tile: three segments so the diagonal meets
        # itself across the tile edge. Drawn as paths rather than a
        # rotated stripe, which tiles with visible seams and comes out as
        # a plaid rather than a hatch.
        '<defs><pattern id="nms-downtime-hatch" width="10" height="10" '
        'patternUnits="userSpaceOnUse">'
        # No background in the tile: the fill goes on the rect beneath,
        # so the tile edges never antialias against each other and leave
        # hairline seams across the block.
        '<path d="M-2,2 L2,-2 M0,10 L10,0 M8,12 L12,8" stroke="#ffffff" '
        'stroke-width="2.2" opacity="0.26"/>'
        '</pattern></defs>'
    ]
    if up_w > 0:
        parts.append(
            f'<rect x="0" y="0" width="{up_w:.2f}" height="{h}" rx="{r}" '
            f'fill="{UP_COLOUR}"/>'
        )
        # Only inside the block when it fits with padding, otherwise the
        # label is clipped and the number moves to the table.
        if up_w > 120:
            parts.append(
                f'<text x="10" y="{h / 2 + 4.5:.1f}" font-size="13" '
                f'font-weight="600" fill="#ffffff">{escape(_fmt_pct(up))} up</text>'
            )
    if down_w > 0:
        parts.append(
            f'<rect x="{w - down_w:.2f}" y="0" width="{down_w:.2f}" height="{h}" '
            f'rx="{r}" fill="{DOWN_COLOUR}"/>'
            f'<rect x="{w - down_w:.2f}" y="0" width="{down_w:.2f}" height="{h}" '
            f'rx="{r}" fill="url(#nms-downtime-hatch)"/>'
        )
        if down_w > 120:
            parts.append(
                f'<text x="{w - down_w + 10:.2f}" y="{h / 2 + 4.5:.1f}" '
                f'font-size="13" font-weight="600" fill="#ffffff">'
                f'{escape(_fmt_pct(down))} down</text>'
            )

    return (
        f'<svg viewBox="0 0 {w:.0f} {h:.0f}" width="{width_mm}mm" height="{h / UNITS_PER_MM}mm" '
        f'role="img" aria-label="Uptime {_fmt_pct(up)}, downtime {_fmt_pct(down)}" '
        f'xmlns="http://www.w3.org/2000/svg">{"".join(parts)}</svg>'
    )


def _nice_ceiling(value: float) -> float:
    """A round number at or above `value`, for the top gridline."""
    if value <= 0:
        return 1.0
    import math
    exp = math.floor(math.log10(value))
    base = 10 ** exp
    for step in (1, 2, 2.5, 5, 10):
        if value <= step * base:
            return step * base
    return 10 * base


def downtime_columns(
    buckets: list[dict], width_mm: float = 170.0, height_mm: float = 42.0,
) -> str:
    """Downtime per period, as columns from a zero baseline.

    Downtime rather than availability, which is the whole point of the
    figure: a column chart of availability percentages that all sit
    between 99 and 100 draws a row of identical full-height bars, and
    truncating the axis to separate them would exaggerate every difference
    on the page. The quantity that varies, and that starts honestly at
    zero, is the downtime itself.
    """
    buckets = [b for b in buckets or [] if b.get("devices_with_evidence")]
    if not buckets:
        return ""

    w = width_mm * UNITS_PER_MM
    plot_h = height_mm * UNITS_PER_MM
    pad_top = 18.0         # the top tick label sits above the first gridline
    axis_h = 24.0          # room for the date labels under the baseline
    left = 52.0            # room for the y-axis ticks
    h = pad_top + plot_h + axis_h

    values = [float(b.get("down_seconds") or 0.0) for b in buckets]
    peak = _nice_ceiling(max(values))
    unit, unit_label = (3600.0, "h") if peak >= 7200 else (60.0, "m")

    inner = w - left
    slot = inner / len(buckets)
    bar_w = max(min(slot - 4.0, 34.0), 2.0)

    out = [
        f'<svg viewBox="0 0 {w:.0f} {h:.0f}" width="{width_mm}mm" '
        f'height="{h / UNITS_PER_MM:.1f}mm" role="img" '
        f'aria-label="Downtime per period, peak '
        f'{max(values) / unit:,.1f}{unit_label}" '
        f'xmlns="http://www.w3.org/2000/svg">',
        f'<g transform="translate(0,{pad_top})">',
    ]

    # Hairline grid, solid and one shade off the surface.
    for frac in (0.0, 0.5, 1.0):
        y = plot_h - plot_h * frac
        out.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{w}" y2="{y:.1f}" '
            f'stroke="{RULE}" stroke-width="1"/>'
        )
        out.append(
            f'<text x="{left - 7}" y="{y + 4:.1f}" font-size="11" '
            f'text-anchor="end" fill="{INK_MUTED}">'
            f'{peak * frac / unit:,.0f}{unit_label}</text>'
        )

    peak_index = values.index(max(values))
    for i, value in enumerate(values):
        x = left + slot * i + (slot - bar_w) / 2
        bar_h = (value / peak) * plot_h if peak else 0.0
        if bar_h > 0:
            # Rounded data-end anchored to the baseline; the radius is
            # clipped on a bar shorter than it so nothing bulges.
            r = min(4.0, bar_h / 2)
            out.append(
                f'<rect x="{x:.1f}" y="{plot_h - bar_h:.1f}" width="{bar_w:.1f}" '
                f'height="{bar_h:.1f}" rx="{r:.1f}" fill="{DOWN_COLOUR}"/>'
            )
        if i == peak_index and value > 0:
            # One direct label, on the extreme. The axis carries the rest.
            out.append(
                f'<text x="{x + bar_w / 2:.1f}" y="{plot_h - bar_h - 6:.1f}" '
                f'font-size="11" font-weight="600" text-anchor="middle" '
                f'fill="{INK}">{value / unit:,.1f}{unit_label}</text>'
            )

    # Date labels, thinned until they stop colliding. The last period is
    # worth labelling, but not at the cost of overprinting its neighbour,
    # so it is dropped when there is no room rather than drawn on top.
    label_w = 46.0
    every = max(1, int(label_w / slot) + (0 if slot >= label_w else 1))
    drawn = []
    for i, b in enumerate(buckets):
        if i % every and i != len(buckets) - 1:
            continue
        centre = left + slot * i + slot / 2
        if drawn and centre - drawn[-1] < label_w:
            continue
        drawn.append(centre)
        out.append(
            f'<text x="{centre:.1f}" y="{plot_h + 16:.1f}" '
            f'font-size="11" text-anchor="middle" fill="{INK_MUTED}">'
            f'{escape(b["from"].strftime("%d %b"))}</text>'
        )

    out.append("</g></svg>")
    return "".join(out)
