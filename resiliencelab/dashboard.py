"""Server-rendered FastAPI dashboard and report sanitization."""

import copy
import html
import json
import re
from datetime import datetime
from urllib.parse import quote


STATUS_STYLES = {
    "PASS": ("PASS", "badge-pass"),
    "FAIL": ("FAIL", "badge-fail"),
    "INCONCLUSIVE": ("INCONCLUSIVE", "badge-warn"),
    "ABORTED": ("ABORTED", "badge-warn"),
    "BLOCKED": ("BLOCKED", "badge-muted"),
    "COMPLETE": ("COMPLETE", "badge-pass"),
    "NEEDS_ATTENTION": ("NEEDS_ATTENTION", "badge-fail"),
    "PENDING": ("PENDING", "badge-muted"),
}

RAW_ID_RE = re.compile(r"\bi-[0-9a-f]{8,17}\b")

CSS = """
:root { --bg: #0f172a; --card: #1e293b; --border: #334155; --text: #e2e8f0; --muted: #94a3b8;
        --pass: #16a34a; --fail: #dc2626; --warn: #d97706; --accent: #38bdf8; }
* { box-sizing: border-box; }
body { font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text);
       margin: 0; padding: 24px; line-height: 1.45; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
         gap: 12px; margin-bottom: 20px; border-bottom: 1px solid var(--border); padding-bottom: 12px; }
nav a { margin-right: 16px; font-weight: 600; }
.meta { color: var(--muted); font-size: 0.9rem; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin: 16px 0; }
.card { background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 14px 16px; }
.card h3 { margin: 0 0 6px; font-size: 0.85rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }
.val { font-size: 1.25rem; font-weight: 700; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: 0.8rem; font-weight: 700; }
.badge-pass { background: rgba(22,163,74,.2); color: #86efac; border: 1px solid var(--pass); }
.badge-fail { background: rgba(220,38,38,.2); color: #fca5a5; border: 1px solid var(--fail); }
.badge-warn { background: rgba(217,119,6,.2); color: #fcd34d; border: 1px solid var(--warn); }
.badge-muted { background: rgba(148,163,184,.18); color: #cbd5e1; border: 1px solid var(--muted); }
table { width: 100%; border-collapse: collapse; margin: 12px 0; background: var(--card);
        border: 1px solid var(--border); border-radius: 8px; overflow: hidden; }
th, td { text-align: left; padding: 9px 12px; border-bottom: 1px solid var(--border); font-size: 0.9rem; }
th { color: var(--muted); font-size: 0.8rem; text-transform: uppercase; }
.bar-wrap { width: 120px; background: #0b1220; border-radius: 4px; height: 10px; overflow: hidden; display: inline-block; vertical-align: middle; }
.bar { height: 100%; }
.bar-pass { background: var(--pass); }
.bar-fail { background: var(--fail); }
.btn { background: var(--accent); color: #0b1220; border: none; border-radius: 6px; padding: 7px 14px; font-weight: 700; cursor: pointer; }
.btn-secondary { background: transparent; color: var(--accent); border: 1px solid var(--accent); border-radius: 6px; padding: 6px 12px; font-weight: 600; display: inline-block; }
select { background: #0b1220; color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 6px 10px; }
.banner { padding: 10px 14px; border-radius: 6px; margin-bottom: 16px; border: 1px solid var(--warn); background: rgba(217,119,6,.15); color: #fde68a; }
.health-strip { display: flex; flex-wrap: wrap; gap: 4px; margin: 8px 0; }
.slot { padding: 3px 6px; border-radius: 4px; font-size: 0.75rem; font-family: monospace; }
"""


def _esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _badge(status: str | None) -> str:
    key = status or "PENDING"
    label, cls = STATUS_STYLES.get(key, (key, "badge-muted"))
    return f'<span class="badge {cls}">{_esc(label)}</span>'


def _fmt_pct(rate: float | None) -> str:
    return "Unknown" if rate is None else f"{rate * 100:.2f}%"


