#!/usr/bin/env python3
"""AI Cost & Waste Report — an add-on built on top of Belay Local.

Belay (open source, MIT, (c) Doplex Labs) detects recurring waste in AI coding
agent sessions. This script talks to Belay's local MCP server over stdio, pulls
its stats, top issues and sessions, and renders a one-page HTML report aimed at
managers: what the waste costs, where it comes from, what to fix, and what it
would cost across a team.

Usage:
  python3 report.py                       # writes ai-cost-report.html
  python3 report.py --redact              # hide project names (safe for demos)
  python3 report.py --team-size 40 --inr-rate 84 --out team.html
"""

import argparse
import datetime as dt
import html
import json
import os
import shutil
import subprocess
import sys
from collections import defaultdict

PROTOCOL = "2025-06-18"

DETECTOR_LABELS = {
    "compaction_before_completion": "Context ran out before the work was verified",
    "retry_loop": "Agent retried the same failing command",
    "cold_start_cost": "Agent re-learned the project from scratch",
    "failure_repaired": "Agent hit a failure it had already solved before",
}


# ---------------------------------------------------------------- Belay access

class BelayClient:
    """Minimal MCP stdio client for `belay mcp`."""

    def __init__(self, binary):
        self.proc = subprocess.Popen(
            [binary, "mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self.next_id = 1
        self._request("initialize", {
            "protocolVersion": PROTOCOL,
            "capabilities": {},
            "clientInfo": {"name": "ai-cost-report", "version": "0.1"},
        })
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _send(self, msg):
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def _request(self, method, params):
        req_id = self.next_id
        self.next_id += 1
        self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            msg = json.loads(line)
            if msg.get("id") != req_id:
                continue
            if "error" in msg:
                raise RuntimeError(f"{method}: {msg['error']}")
            return msg["result"]
        raise RuntimeError("Belay MCP server closed the connection")

    def call(self, tool, **args):
        result = self._request("tools/call", {"name": tool, "arguments": args})
        if result.get("isError"):
            raise RuntimeError(f"{tool}: {result.get('content')}")
        return result["structuredContent"]["readmodel"]

    def close(self):
        self.proc.stdin.close()
        self.proc.terminate()


def find_belay():
    for candidate in (shutil.which("belay"), os.path.expanduser("~/.local/bin/belay")):
        if candidate and os.path.exists(candidate):
            return candidate
    sys.exit("Belay not found. Install it first: https://getbelay.vercel.app")


def fetch(client):
    stats_model = client.call("get_stats")
    stats = dict(stats_model["data"], data_through=stats_model.get("data_through", ""))
    issues = client.call("get_top_issues", limit=5)["data"]
    sessions, cursor = [], None
    while True:
        args = {"limit": 100}
        if cursor:
            args["cursor"] = cursor
        page = client.call("list_sessions", **args)
        sessions.extend(page["data"])
        cursor = page.get("next_cursor")
        if not page.get("has_more") or not cursor:
            break
    return stats, issues, sessions


# ---------------------------------------------------------------- analysis

def project_name(issue):
    ident = (issue.get("project") or {}).get("identity") or "unknown"
    return ident.rstrip("/").split("/")[-1]


def analyse(stats, issues, sessions, redact):
    aliases = {}

    def alias(name):
        if not redact:
            return name
        if name not in aliases:
            aliases[name] = f"Project {chr(ord('A') + len(aliases))}"
        return aliases[name]

    rows = []
    by_project = defaultdict(lambda: {"usd": 0.0, "minutes": 0.0, "tokens": 0})
    by_cause = defaultdict(float)
    for issue in issues:
        cost = issue.get("cost") or {}
        usd = cost.get("wasted_usd") or 0.0
        minutes = cost.get("wasted_minutes") or 0.0
        tokens = cost.get("wasted_tokens") or 0
        proj = alias(project_name(issue))
        cause = DETECTOR_LABELS.get(issue["detector_id"], issue["detector_id"].replace("_", " "))
        by_project[proj]["usd"] += usd
        by_project[proj]["minutes"] += minutes
        by_project[proj]["tokens"] += tokens
        by_cause[cause] += usd
        fix = issue.get("suggested_fix") or {}
        rows.append({
            "cause": cause,
            "project": proj,
            "usd": usd,
            "minutes": minutes,
            "tokens": tokens,
            "lower_bound": cost.get("lower_bound", False),
            "sessions": issue.get("session_count", 0),
            "fix": fix.get("rationale", ""),
            "fix_file": fix.get("target_file", ""),
            "trend": [w["count"] for w in issue.get("trend", [])],
        })

    total_usd = sum(r["usd"] for r in rows)
    total_min = sum(r["minutes"] for r in rows)
    total_tok = sum(r["tokens"] for r in rows)

    starts = [s["started_at"] for s in sessions if s.get("started_at")]
    ends = [s["ended_at"] for s in sessions if s.get("ended_at")]
    first = min(starts)[:10] if starts else None
    last = max(ends)[:10] if ends else None
    days = 1
    if first and last:
        days = max(1, (dt.date.fromisoformat(last) - dt.date.fromisoformat(first)).days + 1)

    harness = stats.get("harness_counts", {})
    return {
        "rows": rows,
        "by_project": sorted(by_project.items(), key=lambda kv: -kv[1]["usd"]),
        "by_cause": sorted(by_cause.items(), key=lambda kv: -kv[1]),
        "total_usd": total_usd,
        "total_min": total_min,
        "total_tok": total_tok,
        "sessions": stats.get("session_count", len(sessions)),
        "events": stats.get("event_count", 0),
        "outcomes": stats.get("outcome_counts", {}),
        "harness": harness,
        "first": first,
        "last": last,
        "days": days,
        "data_through": stats.get("data_through", "")[:16].replace("T", " "),
    }


# ---------------------------------------------------------------- rendering

def money(usd, rate):
    inr = usd * rate
    if inr >= 1e7:
        return f"₹{inr / 1e7:.2f} Cr"
    if inr >= 1e5:
        return f"₹{inr / 1e5:.1f} lakh"
    return f"₹{inr:,.0f}"


def sparkline(counts):
    if not counts or max(counts) == 0:
        return ""
    w, h, n = 96, 22, len(counts)
    peak = max(counts)
    pts = " ".join(
        f"{i * (w - 4) / max(1, n - 1) + 2:.1f},{h - 3 - c / peak * (h - 6):.1f}"
        for i, c in enumerate(counts)
    )
    return (f'<svg class="spark" viewBox="0 0 {w} {h}" aria-hidden="true">'
            f'<polyline points="{pts}" fill="none" stroke="currentColor" stroke-width="1.6" '
            f'stroke-linejoin="round" stroke-linecap="round"/></svg>')


def fix_target(path):
    return f" <code>{html.escape(path)}</code>" if path else ""


def bars(items, total, rate):
    out = []
    for label, usd in items:
        pct = 100 * usd / total if total else 0
        out.append(
            f'<div class="bar-row"><div class="bar-label">{html.escape(label)}</div>'
            f'<div class="bar-track"><div class="bar-fill" style="width:{max(pct, 1.5):.1f}%"></div></div>'
            f'<div class="bar-val">{money(usd, rate)} <span class="muted">{pct:.0f}%</span></div></div>'
        )
    return "\n".join(out)


def render(a, team_size, rate):
    per_dev_month_usd = a["total_usd"] / a["days"] * 30
    team_year_usd = per_dev_month_usd * 12 * team_size
    team_hours_year = a["total_min"] / 60 / a["days"] * 30 * 12 * team_size
    fixable_share = 0.6  # assumption shown on the page: guidance removes ~60% of repeat waste

    issue_rows = "\n".join(
        f"<tr><td><strong>{html.escape(r['cause'])}</strong>"
        f"<div class='muted small'>{html.escape(r['project'])} · {r['sessions']} session(s)</div></td>"
        f"<td class='num'>{money(r['usd'], rate)}{'+' if r['lower_bound'] else ''}"
        f"<div class='muted small'>{r['minutes']:.0f} min · {r['tokens'] / 1e6:.1f}M tokens</div></td>"
        f"<td class='trend'>{sparkline(r['trend'])}</td>"
        f"<td>{html.escape(r['fix'])}{fix_target(r['fix_file'])}</td></tr>"
        for r in a["rows"]
    )
    proj_items = [(p, v["usd"]) for p, v in a["by_project"]]
    harness = " · ".join(f"{k}: {v:,} events" for k, v in a["harness"].items())
    oc = a["outcomes"]
    generated = dt.datetime.now().strftime("%d %b %Y, %H:%M")

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI Cost &amp; Waste Report</title>
<style>
:root {{
  --bg:#f7f6f3; --card:#ffffff; --ink:#1c1b19; --muted:#6b6862; --line:#e4e1da;
  --accent:#c2410c; --accent-soft:#fbe9df; --good:#15803d; --track:#efece6;
}}
@media (prefers-color-scheme: dark) {{ :root:not([data-theme="light"]) {{
  --bg:#141312; --card:#1d1c1a; --ink:#f1efea; --muted:#a19d95; --line:#2f2d2a;
  --accent:#fb923c; --accent-soft:#3a2416; --good:#4ade80; --track:#2a2826;
}} }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--ink);
  font:15px/1.5 -apple-system, "Segoe UI", Inter, system-ui, sans-serif; }}
