"""Printer MIB (RFC 3805) support.

A network printer answers almost nothing a server does -- no hrStorage, no
process table, no UCD extensions -- so polled generically it shows two
interfaces and an uptime, and every panel on its device page is empty. What
it does have is the Printer MIB, which is where its model, its consumables
and its current state live.

Coverage of that MIB varies wildly between models. The LaserJet on this
estate implements prtMarkerSupplies and hrPrinterStatus but not
prtMarkerLifeCount, so every object is read independently and a missing one
is simply left out rather than treated as an error.
"""

from __future__ import annotations

# RFC 3805 / Host Resources.
OID = {
    "prtMarkerLifeCount": "1.3.6.1.2.1.43.10.2.1.4",
    "prtMarkerSuppliesDescr": "1.3.6.1.2.1.43.11.1.1.6",
    "prtMarkerSuppliesLevel": "1.3.6.1.2.1.43.11.1.1.9",
    "prtMarkerSuppliesMax": "1.3.6.1.2.1.43.11.1.1.8",
    "hrPrinterStatus": "1.3.6.1.2.1.25.3.5.1.1",
}

_PRINTER_STATUS = {
    1: "Other", 2: "Unknown", 3: "Idle", 4: "Printing", 5: "Warming up",
}

# prtMarkerSuppliesLevel reserves negative values for "cannot say".
_LEVEL_UNKNOWN = {-1: "Not reported by this model", -2: "Unknown",
                  -3: "Some remaining"}


def _index(varbind) -> str:
    return str(varbind.oid).rsplit(".", 2)[-2] + "." + str(varbind.oid).rsplit(".", 1)[-1]


async def poll(snmp, get_str, get_num, walk):
    """Read a printer's consumables and state.

    Same contract as the Fortinet module: (metrics, attributes, identity).
    """
    metrics: list[tuple[str, float, dict | None]] = []
    attributes: dict[str, str] = {}

    pages = [v for _r, v in await walk(snmp, OID["prtMarkerLifeCount"])]
    total_pages = 0
    for v in pages:
        try:
            total_pages += int(v)
        except (TypeError, ValueError):
            continue
    if total_pages:
        attributes["Pages printed"] = f"{total_pages:,}"
        metrics.append(("prt_page_count", float(total_pages), None))

    status = await get_num(snmp, OID["hrPrinterStatus"] + ".1")
    if status is not None:
        attributes["Printer status"] = _PRINTER_STATUS.get(int(status), f"Code {int(status)}")

    # Supplies are a table: one row per cartridge or waste container.
    descrs = {_index(r): v for r, v in await walk(snmp, OID["prtMarkerSuppliesDescr"])}
    levels = {_index(r): v for r, v in await walk(snmp, OID["prtMarkerSuppliesLevel"])}
    maxima = {_index(r): v for r, v in await walk(snmp, OID["prtMarkerSuppliesMax"])}

    for idx, name in descrs.items():
        if not name:
            continue
        try:
            level = int(levels.get(idx))
        except (TypeError, ValueError):
            attributes[f"Supply: {name}"] = "Level not reported"
            continue
        if level < 0:
            attributes[f"Supply: {name}"] = _LEVEL_UNKNOWN.get(level, "Unknown")
            continue
        try:
            cap = int(maxima.get(idx))
        except (TypeError, ValueError):
            cap = 0
        if cap > 0:
            pct = level / cap * 100.0
            attributes[f"Supply: {name}"] = f"{pct:.0f}% remaining"
            metrics.append(("prt_supply_pct", pct, {"supply": name}))
        else:
            attributes[f"Supply: {name}"] = f"{level} units remaining"

    return metrics, attributes, {}
