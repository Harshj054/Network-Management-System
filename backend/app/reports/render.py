"""Turning gathered data into a file.

Three renderers over one `ReportData`, never over their own queries: the
PDF, the CSV bundle and the workbook have to agree, and the only way to
guarantee that is to give them the same numbers rather than the same
instructions for finding them.
"""
import csv
import io
import logging
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from app.reports import charts
from app.reports.data import SECTION_TITLES, ReportData

log = logging.getLogger("nms.reports")

TEMPLATE_DIR = Path(__file__).parent / "templates"

KIND_LABELS = {
    "activity": "Audit trail activity",
    "compliance": "Compliance posture",
    "combined": "Compliance posture and audit trail activity",
    "estate": "Device estate",
    "device": "Single device record",
    "daily_summary": "Daily infrastructure summary",
}

STATUS_LABELS = {
    "fail": "Failing", "error": "Not evaluated", "warn": "Warning",
    "waived": "Accepted", "skip": "Not checked", "pass": "Passing",
}


def _fmt_dt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, str):
        return value
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _fmt_duration(seconds) -> str:
    """Seconds as a reader-sized duration. Exact units beat a bare number
    in a document someone may act on: "4h 12m" is checkable, "15120" is
    not."""
    try:
        n = float(seconds)
    except (TypeError, ValueError):
        return "—"
    if n <= 0:
        return "0m"
    d, rem = divmod(int(n), 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m"
    return f"{int(n)}s"


def _fmt_date(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, str):
        return value[:10]
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d")


def _env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["dt"] = _fmt_dt
    env.filters["date"] = _fmt_date
    env.filters["dtstr"] = lambda v: str(v)[:19].replace("T", " ") if v else "—"
    env.filters["status_label"] = lambda s: STATUS_LABELS.get(s, s)
    env.filters["dur"] = _fmt_duration
    env.filters["pct"] = charts._fmt_pct
    # The figures are built in Python and dropped in as markup. Jinja
    # autoescaping is on for a reason, so they are marked safe at the one
    # point they are generated rather than with `|safe` at every use.
    env.globals["proportion_bar"] = lambda *a, **k: Markup(charts.proportion_bar(*a, **k))
    env.globals["downtime_columns"] = lambda *a, **k: Markup(charts.downtime_columns(*a, **k))
    return env


def _top_findings(data: ReportData, limit: int = 12) -> list[dict]:
    """The worst open findings, for the summary page."""
    compliance = data.content.get("compliance")
    if not compliance:
        return []
    order = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
    out = []
    for group in compliance["checks"]:
        for row in group["rows"]:
            if row["status"] not in ("fail", "error"):
                continue
            out.append({
                "check_id": group["check_id"],
                "severity": group["severity"],
                "message": row["message"] or group["title"],
                "_rank": order.get(group["severity"], 9),
            })
    out.sort(key=lambda r: r["_rank"])
    return out[:limit]


def render_pdf(data: ReportData, report_id: int) -> bytes:
    # Imported here rather than at module import: WeasyPrint pulls in cairo
    # and pango through cffi, which is a second or two and a chunk of
    # memory that every process importing app.models would otherwise pay
    # for, including the poller.
    from weasyprint import CSS, HTML

    env = _env()
    html = env.get_template("report.html").render(
        d=data,
        c=data.content,
        report_id=f"R{report_id:06d}",
        kind_label=KIND_LABELS.get(data.kind, data.kind),
        top_findings=_top_findings(data),
    )
    css = CSS(filename=str(TEMPLATE_DIR / "report.css"))
    return HTML(string=html, base_url=str(TEMPLATE_DIR)).write_pdf(stylesheets=[css])


# ── tabular ────────────────────────────────────────────────────────────────


def _sheets(data: ReportData) -> list[tuple[str, list[str], list[list]]]:
    """(name, header, rows) per section, shared by CSV and XLSX."""
    out: list[tuple[str, list[str], list[list]]] = []
    c = data.content

    out.append(("report", ["field", "value"], [
        ["title", data.title],
        ["scope", KIND_LABELS.get(data.kind, data.kind)],
        ["generated_at", _fmt_dt(data.generated_at)],
        ["generated_by", data.generated_by],
        ["period_start", _fmt_dt(data.period_start)],
        ["period_end", _fmt_dt(data.period_end)],
        ["sections", ", ".join(data.sections)],
    ]))

    # The uptime page, so the headline figure is in the spreadsheet too
    # rather than only in the PDF. Placed second, as on the page.
    if c.get("uptime_panel"):
        p = c["uptime_panel"]
        out.append(("uptime", ["field", "value"], [
            ["window_start", _fmt_dt(p["window_start"])],
            ["window_end", _fmt_dt(p["window_end"])],
            ["window_days_requested", p["window_days"]],
            ["window_clipped_to_recording", p["window_clipped"]],
            ["recording_since", _fmt_dt(p["recording_since"]) if p["recording_since"] else "never"],
            ["devices_measured", p["devices_measured"]],
            ["devices_without_evidence", p["devices_without_evidence"]],
            ["total_time_seconds", round(p["total_seconds"])],
            ["downtime_seconds", round(p["downtime_seconds"])],
            ["available_time_seconds", round(p["available_seconds"])],
            ["total_time_hours", round(p["total_seconds"] / 3600, 2)],
            ["downtime_hours", round(p["downtime_seconds"] / 3600, 2)],
            ["available_time_hours", round(p["available_seconds"] / 3600, 2)],
            ["uptime_pct", p["uptime_pct"]],
            ["downtime_pct", p["downtime_pct"]],
            ["formula", "uptime_pct = (total_time - downtime) / total_time * 100"],
            ["note", p["note"]],
        ]))
        if p.get("composition"):
            out.append(("uptime_by_group",
                        ["group", "devices", "uptime_pct", "up_seconds",
                         "down_seconds"],
                        [[g["label"], g["devices"], g["uptime_pct"],
                          round(g["up_seconds"]), round(g["down_seconds"])]
                         for g in p["composition"]]))

        trend = (p.get("trend") or {}).get("buckets") or []
        if trend:
            out.append(("uptime_by_period",
                        ["from", "to", "availability_pct", "down_seconds",
                         "outages", "devices_with_evidence",
                         "unobserved_seconds"],
                        [[_fmt_dt(b["from"]), _fmt_dt(b["to"]),
                          b["availability_pct"], round(b["down_seconds"]),
                          b["outages"], b["devices_with_evidence"],
                          round(b["unobserved_seconds"])]
                         for b in trend]))

    if c.get("compliance"):
        run = c["compliance"]["run"]
        out.append(("compliance_run", list(run.keys()),
                    [[_fmt_dt(v) if isinstance(v, datetime) else v
                      for v in run.values()]]))

        rows = []
        for g in c["compliance"]["checks"]:
            if not g["rows"]:
                rows.append([g["check_id"], g["title"], g["severity"],
                             g["status"], "", "", g["expected"],
                             ", ".join(g["tags"]), ""])
                continue
            for r in g["rows"]:
                rows.append([
                    g["check_id"], g["title"], g["severity"], r["status"],
                    r["object_type"] or "", r["object"], g["expected"],
                    ", ".join(g["tags"]), r["message"],
                ])
        out.append(("findings",
                    ["check_id", "title", "severity", "status", "object_type",
                     "object", "expected", "controls", "message"], rows))

    if c.get("waivers") is not None:
        out.append(("waivers",
                    ["id", "check_id", "scope", "state", "reason", "approved_by",
                     "approved_at", "expires_at", "revoked_by", "revoked_at",
                     "revoke_reason"],
                    [[w["id"], w["check_id"], w["scope"], w["state"], w["reason"],
                      w["approved_by"], _fmt_dt(w["approved_at"]),
                      _fmt_dt(w["expires_at"]), w["revoked_by"] or "",
                      _fmt_dt(w["revoked_at"]), w["revoke_reason"] or ""]
                     for w in c["waivers"]]))

    if c.get("activity"):
        a = c["activity"]
        out.append(("activity_by_action", ["action", "outcome", "count"],
                    [[r["action"], r["outcome"], r["count"]] for r in a["by_action"]]))
        out.append(("activity_by_actor", ["actor", "type", "count", "last_seen"],
                    [[r["actor"], r["type"], r["count"], _fmt_dt(r["last_seen"])]
                     for r in a["by_actor"]]))

    for key in ("privileged",):
        if c.get(key) is not None:
            out.append((key,
                        ["seq", "occurred_at", "actor", "actor_type", "source_ip",
                         "action", "object", "outcome"],
                        [[e["seq"], _fmt_dt(e["occurred_at"]), e["actor"],
                          e["actor_type"], e["source_ip"], e["action"],
                          e["object"], e["outcome"]] for e in c[key]]))

    a = data.attestation
    out.append(("attestation", ["field", "value"], [
        ["event_count", a["event_count"]],
        ["head_seq", a["head_seq"]],
        ["head_hash", a["head_hash"]],
        ["chain_verified", a["verified"]],
        ["events_rehashed", a["events_checked"]],
        ["first_break_seq", a["first_break_seq"]],
        ["anchors", a["anchors"].get("anchors")],
        ["anchors_ok", a["anchors"].get("ok")],
        ["proves", a["proves"]],
        ["does_not_prove", a["does_not_prove"]],
    ]))

    if c.get("devices") is not None:
        out.append(("devices",
                    ["ip", "hostname", "type", "vendor", "location", "status",
                     "snmp", "os"],
                    [[r["ip"], r["hostname"], r["type"], r["vendor"],
                      r["location"], r["status"], r["snmp"], r["os"]]
                     for r in c["devices"]]))

    out.extend(_estate_sheets(c))
    out.extend(_device_sheets(c))
    from app.reports import extra
    out.extend(extra.sheets(c))
    return out


# A value that is not on file stays `None` all the way through `_sheets()`,
# and each renderer decides how to say so:
#
#   CSV and XLSX  an empty cell. A spreadsheet is sorted and filtered, and
#                 an em-dash sorts and filters like any other character, so
#                 "blank" has to actually be blank. Both writers already
#                 render None as empty.
#   XML           an empty element carrying recorded="false", so a consumer
#                 can tell "never recorded" from "recorded as empty".
#   PDF           an em-dash, written in the template. Nobody filters a PDF,
#                 and an empty cell there reads as a layout fault.
#
# An earlier version flattened None to "" here, which was right for the
# spreadsheets and silently cost the XML the one distinction this report is
# about.


def _estate_sheets(c: dict) -> list[tuple[str, list[str], list[list]]]:
    out = []
    if c.get("estate_summary"):
        s = c["estate_summary"]
        rows = [
            ["devices_on_record", s["total_on_record"]],
            ["devices_in_this_report", s["in_this_report"]],
            ["rows_included", s["rows_included"]],
            ["truncated", s["truncated"]],
            ["filtered", s["filtered"]],
        ]
        rows += [[f"filter:{f['filter']}", f["value"]] for f in s["filters"]]
        rows += [[f"not recorded:{g['field']}", g["missing"]] for g in s["gaps"]]
        rows.append(["note", s["note"]])
        out.append(("estate_summary", ["field", "value"], rows))

    # Every device, uncapped: the PDF prints the same rows, and a
    # spreadsheet that silently held fewer of them than the document it
    # came with would be the more trusted of the two and the wrong one.
    if c.get("estate_device_uptime"):
        u = c["estate_device_uptime"]
        out.append(("device_uptime",
                    ["name", "ip", "uptime_pct", "total_time_seconds",
                     "downtime_seconds", "available_time_seconds", "outages",
                     "has_evidence", "reported_uptime_seconds",
                     "reported_booted_at", "near_counter_wrap"],
                    [[r["name"], r["ip"], r["uptime_pct"],
                      round(r["measured_seconds"]), round(r["down_seconds"]),
                      round(r["up_seconds"]), r["outages"], r["evidence"],
                      round(r["reported_uptime_seconds"])
                      if r["reported_uptime_seconds"] is not None else "",
                      _fmt_dt(r["reported_booted_at"])
                      if r["reported_booted_at"] else "",
                      r["near_counter_wrap"]]
                     for r in u["rows"]]))
        out.append(("device_uptime_note", ["field", "value"], [
            ["window_start", _fmt_dt(u["window_start"])],
            ["window_end", _fmt_dt(u["window_end"])],
            ["devices", len(u["rows"])],
            ["with_evidence", u["with_evidence"]],
            ["without_evidence", u["without_evidence"]],
            ["reporting_agent_uptime", u["reporting_agent_uptime"]],
            ["formula", "uptime_pct = (total_time - downtime) / total_time * 100"],
            ["note", u["note"]],
        ]))

    if c.get("estate_availability"):
        a = c["estate_availability"]
        rows = [
            ["window_days_requested", a["window_days"]],
            ["recording_since", _fmt_dt(a["recording_since"]) if a.get("recording_since") else "never"],
            ["window_clipped_to_recording", a.get("window_clipped", False)],
            ["measured_seconds", round(a.get("measured_seconds") or 0)],
            ["window_start", _fmt_dt(a["window_start"])],
            ["window_end", _fmt_dt(a["window_end"])],
            ["observed_seconds", round(a["observed_seconds"])],
            ["unobserved_seconds", round(a["unobserved_seconds"])],
            ["devices_with_evidence", a["devices_with_evidence"]],
            ["devices_without_evidence", a["devices_without_evidence"]],
            ["mean_availability_pct", a["mean_availability_pct"]],
            ["fully_available_devices", a["fully_available"]],
            ["total_outages", a["total_outages"]],
            ["total_down_seconds", round(a["total_down_seconds"])],
            ["note", a["note"]],
        ]
        rows += [[f"unobserved:{_fmt_dt(g['from'])}", round(g["seconds"])]
                 for g in a["gaps"]]
        out.append(("availability", ["field", "value"], rows))

        r = a.get("reliability") or {}
        if r:
            out.append(("reliability", ["field", "value"], [
                ["devices_measured", r["devices_measured"]],
                ["failures", r["failures"]],
                ["failures_repaired", r["failures_repaired"]],
                ["failures_ongoing", r["failures_ongoing"]],
                ["up_seconds", round(r["up_seconds"])],
                ["down_seconds", round(r["down_seconds"])],
                ["repair_seconds", round(r["repair_seconds"])],
                ["mttf_seconds", round(r["mttf_seconds"]) if r["mttf_seconds"] is not None else ""],
                ["mttr_seconds", round(r["mttr_seconds"]) if r["mttr_seconds"] is not None else ""],
                ["mtbf_seconds", round(r["mtbf_seconds"]) if r["mtbf_seconds"] is not None else ""],
                ["availability_pct_mttf_over_mtbf", r["availability_pct"]],
                ["longest_repair_seconds", round(r["longest_repair_seconds"])],
                ["shortest_repair_seconds", round(r["shortest_repair_seconds"])],
                ["note", a.get("reliability_note", "")],
            ]))

        trend = (a.get("trend") or {}).get("buckets") or []
        if trend:
            out.append(("availability_trend",
                        ["from", "to", "availability_pct", "down_seconds",
                         "outages", "devices_with_evidence",
                         "unobserved_seconds"],
                        [[_fmt_dt(b["from"]), _fmt_dt(b["to"]),
                          b["availability_pct"], round(b["down_seconds"]),
                          b["outages"], b["devices_with_evidence"],
                          round(b["unobserved_seconds"])]
                         for b in trend]))

        u = a.get("reported_uptime") or {}
        if u:
            out.append(("reported_uptime", ["field", "value"], [
                ["devices_reporting", u["devices_reporting"]],
                ["devices_total", u["devices_total"]],
                ["devices_not_reporting", u["devices_not_reporting"]],
                ["median_uptime_seconds", round(u["median_uptime_seconds"]) if u["median_uptime_seconds"] is not None else ""],
                ["shortest_uptime_seconds", round(u["shortest_uptime_seconds"]) if u["shortest_uptime_seconds"] is not None else ""],
                ["longest_uptime_seconds", round(u["longest_uptime_seconds"]) if u["longest_uptime_seconds"] is not None else ""],
                ["reboots_in_window", u["reboots_in_window"]],
                ["near_counter_wrap", u["near_counter_wrap"]],
                ["counter_wrap_days", u["wrap_days"]],
                ["note", a.get("reported_uptime_note", "")],
            ]))
            if u.get("reboots"):
                out.append(("reboots",
                            ["name", "ip", "booted_at", "uptime_seconds"],
                            [[b["name"], b["ip"], _fmt_dt(b["booted_at"]),
                              round(b["uptime_seconds"])]
                             for b in u["reboots"]]))

        if a.get("worst"):
            out.append(("least_available",
                        ["name", "ip", "availability_pct", "down_seconds",
                         "outages", "longest_outage_seconds"],
                        [[w["name"], w["ip"], w["availability_pct"],
                          round(w["down_seconds"]), w["outages"],
                          round(w["longest_outage_seconds"])]
                         for w in a["worst"]]))

    if c.get("estate_outages"):
        out.append(("outage_log",
                    ["name", "ip", "went_down", "recovered", "seconds", "ongoing"],
                    [[o["name"], o["ip"], _fmt_dt(o["went_down"]),
                      _fmt_dt(o["recovered"]) if o["recovered"] else "",
                      round(o["seconds"] or 0), o["ongoing"]]
                     for o in c["estate_outages"]]))

    if (c.get("estate_link_sla") or {}).get("groups"):
        groups = c["estate_link_sla"]["groups"]
        out.append(("link_sla_combined",
                    ["group", "site", "combined_availability_pct", "combined_down_seconds",
                     "combined_outages", "longest_outage_seconds", "target_pct", "met"],
                    [[g["name"], g["site"] or "", g["combined_availability_pct"],
                      round(g["combined_down_seconds"]), g["combined_outages"],
                      round(g["combined_longest_seconds"]), g["combined_target_pct"],
                      "" if g["combined_met"] is None else g["combined_met"]]
                     for g in groups]))
        out.append(("link_sla_per_link",
                    ["group", "role", "isp", "circuit", "device", "ip", "interface",
                     "availability_pct", "down_seconds", "outages", "longest_outage_seconds",
                     "maintenance_seconds", "target_pct", "met"],
                    [[g["name"], m["role"], m["isp"] or "", m["circuit"] or "", m["device"],
                      m["ip"], m["interface"], m["availability_pct"], round(m["down_seconds"]),
                      m["outages"], round(m["longest_outage_seconds"]),
                      round(m["maintenance_seconds"]), m["target_pct"],
                      "" if m["met"] is None else m["met"]]
                     for g in groups for m in g["members"]]))

    if c.get("estate_roster") is not None:
        out.append(("device_roster",
                    ["ip", "hostname", "vendor", "model", "os", "type",
                     "location", "reachability", "snmp", "state_since",
                     "open_alerts", "worst_severity", "software", "links",
                     "last_polled", "first_recorded", "record_last_changed"],
                    [[r["ip"], r["hostname"], r["vendor"],
                      r["model"], r["os"], r["type"],
                      r["location"], r["status"], r["snmp"],
                      _fmt_dt(r.get("state_since")) if r.get("state_since") else "",
                      r["open_alerts"], r["worst_severity"],
                      r["software_count"], r["link_count"],
                      _fmt_dt(r["last_metric_at"]) if r["last_metric_at"] else "never",
                      _fmt_dt(r["first_seen"]), _fmt_dt(r["last_changed"])]
                     for r in c["estate_roster"]]))

    if c.get("estate_devices", {}).get("blocks"):
        d = c["estate_devices"]
        out.append(("per_device_detail",
                    ["ip", "hostname", "vendor", "model", "os", "type",
                     "location", "reachability", "snmp", "state_since",
                     "availability_pct", "down_seconds", "outages",
                     "longest_outage_seconds", "evidence", "open_alerts",
                     "worst_severity", "software", "links", "last_polled"],
                    [[b["ip"], b["hostname"], b["vendor"], b["model"], b["os"],
                      b["type"], b["location"], b["status"], b["snmp"],
                      _fmt_dt(b["state_since"]) if b["state_since"] else "",
                      b["availability_pct"],
                      round(b["down_seconds"]) if b["down_seconds"] is not None else "",
                      b["outages"],
                      round(b["longest_outage_seconds"])
                      if b["longest_outage_seconds"] is not None else "",
                      b["evidence"], b["open_alerts"], b["worst_severity"],
                      b["software_count"], b["link_count"],
                      _fmt_dt(b["last_metric_at"]) if b["last_metric_at"] else "never"]
                     for b in d["blocks"]]))
    return out


def _device_sheets(c: dict) -> list[tuple[str, list[str], list[list]]]:
    out = []
    if c.get("device_identity"):
        i = c["device_identity"]
        out.append(("identity", ["field", "value"], [
            ["ip_address", i["ip"]],
            ["display_name", i.get("display_name")],
            ["hostname", i["hostname"]],
            ["vendor", i["vendor"]],
            ["model", i["model"]],
            ["operating_system", i["os"]],
            ["device_type", i["type"]],
            ["location", i["location"]],
            ["reachability", i["status"]],
            ["snmp", i["snmp"]],
            ["first_recorded", _fmt_dt(i["first_seen"])],
            ["record_last_changed", _fmt_dt(i["last_changed"])],
            ["identity_fields_recorded",
             f"{i['fields_recorded']} of {i['fields_tracked']}"],
        ]))

    if c.get("device_monitoring"):
        m = c["device_monitoring"]
        out.append(("monitoring", ["field", "value"], [
            ["currently_polled", m["polled"]],
            ["window_hours", m["window_hours"]],
            ["last_datapoint",
             _fmt_dt(m["last_metric_at"]) if m["last_metric_at"] else "never"],
            ["series_total", m["series_total"]],
            ["open_alerts", m["open_alerts"]],
            ["open_critical", m["open_critical"]],
            ["open_warning", m["open_warning"]],
            ["resolved_alerts", m["resolved_alerts"]],
            ["oldest_open_hours", m["oldest_open_hours"]],
        ]))
        out.append(("metrics", ["metric", "series", "latest_value",
                                "collected", "note"],
                    [[r["metric"], r["series"], r["last_value"],
                      _fmt_dt(r["last_at"]), r["value_note"]]
                     for r in m["metrics"]]))
        out.append(("alerts", ["id", "severity", "message", "triggered",
                               "resolved", "hours_open"],
                    [[a["id"], a["severity"], a["message"],
                      _fmt_dt(a["triggered_at"]),
                      _fmt_dt(a["resolved_at"]) if a["resolved_at"] else "",
                      a["age_hours"]]
                     for a in m["alerts"]]))

    if c.get("device_software"):
        sw = c["device_software"]
        out.append(("software", ["package", "discovered"],
                    [[e["name"], _fmt_dt(e["discovered_at"])]
                     for e in sw["entries"]]))

    if c.get("device_topology"):
        t = c["device_topology"]
        out.append(("topology", ["neighbour_ip", "neighbour_hostname",
                                 "this_end", "far_end", "link_type",
                                 "direction"],
                    [[n["ip"], n["hostname"],
                      n["local_interface"], n["remote_interface"],
                      n["link_type"], n["direction"]]
                     for n in t["neighbours"]]))

    if c.get("device_history"):
        h = c["device_history"]
        out.append(("change_history",
                    ["seq", "occurred_at", "actor", "actor_type", "source_ip",
                     "action", "outcome"],
                    [[e["seq"], _fmt_dt(e["occurred_at"]), e["actor"],
                      e["actor_type"], e["source_ip"], e["action"],
                      e["outcome"]] for e in h["events"]]))
    return out


def render_csv(data: ReportData, report_id: int) -> bytes:
    """A zip of one CSV per section.

    A single flat CSV cannot hold a document with nine differently-shaped
    sections without inventing a column scheme that no spreadsheet
    understands. One file per section keeps each one loadable on its own.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for index, (name, header, rows) in enumerate(_sheets(data)):
            text = io.StringIO()
            writer = csv.writer(text, lineterminator="\n")
            writer.writerow(header)
            writer.writerows(rows)
            zf.writestr(f"{index:02d}-{name}.csv", text.getvalue())
        zf.writestr("README.txt", (
            f"{data.title}\n"
            f"Generated {_fmt_dt(data.generated_at)} by {data.generated_by}\n"
            f"Report reference R{report_id:06d}\n\n"
            "One CSV per section. 'attestation' carries the audit chain state\n"
            "this export was taken against, including what the verification\n"
            "does and does not prove.\n"
        ))
    return buf.getvalue()


# Excel rejects : \ / ? * [ ] in sheet names and caps them at 31
# characters. "Appendix: device roster" fails on the colon, which surfaces
# as a ValueError deep inside openpyxl and fails the whole report.
_SHEET_BANNED = str.maketrans({c: "-" for c in ':\\/?*[]'})


def _sheet_name(key: str) -> str:
    title = SECTION_TITLES.get(key, key)
    return title.translate(_SHEET_BANNED)[:31].strip() or key[:31]


def render_xlsx(data: ReportData, report_id: int) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    bold = Font(bold=True)

    for name, header, rows in _sheets(data):
        ws = wb.create_sheet(_sheet_name(name))
        ws.append(header)
        for cell in ws[1]:
            cell.font = bold
            cell.alignment = Alignment(vertical="top")
        for row in rows:
            ws.append(["" if v is None else v for v in row])
        ws.freeze_panes = "A2"
        for i, column in enumerate(header, start=1):
            widest = max(
                [len(str(column))] +
                [len(str(r[i - 1])) for r in rows[:200] if i <= len(r)]
            )
            ws.column_dimensions[get_column_letter(i)].width = min(60, widest + 2)

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# ── xml ────────────────────────────────────────────────────────────────────


def _xml_tag(name: str) -> str:
    """A column or section name as a legal XML element name.

    Column names here are our own and already tame, but a tag built from
    data is a tag that will eventually be illegal, and an unopenable
    document is a worse failure than an ugly one.
    """
    out = []
    for ch in str(name):
        out.append(ch if (ch.isalnum() or ch in "-_.") else "-")
    tag = "".join(out).strip("-.") or "value"
    if not (tag[0].isalpha() or tag[0] == "_"):
        tag = "_" + tag
    return tag


def _xml_value(el, value) -> None:
    """Write one value, distinguishing absent from empty.

    `recorded="false"` on an empty element rather than an empty string:
    this whole section of the product turns on the difference between "no
    value has ever been recorded" and "the recorded value is blank", and a
    consumer parsing the document has to be able to tell them apart as
    easily as a reader of the PDF can.
    """
    if value is None:
        el.set("recorded", "false")
        return
    if isinstance(value, bool):
        el.text = "true" if value else "false"
    elif isinstance(value, datetime):
        el.text = value.astimezone(timezone.utc).isoformat(timespec="seconds")
    else:
        el.text = str(value)


def render_xml(data: ReportData, report_id: int) -> bytes:
    """One XML document, for a consumer rather than a reader.

    Built from the same `_sheets()` the CSV and the workbook use, so the
    three tabular formats cannot disagree about what a report contains --
    which is the same rule that governs the PDF. The structure is
    section/row/field rather than a bespoke schema per section: a generic
    shape that a consumer can walk without being rewritten every time a
    section gains a column.
    """
    from xml.etree import ElementTree as ET

    root = ET.Element("nms-report")
    root.set("id", f"R{report_id:06d}")
    root.set("kind", data.kind)
    root.set("generated", data.generated_at.astimezone(timezone.utc)
             .isoformat(timespec="seconds"))

    meta = ET.SubElement(root, "metadata")
    for key, value in (
        ("title", data.title),
        ("scope", KIND_LABELS.get(data.kind, data.kind)),
        ("generated-by", data.generated_by),
        ("period-start", data.period_start),
        ("period-end", data.period_end),
    ):
        _xml_value(ET.SubElement(meta, _xml_tag(key)), value)

    att = data.attestation or {}
    if att:
        a = ET.SubElement(root, "attestation")
        for key in ("event_count", "head_seq", "head_hash", "verified",
                    "events_checked", "first_break_seq"):
            _xml_value(ET.SubElement(a, _xml_tag(key.replace("_", "-"))),
                       att.get(key))
        # Carried in the document, not just in the UI: a consumer that
        # reads `verified=true` and stops has drawn a wider conclusion than
        # the chain supports.
        _xml_value(ET.SubElement(a, "proves"), att.get("proves"))
        _xml_value(ET.SubElement(a, "does-not-prove"), att.get("does_not_prove"))

    sections = ET.SubElement(root, "sections")
    for name, header, rows in _sheets(data):
        sec = ET.SubElement(sections, "section")
        sec.set("name", name)
        sec.set("title", SECTION_TITLES.get(name, name.replace("_", " ")))
        sec.set("rows", str(len(rows)))
        tags = [_xml_tag(h) for h in header]
        for row in rows:
            r = ET.SubElement(sec, "row")
            for tag, value in zip(tags, row):
                _xml_value(ET.SubElement(r, tag), value)

    ET.indent(root, space="  ")
    return (b'<?xml version="1.0" encoding="UTF-8"?>\n'
            + ET.tostring(root, encoding="utf-8", xml_declaration=False))


RENDERERS = {"pdf": render_pdf, "csv": render_csv, "xlsx": render_xlsx,
             "xml": render_xml}
EXTENSIONS = {"pdf": "pdf", "csv": "zip", "xlsx": "xlsx", "xml": "xml"}
MEDIA_TYPES = {
    "pdf": "application/pdf",
    "csv": "application/zip",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "xml": "application/xml",
}