main {{ max-width:1040px; margin:0 auto; padding:40px 16px 64px; }}
header p {{ margin:4px 0 0; }}
h1 {{ font-size:28px; margin:0; letter-spacing:-0.01em; }}
h2 {{ font-size:15px; text-transform:uppercase; letter-spacing:.06em; color:var(--muted); margin:36px 0 12px; }}
.muted {{ color:var(--muted); }} .small {{ font-size:13px; }}
.hero {{ margin-top:28px; background:var(--card); border:1px solid var(--line); border-radius:14px; padding:28px; }}
.hero .big {{ font-size:48px; font-weight:700; color:var(--accent); letter-spacing:-0.02em; line-height:1.1; }}
.tiles {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; margin-top:20px; }}
.tile {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px 18px; }}
.tile .v {{ font-size:26px; font-weight:650; font-variant-numeric:tabular-nums; }}
.tile .l {{ color:var(--muted); font-size:13px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:18px 20px; }}
.bar-row {{ display:grid; grid-template-columns:minmax(120px,280px) 1fr 130px; gap:12px; align-items:center; padding:6px 0; }}
.bar-track {{ background:var(--track); border-radius:6px; height:12px; overflow:hidden; }}
.bar-fill {{ background:var(--accent); height:100%; border-radius:6px; }}
.bar-val {{ text-align:right; font-variant-numeric:tabular-nums; }}
.table-wrap {{ overflow-x:auto; }}
table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); border-radius:12px; overflow:hidden; }}
th, td {{ text-align:left; padding:12px 14px; border-bottom:1px solid var(--line); vertical-align:top; }}
th {{ font-size:12px; text-transform:uppercase; letter-spacing:.05em; color:var(--muted); font-weight:600; }}
tr:last-child td {{ border-bottom:0; }}
td.num {{ white-space:nowrap; font-variant-numeric:tabular-nums; font-weight:600; }}
td.trend {{ color:var(--accent); width:110px; }}
.spark {{ width:96px; height:22px; }}
code {{ background:var(--track); padding:1px 6px; border-radius:4px; font-size:12px; }}
.projection {{ background:var(--accent-soft); border:1px solid var(--line); border-radius:14px; padding:22px 24px; }}
.projection .v {{ font-size:30px; font-weight:700; }}
.projection .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:16px; margin-top:10px; }}
.save {{ color:var(--good); }}
footer {{ margin-top:40px; font-size:13px; color:var(--muted); border-top:1px solid var(--line); padding-top:16px; }}
@media (max-width:640px) {{
  .hero .big {{ font-size:36px; }}
  .bar-row {{ grid-template-columns:1fr 100px; }}
  .bar-track {{ grid-column:1 / -1; grid-row:2; }}
}}
</style></head>
<body><main>
<header>
  <h1>AI Cost &amp; Waste Report</h1>
  <p class="muted">Where AI coding agents spent money on work that didn't move the task forward ·
  {a['first']} → {a['last']} ({a['days']} days) · generated {generated}</p>