def _fmt_ms(ms: float | None) -> str:
    return "Unknown" if ms is None else f"{ms:.2f} ms"


def _fmt_s(sec: int | float | None) -> str:
    return "Unavailable" if sec is None else f"{sec} s"


def _page(title: str, body: str, *, rendered_at: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>{_esc(title)} | ResilienceLab</title><style>{CSS}</style></head>
<body>
<header>
  <div>
    <strong>ResilienceLab</strong>
    <span class="meta">Single-operator resilience ledger · Browser replay only</span>
  </div>
  <nav>
    <a href="/dashboard">Runs</a>
    <a href="/dashboard/compare">Compare</a>
    <a href="/profiles">Profiles JSON</a>
  </nav>
  <div class="meta">Last rendered: {_esc(rendered_at)}</div>
</header>
{body}
</body></html>"""


def sanitize_report(report: dict) -> dict:
    """Return a copy of report with raw EC2/container identifiers replaced by aliases."""
    clean = copy.deepcopy(report)
    aliases: dict[str, str] = {}

    def alias(raw: str | None, prefix: str = "replica") -> str | None:
        if raw is None:
            return None
        if raw not in aliases:
            aliases[raw] = f"{prefix}-{len(aliases) + 1}"
        return aliases[raw]

    if clean.get("lost") is not None:
        clean["lost"] = alias(str(clean["lost"]), "replica")
    if clean.get("replacement") is not None:
        clean["replacement"] = alias(str(clean["replacement"]), "replacement")

    def scrub_text(text: str) -> str:
        return RAW_ID_RE.sub(lambda m: alias(m.group(0), "replica") or m.group(0), text)

    clean["reasons"] = [scrub_text(r) for r in clean.get("reasons", [])]
    clean["diagnostics"] = [scrub_text(d) for d in clean.get("diagnostics", [])]
    clean["sanitized"] = True
    return clean


def timeline_summary(report: dict, health_rows: list[dict] | None = None) -> dict:
    """Extract fault marker, last good sample, peak error window, and telemetry gaps."""
    fault_at = report.get("observation_start")
    windows = list((report.get("baseline") or {}).get("windows", [])) + list(
        report.get("windows", [])
    )
    known_windows = [w for w in windows if w.get("error_rate") is not None]
    peak = (
        max(known_windows, key=lambda w: (w["error_rate"], -w["start_s"]))
        if known_windows
        else None
    )

    expected_replicas = (report.get("objectives") or {}).get("replicas")
    last_good = None
    if health_rows and fault_at:
        anchor = datetime.fromisoformat(fault_at)
        for row in health_rows:
            ids = row.get("healthy_ids")
            at = row.get("at")
            if ids is None or not at:
                continue
            offset_s = round((datetime.fromisoformat(at) - anchor).total_seconds())
            if offset_s < 0 and (
                expected_replicas is None or len(ids) == expected_replicas
            ):
                last_good = {
                    "at": at,
                    "offset_s": offset_s,
                    "healthy_count": len(ids),
                }
    if last_good is None:
        passing_base = [
            w
            for w in (report.get("baseline") or {}).get("windows", [])
            if w.get("passed")
        ]
        if passing_base:
            last_w = passing_base[-1]
            last_good = {
                "at": None,
                "offset_s": last_w["start_s"],
                "healthy_count": expected_replicas,
            }

    base = report.get("baseline") or {}
    gaps = {
        "missing_probes": report.get("missing", 0),
        "dropped_iterations": report.get("dropped", 0),
        "invalid_schedule": bool(report.get("invalid_schedule")),
        "missing_health_s": report.get("missing_health_s", []),
        "baseline_missing_probes": base.get("missing", 0),
        "baseline_missing_health_s": base.get("missing_health_s", []),
    }
    return {
        "fault_at": fault_at,
        "peak_window": peak,
        "last_good_sample": last_good,
        "telemetry_gaps": gaps,
    }


def render_run_list(
    runs: list[dict],
    reports: dict[str, dict],
    fixtures: list[str],
    *,
    rendered_at: str,
    notice: str | None = None,
) -> str:
    banner = f'<div class="banner">{_esc(notice)}</div>' if notice else ""
    options = "".join(
        f'<option value="{_esc(name)}">{_esc(name)}</option>' for name in fixtures
    )
    launcher = f"""
<div class="card" style="margin-bottom: 16px;">
  <h3>Run Offline Replay</h3>
  <form method="post" action="/dashboard/replay" style="display:flex; gap:10px; align-items:center; flex-wrap:wrap;">
    <label for="fixture">Fixture:</label>
    <select id="fixture" name="fixture">{options}</select>
    <button class="btn" type="submit">Queue replay run</button>
    <span class="meta">Simulated single-instance-loss-v1 only. AWS mode stays disabled in browser routes.</span>
  </form>
</div>"""

    rows_html = []
    for row in runs:
        rid = row["run_id"]
        rep = reports.get(rid)
        err = _fmt_pct(rep.get("error_rate")) if rep else "Pending"
        p95 = _fmt_ms(rep.get("p95_ms")) if rep else "Pending"
        svc = _fmt_s(rep.get("service_recovery_s")) if rep else "Pending"
        cap = _fmt_s(rep.get("capacity_recovery_s")) if rep else "Pending"
        rec = _fmt_s(rep.get("recovery_s")) if rep else "Pending"
        cleanup = _badge(rep.get("cleanup")) if rep else _badge("PENDING")
        mode_label = _esc(row["mode"]) + (" (sim)" if row["mode"] == "replay" else "")
        rows_html.append(
            f"""<tr>
  <td><input type="checkbox" name="runs" value="{_esc(rid)}"></td>
  <td><a href="/dashboard/runs/{_esc(rid)}"><code>{_esc(rid[:16])}</code></a></td>
  <td>{mode_label}</td>
  <td>{_esc(row["profile"])}</td>
  <td>{_esc(row["phase"])}</td>
  <td>{_badge(row["verdict"])}</td>
  <td>{err}</td>
  <td>{p95}</td>
  <td>{svc}</td>
  <td>{cap}</td>
  <td>{rec}</td>
  <td>{cleanup}</td>
  <td class="meta">{_esc(row["heartbeat"] or row["created"])}</td>
</tr>"""
        )

    table = (
        '<p class="meta">No runs recorded yet. Queue a replay fixture above or submit via API.</p>'
        if not rows_html
        else f"""<form method="get" action="/dashboard/compare">
<table>
  <thead><tr>
    <th></th><th>Run ID</th><th>Mode</th><th>Profile</th><th>Phase</th><th>Verdict</th>
    <th>Error Rate</th><th>p95</th><th>Service</th><th>Capacity</th><th>Overall</th><th>Cleanup</th><th>Last Update</th>
  </tr></thead>
  <tbody>{"".join(rows_html)}</tbody>
</table>
<button class="btn" type="submit">Compare selected runs</button>
</form>"""
    )
    return _page("Runs", banner + launcher + table, rendered_at=rendered_at)


def render_run_detail(
    row: dict,
    report: dict | None,
    events: list[dict],
    health_rows: list[dict],
    *,
    rendered_at: str,
) -> str:
    rid = row["run_id"]
    stale = row["phase"] != "FINISHED"
    stale_banner = (
        '<div class="banner">Run is in progress ('
        + _esc(row["phase"])
        + "). Data shown reflects last durable checkpoint at "
        + _esc(row["heartbeat"] or row["created"])
        + ".</div>"
        if stale
        else ""
    )

    if report is None:
        events_html = "".join(
            f"<tr><td>{_esc(e['seq'])}</td><td>{_esc(e['event'])}</td><td>{_esc(e['at'])}</td><td><code>{_esc(json.dumps(e['payload']))}</code></td></tr>"
            for e in events
        )
        body = f"""{stale_banner}
<div class="grid">
  <div class="card"><h3>Run ID</h3><div class="val"><code>{_esc(rid)}</code></div></div>
  <div class="card"><h3>Phase</h3><div class="val">{_esc(row["phase"])}</div></div>
  <div class="card"><h3>Mode / Profile</h3><div>{_esc(row["mode"])} · {_esc(row["profile"])}</div></div>
  <div class="card"><h3>Last Heartbeat</h3><div class="meta">{_esc(row["heartbeat"] or row["created"])}</div></div>
</div>
<p class="meta">Final report pending evaluation. <a href="/dashboard/runs/{_esc(rid)}">Refresh</a></p>
<table><thead><tr><th>#</th><th>Event</th><th>At</th><th>Payload</th></tr></thead><tbody>{events_html}</tbody></table>"""
        return _page(f"Run {rid[:12]}", body, rendered_at=rendered_at)

    sanitized = sanitize_report(report)
    markers = timeline_summary(report, health_rows)
    peak = markers["peak_window"]
    last_good = markers["last_good_sample"]
    gaps = markers["telemetry_gaps"]

    peak_text = (
        f"Window {peak['start_s']}–{peak['start_s'] + 10} s: {_fmt_pct(peak['error_rate'])} ({peak['failed']}/{peak['scheduled']})"
        if peak
        else "Unavailable"
    )
    last_good_text = (
        f"{last_good['offset_s']} s ({last_good['healthy_count']} healthy)"
        + (f" at {last_good['at']}" if last_good.get("at") else "")
        if last_good
        else "No healthy baseline sample"
    )
    gap_parts = [
        f"missing probes: {gaps['missing_probes']}",
        f"dropped: {gaps['dropped_iterations']}",
        f"missing health slots: {len(gaps['missing_health_s'])}"
        + (f" ({gaps['missing_health_s']})" if gaps["missing_health_s"] else ""),
    ]
    if gaps["invalid_schedule"]:
        gap_parts.append("invalid schedule")

    sim_note = (
        ' <span class="badge badge-muted">SIMULATION</span>'
        if report.get("simulation")
        else ""
    )

    cards = f"""{stale_banner}
<div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px;">
  <div>
    <h2 style="margin:0;">Run <code>{_esc(rid)}</code> {_badge(report.get("verdict"))} {_badge(report.get("cleanup"))}{sim_note}</h2>
    <div class="meta">Mode: {_esc(report.get("mode"))} · Profile: {_esc(report.get("profile"))} · Last heartbeat: {_esc(row["heartbeat"] or row["created"])}</div>
  </div>
  <div>
    <a class="btn-secondary" href="/runs/{_esc(rid)}/report/sanitized">Download sanitized JSON</a>
  </div>
</div>
<div class="grid">
  <div class="card"><h3>Error Rate</h3><div class="val">{_fmt_pct(report.get("error_rate"))}</div><div class="meta">{report.get("failed", 0)} failed / {report.get("scheduled", 0)} scheduled</div></div>
  <div class="card"><h3>Successful p95</h3><div class="val">{_fmt_ms(report.get("p95_ms"))}</div><div class="meta">Limit: {_esc((report.get("objectives") or {}).get("latency_ms"))} ms</div></div>
  <div class="card"><h3>Service Recovery</h3><div class="val">{_fmt_s(report.get("service_recovery_s"))}</div><div class="meta">Confirmed at: {_fmt_s(report.get("service_confirmed_s"))}</div></div>
  <div class="card"><h3>Capacity Recovery</h3><div class="val">{_fmt_s(report.get("capacity_recovery_s"))}</div><div class="meta">Confirmed at: {_fmt_s(report.get("capacity_confirmed_s"))} · Lost: {_esc(sanitized.get("lost") or "unknown")} · Repl: {_esc(sanitized.get("replacement") or "none")}</div></div>
  <div class="card"><h3>Overall Recovery</h3><div class="val">{_fmt_s(report.get("recovery_s"))}</div><div class="meta">Confirmed at: {_fmt_s(report.get("confirmed_s"))}</div></div>
</div>"""

    marker_box = f"""
<div class="card" style="margin-bottom:16px;">
  <h3>Timeline Markers &amp; Telemetry</h3>
  <ul>
    <li><strong>Fault timestamp (t0):</strong> {_esc(markers["fault_at"] or "Not started / Unknown")} (Provider status: {_esc(report.get("provider_status"))})</li>
    <li><strong>Last good sample:</strong> {_esc(last_good_text)}</li>
    <li><strong>Peak error window:</strong> {_esc(peak_text)}</li>
    <li><strong>Telemetry gaps:</strong> {_esc(", ".join(gap_parts))}</li>
    <li><strong>Reasons:</strong> {_esc("; ".join(sanitized.get("reasons", [])) or "All objectives and completeness checks passed")}</li>
    <li><strong>Diagnostics:</strong> {_esc("; ".join(sanitized.get("diagnostics", [])) or "None")}</li>
  </ul>
</div>"""

    all_windows = [
        ("Baseline", w) for w in (report.get("baseline") or {}).get("windows", [])
    ] + [("Observe", w) for w in report.get("windows", [])]
    win_rows = []
    for phase_label, w in all_windows:
        err = w.get("error_rate")
        pct = 0 if err is None else min(100.0, err * 100.0)
        if w.get("missing"):
            status_badge = _badge("INCONCLUSIVE")
        elif w.get("passed"):
            status_badge = _badge("PASS")
        else:
            status_badge = _badge("FAIL")
        bar_cls = "bar-pass" if w.get("passed") else "bar-fail"
        peak_flag = (
            ' <span class="badge badge-warn">PEAK</span>'
            if peak and w["start_s"] == peak["start_s"] and (w.get("failed") or 0) > 0
            else ""
        )
        win_rows.append(
            f"""<tr>
  <td>{_esc(phase_label)}</td>
  <td>{w["start_s"]}–{w["start_s"] + 10} s{peak_flag}</td>
  <td>{status_badge}</td>
  <td>{w["failed"]}/{w["scheduled"]} (missing {w["missing"]})</td>
  <td>{_fmt_pct(err)} <span class="bar-wrap"><span class="bar {bar_cls}" style="width:{pct:.1f}%"></span></span></td>
  <td>{_fmt_ms(w.get("p95_ms"))}</td>
</tr>"""
        )

    health_strip = ""
    if health_rows and markers["fault_at"]:
        anchor = datetime.fromisoformat(markers["fault_at"])
        expected_rep = (report.get("objectives") or {}).get("replicas")
        poll_s = (report.get("objectives") or {}).get("poll_s", 5)
        base_s = (report.get("objectives") or {}).get("baseline_s", 60)
        dur_s = (report.get("objectives") or {}).get("duration_s", 180)
        by_offset = {
            round((datetime.fromisoformat(h["at"]) - anchor).total_seconds()): h.get(
                "healthy_ids"
            )
            for h in health_rows
        }
        end_s = dur_s if report.get("observation_end_exclusive") else 0
        slots_range = range(-base_s, end_s, poll_s)
        slots = []
        for offset_s in slots_range:
            ids = by_offset.get(offset_s)
            if ids is None:
                cls, txt = "badge-fail", f"{offset_s}s:GAP"
            elif expected_rep and len(ids) < expected_rep:
                cls, txt = "badge-warn", f"{offset_s}s:{len(ids)}/{expected_rep}"
            else:
                cls, txt = "badge-pass", f"{offset_s}s:{len(ids)}"
            slots.append(f'<span class="slot {cls}">{_esc(txt)}</span>')
        health_strip = (
            '<div class="card" style="margin-bottom:16px;"><h3>Health Sample Timeline (5 s slots)</h3><div class="health-strip">'
            + "".join(slots)
            + "</div></div>"
        )

    events_html = "".join(
        f"<tr><td>{_esc(e['seq'])}</td><td>{_esc(e['event'])}</td><td>{_esc(e['at'])}</td><td><code>{_esc(json.dumps(e['payload']))}</code></td></tr>"
        for e in events
    )
    windows_table = f"""
<h3>Ten-Second Search Windows</h3>
<table>
  <thead><tr><th>Phase</th><th>Window</th><th>Status</th><th>Failed / Scheduled</th><th>Error Rate</th><th>p95</th></tr></thead>
  <tbody>{"".join(win_rows)}</tbody>
</table>"""
    events_table = f"""
<h3>Ledger Events</h3>
<table>
  <thead><tr><th>#</th><th>Event</th><th>Timestamp</th><th>Payload</th></tr></thead>
  <tbody>{events_html}</tbody>
</table>"""
    return _page(
        f"Run {rid[:12]}",
        cards + marker_box + health_strip + windows_table + events_table,
        rendered_at=rendered_at,
    )


def render_compare(entries: list[dict], *, rendered_at: str) -> str:
    if not entries:
        return _page(
            "Compare",
            '<p class="meta">No finalized runs available to compare yet. <a href="/dashboard">Return to runs</a>.</p>',
            rendered_at=rendered_at,
        )

    combos = {(e["report"].get("mode"), e["report"].get("profile")) for e in entries}
    mismatch_warn = (
        '<div class="banner">Selected runs span different modes or profiles; compare metrics within matching mode/profile pairs only.</div>'
        if len(combos) > 1
        else ""
    )

    rec_vals = [
        e["report"]["recovery_s"]
        for e in entries
        if e["report"].get("recovery_s") is not None
    ]
    err_vals = [
        e["report"]["error_rate"]
        for e in entries
        if e["report"].get("error_rate") is not None
    ]
    summary_note = (
        f"Sample count: {len(entries)} runs"
        + (
            f" · Recovery observations ({len(rec_vals)}): {', '.join(str(v) + ' s' for v in rec_vals)} (mean {sum(rec_vals) / len(rec_vals):.1f} s)"
            if rec_vals
            else " · No complete recovery observations"
        )
        + (
            f" · Mean error rate: {sum(err_vals) / len(err_vals) * 100:.2f}%"
            if err_vals
            else ""
        )
    )

    rows = []
    for e in entries:
        rep = sanitize_report(e["report"])
        rid = rep["run_id"]
        markers = timeline_summary(rep)
        peak = markers["peak_window"]
        peak_str = (
            f"{peak['start_s']} s ({_fmt_pct(peak['error_rate'])})" if peak else "—"
        )
        rows.append(
            f"""<tr>
  <td><a href="/dashboard/runs/{_esc(rid)}"><code>{_esc(rid[:16])}</code></a></td>
  <td>{_esc(rep.get("mode"))}</td>
  <td>{_esc(rep.get("profile"))}</td>
  <td>{_badge(rep.get("verdict"))}</td>
  <td>{rep.get("failed", 0)}/{rep.get("scheduled", 0)} (miss {rep.get("missing", 0)})</td>
  <td>{_fmt_pct(rep.get("error_rate"))}</td>
  <td>{peak_str}</td>
  <td>{_fmt_ms(rep.get("p95_ms"))}</td>
  <td>{_fmt_s(rep.get("service_recovery_s"))}</td>
  <td>{_fmt_s(rep.get("capacity_recovery_s"))}</td>
  <td>{_fmt_s(rep.get("recovery_s"))}</td>
  <td>{_badge(rep.get("cleanup"))}</td>
  <td class="meta">{_esc("; ".join(rep.get("reasons", [])) or "Pass")}</td>
</tr>"""
        )

    body = f"""{mismatch_warn}
<div class="card" style="margin-bottom:16px;"><h3>Comparison Summary</h3><div>{_esc(summary_note)}</div></div>
<table>
  <thead><tr>
    <th>Run ID</th><th>Mode</th><th>Profile</th><th>Verdict</th><th>Failed / Sched</th>
    <th>Error Rate</th><th>Peak Window</th><th>p95</th><th>Service</th><th>Capacity</th><th>Overall</th><th>Cleanup</th><th>Reasons</th>
  </tr></thead>
  <tbody>{"".join(rows)}</tbody>
</table>"""
    return _page("Compare Runs", body, rendered_at=rendered_at)


def redirect_with_notice(path: str, notice: str) -> str:
    return f"{path}?notice={quote(notice)}"