</header>

<section class="hero">
  <div class="muted">Measured waste from recurring agent problems</div>
  <div class="big">{money(a['total_usd'], rate)}</div>
  <div class="muted">≈ ${a['total_usd']:,.2f} · {a['total_tok'] / 1e6:,.0f}M tokens · {a['total_min'] / 60:,.1f} hours of agent time</div>
  <div class="tiles">
    <div class="tile"><div class="v">{a['sessions']}</div><div class="l">agent sessions analysed</div></div>
    <div class="tile"><div class="v">{a['events']:,}</div><div class="l">events · {html.escape(harness)}</div></div>
    <div class="tile"><div class="v">{oc.get('failed', 0)} / {oc.get('succeeded', 0)}</div><div class="l">failed vs succeeded tool outcomes</div></div>
    <div class="tile"><div class="v">{money(per_dev_month_usd, rate)}</div><div class="l">waste per developer per month (run-rate)</div></div>
  </div>
</section>

<h2>Where the money goes — by cause</h2>
<div class="card">{bars(a['by_cause'], a['total_usd'], rate)}</div>

<h2>By project</h2>
<div class="card">{bars(proj_items, a['total_usd'], rate)}</div>

<h2>Top recurring issues &amp; the fix for each</h2>
<div class="table-wrap"><table>
<thead><tr><th>Issue</th><th>Cost</th><th>8-week trend</th><th>Recommended fix</th></tr></thead>
<tbody>{issue_rows}</tbody></table></div>

<h2>If this were the whole team</h2>
<section class="projection">
  <div class="muted small">Projection for a team of <strong>{team_size}</strong> developers with the same usage pattern.</div>
  <div class="grid">
    <div><div class="v">{money(team_year_usd, rate)}</div><div class="muted small">projected yearly waste</div></div>
    <div><div class="v">{team_hours_year:,.0f} h</div><div class="muted small">projected yearly agent hours lost</div></div>
    <div><div class="v save">{money(team_year_usd * fixable_share, rate)}</div><div class="muted small">recoverable if the fixes above remove ~{fixable_share:.0%} of repeat waste (assumption)</div></div>
  </div>
</section>

<footer>
  Data source: <strong>Belay Local</strong> (open source, MIT, © Doplex Labs), read over its local MCP server;
  data through {a['data_through']} UTC. Cost figures are Belay's estimates from public model prices, converted at
  ₹{rate:g}/USD. Team figures are linear projections, not measurements. Nothing in this report left the machine.
  <br>Report add-on: ai-cost-report v0.1.
</footer>
</main></body></html>
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="ai-cost-report.html")
    ap.add_argument("--team-size", type=int, default=25)
    ap.add_argument("--inr-rate", type=float, default=84.0, help="INR per USD")
    ap.add_argument("--redact", action="store_true", help="replace project names with Project A, B, …")
    args = ap.parse_args()

    client = BelayClient(find_belay())
    try:
        stats, issues, sessions = fetch(client)
    finally:
        client.close()

    analysis = analyse(stats, issues, sessions, args.redact)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(render(analysis, args.team_size, args.inr_rate))
    print(f"Wrote {args.out}: {money(analysis['total_usd'], args.inr_rate)} measured waste "
          f"across {len(analysis['rows'])} recurring issues, {analysis['sessions']} sessions.")


if __name__ == "__main__":
    main()
