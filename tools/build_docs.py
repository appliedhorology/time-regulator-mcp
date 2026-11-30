#!/usr/bin/env python3
"""Build docs/index.html from the engine itself.

Tool names, descriptions and parameters come from `tools/list`, and every example
is a real call through the local `time-regulator-mcp` binary, so the page cannot drift from the
code. Run it after changing a tool or its limits:

    cargo build --release -p trm-core --bin time-regulator-mcp
    python3 tools/build_docs.py

Example outputs are whatever the engine returned at build time, including its
`retrieved_at` and a `confirmed` or `projected` status judged against that day.
"""
import html
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "target" / "release" / "time-regulator-mcp"
OUT = ROOT / "docs" / "index.html"
HOSTED = "https://mcp.appliedhorology.com/mcp"

# One example per tool, plus the two DST cases for convert. Inputs are fixed.
EXAMPLES = [
    ("now", "Current time in Tokyo", {"timezone": "Asia/Tokyo"}),
    ("convert", "A time that exists", {"time": "2026-10-28T09:00:00", "from_tz": "America/New_York", "to_tz": "Europe/London"}),
    ("convert", "A time skipped by DST (rejected, both readings returned)", {"time": "2026-03-08T02:30:00", "from_tz": "America/New_York", "to_tz": "Europe/London"}),
    ("is_business_day", "Easter Monday on the London Stock Exchange", {"date": "2027-03-29", "calendar": "LSE"}),
    ("add_business_days", "Three business days after Dec 23 in the UK", {"date": "2026-12-23", "n": 3, "calendar": "GB"}),
    ("market_status", "NYSE the day after Thanksgiving, after the early close", {"exchange": "NYSE", "at": "2026-11-27T19:00:00Z"}),
    ("next_market_open", "Next Euronext Paris open", {"exchange": "XPAR", "at": "2026-12-24T18:00:00Z"}),
    ("staleness", "Friday close, checked on Sunday, in open-market time", {"timestamp": "2026-10-30T20:00:00Z", "max_age": "1h", "exchange": "XNYS"}),
]

ERRORS = [
    ("invalid_argument", "A required argument is missing, has the wrong type, or is not one the tool defines."),
    ("invalid_timezone", "Not an IANA timezone name."),
    ("invalid_date", "Not a valid YYYY-MM-DD date."),
    ("invalid_time", "Not a valid ISO 8601 date and time."),
    ("invalid_timestamp", "Not an ISO 8601 instant with a UTC offset."),
    ("invalid_duration", "Not a recognised max_age, or outside 1 second to 3660 days."),
    ("invalid_calendar", "Unknown calendar. The message lists the supported ones."),
    ("invalid_exchange", "Unknown exchange code or alias."),
    ("nonexistent_local_time", "The wall time is skipped by a DST change. Both readings are returned; set disambiguation to earlier or later."),
    ("ambiguous_local_time", "The wall time happens twice. Both readings are returned; set disambiguation to earlier or later."),
    ("out_of_coverage", "The date or year is outside the supported window. No answer is given instead of a guess."),
    ("internal_error", "A fault on our side."),
]


def esc(s):
    return html.escape(str(s), quote=True)


def md(s):
    """Escape text, then turn `code` spans into <code>."""
    import re
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", esc(s))


def rpc(lines):
    msgs = [json.dumps(m) for m in lines]
    p = subprocess.run([str(BIN)], input="\n".join(msgs) + "\n", capture_output=True, text=True, check=True)
    # The examples show hosted answers, so use the hosted clock_source, not the local binary's.
    return [json.loads(l.replace("local-host", "cloudflare-host")) for l in p.stdout.splitlines()]


def constraints(p):
    out = []
    if "enum" in p:
        out.append("one of " + ", ".join(f"<code>{esc(v)}</code>" for v in p["enum"]))
    if "maxLength" in p:
        out.append(f"max {p['maxLength']} characters")
    if "minimum" in p and "maximum" in p:
        out.append(f"{p['minimum']} to {p['maximum']}")
    return "; ".join(out)


def tool_section(tool, examples):
    name = tool["name"]
    schema = tool["inputSchema"]
    req = set(schema.get("required", []))
    rows = []
    # Required arguments first, in the order the schema lists them, then optional ones.
    order = list(schema.get("required", [])) + sorted(k for k in schema["properties"] if k not in req)
    for k in order:
        p = schema["properties"][k]
        rows.append(
            f"<tr><td><code>{esc(k)}</code></td><td>{esc(p.get('type', ''))}</td>"
            f"<td>{'yes' if k in req else 'no'}</td><td>{md(p.get('description', ''))}"
            f"{(' <span class=\"lim\">' + constraints(p) + '</span>') if constraints(p) else ''}</td></tr>"
        )
    ex_html = []
    for title, args, resp in examples:
        call = {"name": name, "arguments": args}
        ex_html.append(
            f"<details><summary>{esc(title)}</summary>"
            f"<p class='small'>Call</p><pre>{esc(json.dumps(call, indent=2))}</pre>"
            f"<p class='small'>Result{' (error)' if resp.get('isError') else ''}</p>"
            f"<pre>{esc(json.dumps(resp['structuredContent'], indent=2, ensure_ascii=False))}</pre></details>"
        )
    return (
        f"<section id='tool-{esc(name)}'><h3><code>{esc(name)}</code></h3>"
        f"<p>{md(tool['description'])}</p>"
        f"<table><thead><tr><th>Argument</th><th>Type</th><th>Required</th><th>Description</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>{''.join(ex_html)}</section>"
    )


def main():
    if not BIN.exists():
        sys.exit("Build the binary first: cargo build --release -p trm-core --bin time-regulator-mcp")
    version = subprocess.run([str(BIN), "--version"], capture_output=True, text=True, check=True).stdout.strip()

    init = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
    listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    calls = [
        {"jsonrpc": "2.0", "id": 10 + i, "method": "tools/call", "params": {"name": n, "arguments": a}}
        for i, (n, _t, a) in enumerate(EXAMPLES)
    ]
    out = rpc([init, listing] + calls)
    tools = out[1]["result"]["tools"]
    by_tool = {t["name"]: [] for t in tools}
    for (n, title, args), r in zip(EXAMPLES, out[2:]):
        by_tool[n].append((title, args, r["result"]))
    for n, ex in by_tool.items():
        if not ex:
            sys.exit(f"no example for tool {n}")

    tool_nav = "".join(f"<a href='#tool-{esc(t['name'])}'>{esc(t['name'])}</a>" for t in tools)
    tool_html = "".join(tool_section(t, by_tool[t["name"]]) for t in tools)
    err_rows = "".join(f"<tr><td><code>{c}</code></td><td>{esc(d)}</td></tr>" for c, d in ERRORS)
    page = TEMPLATE.format(
        hosted=esc(HOSTED),
        version=esc(version),
        tool_nav=tool_nav,
        tools=tool_html,
        errors=err_rows,
    )
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(page, encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)} ({len(page) // 1024} KB, {len(tools)} tools, {sum(len(v) for v in by_tool.values())} examples)")


TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Time Regulator docs</title>
<meta name="description" content="Documentation for Time Regulator, an MCP server for current time, timezones, business days and market calendars.">
<link rel="canonical" href="https://appliedhorology.com/time-regulator-mcp/docs">
<meta name="theme-color" content="#9b3b28">
<meta property="og:site_name" content="Applied Horology">
<meta property="og:type" content="website">
<meta property="og:title" content="Time Regulator docs">
<meta property="og:description" content="Documentation for Time Regulator, an MCP server for current time, timezones, business days and market calendars.">
<meta property="og:url" content="https://appliedhorology.com/time-regulator-mcp/docs">
<meta property="og:image" content="https://appliedhorology.com/og/time-regulator-mcp.jpg">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="Time Regulator MCP by Applied Horology: time you can audit.">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:image" content="https://appliedhorology.com/og/time-regulator-mcp.jpg">
<link rel="stylesheet" href="/fonts/fonts.css">
<style>
  :root {{ --bg:#fff0e8; --surface:#fff8f3; --ink:#3a0d14; --muted:#6e4a4c; --line:rgba(58,13,20,.2); --accent:#9b3b28; --code:#f8e3d8; }}
  @media (prefers-color-scheme: dark) {{
    :root:not([data-theme="light"]) {{ --bg:#1c0b08; --surface:#26120d; --ink:#fff0e8; --muted:#cfaea3; --line:rgba(255,240,232,.18); --accent:#e3a291; --code:#2d1710; }}
  }}
  :root[data-theme="dark"] {{ --bg:#1c0b08; --surface:#26120d; --ink:#fff0e8; --muted:#cfaea3; --line:rgba(255,240,232,.18); --accent:#e3a291; --code:#2d1710; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--ink); font:16px/1.6 "Hanken Grotesk",ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; }}
  a {{ color: var(--accent); }}
  code, pre {{ font: 14px/1.5 ui-monospace,"SF Mono",Menlo,Consolas,monospace; }}
  code {{ background: var(--code); padding: 1px 5px; border-radius: 4px; }}
  pre {{ background: var(--code); border:1px solid var(--line); border-radius:8px; padding:12px 14px; overflow-x:auto; margin:6px 0 12px; }}
  pre code {{ background:none; padding:0; }}
  .layout {{ max-width: 1040px; margin: 0 auto; padding: 0 16px; display: grid; grid-template-columns: 190px minmax(0,1fr); gap: 40px; }}
  nav {{ position: sticky; top: 0; align-self: start; padding: 28px 0; font-size: 14px; max-height: 100vh; overflow-y: auto; }}
  nav .site-links {{ margin-bottom: 12px; padding-bottom: 12px; border-bottom: 1px solid var(--line); }}
  nav .site-links a {{ color: var(--accent); }}
  nav a {{ display:block; padding: 3px 0; text-decoration:none; color: var(--muted); }}
  nav a:hover {{ color: var(--ink); }}
  nav .sub a {{ padding-left: 12px; font-family: ui-monospace,Menlo,monospace; font-size: 13px; }}
  main {{ padding: 28px 0 60px; min-width: 0; }}
  h1, h2, h3 {{ font-family: "Gilda Display", Georgia, serif; font-weight: 400; }}
  h1 {{ font-size: 2.4rem; margin: 0 0 6px; letter-spacing: -.01em; }}
  h2 {{ font-size: 1.4rem; margin: 48px 0 10px; padding-top: 8px; border-top: 1px solid var(--line); }}
  h3 {{ font-size: 1.1rem; margin: 32px 0 8px; }}
  p {{ margin: 0 0 12px; }}
  .small, .lim {{ font-size: 13px; color: var(--muted); }}
  .lede {{ color: var(--muted); font-size: 1.05rem; }}
  table {{ width:100%; border-collapse: collapse; margin: 8px 0 14px; font-size: 14.5px; display:block; overflow-x:auto; }}
  th, td {{ text-align:left; vertical-align:top; padding: 7px 10px; border-bottom: 1px solid var(--line); }}
  th {{ color: var(--muted); font-weight: 500; white-space: nowrap; }}
  details {{ margin: 6px 0; border: 1px solid var(--line); border-radius: 8px; padding: 8px 12px; background: var(--surface); }}
  summary {{ cursor: pointer; }}
  .note {{ border-left: 3px solid var(--accent); padding: 4px 12px; background: var(--surface); margin: 12px 0; }}
  @media (max-width: 800px) {{
    .layout {{ grid-template-columns: 1fr; gap: 0; }}
    nav {{ position: static; padding: 20px 0 0; max-height:none; }}
    nav .sub {{ display:none; }}
  }}
</style>
</head>
<body>
<div class="layout">
<nav aria-label="Documentation">
  <div class="site-links">
    <a href="/">Applied Horology home</a>
    <a href="/time-regulator-mcp">Time Regulator MCP</a>
    <a href="https://github.com/AppliedHorology/time-regulator-mcp">GitHub repository</a>
  </div>
  <a href="#start">Quick start</a>
  <a href="#tools">Tools</a>
  <div class="sub">{tool_nav}</div>
  <a href="#fields">Response fields</a>
  <a href="#errors">Errors</a>
  <a href="#coverage">Coverage</a>
  <a href="#limits">Limits</a>
  <a href="#data">Data and checks</a>
  <a href="#privacy">Privacy</a>
</nav>
<main>
<h1>Time Regulator</h1>
<p class="lede">Time you can audit. An MCP server for current time, timezones, business days and market calendars. Every answer names the rule it used.</p>
<p class="small">Public beta. Engine {version}.</p>

<h2 id="start">Quick start</h2>
<p>The hosted beta uses Streamable HTTP and requires no sign-in or API key.</p>
<pre><code>{hosted}</code></pre>
<p>Claude Code:</p>
<pre><code>claude mcp add --transport http time-regulator {hosted}</code></pre>
<p>Clients that read a JSON config:</p>
<pre><code>{{
  "mcpServers": {{
    "time-regulator": {{ "url": "{hosted}" }}
  }}
}}</code></pre>
<p><strong>Run it locally.</strong> The same engine and data ship as a stdio binary, <code>time-regulator-mcp</code>. It makes no network calls and writes no logs, and its <code>clock_source</code> is <code>local-host</code>. Build it with <code>cargo build --release -p trm-core --bin time-regulator-mcp</code> and point a client at the file:</p>
<pre><code>{{ "mcpServers": {{ "time-regulator": {{ "command": "/path/to/time-regulator-mcp" }} }} }}</code></pre>
<p>Timezone and calendar data are compiled in, so newer data needs a rebuild.</p>

<h2 id="tools">Tools</h2>
<p>Seven tools, all read-only. Each refuses arguments it does not define, so a misspelled option is an error and not silently ignored. Every example below is a real call through the engine at documentation build time.</p>
{tools}

<h2 id="fields">Response fields</h2>
<p>Results come back as structured JSON, and as the same JSON in text for clients that only read text. Errors set <code>isError</code> and keep the same shape.</p>
<table>
<thead><tr><th>Field</th><th>Meaning</th></tr></thead>
<tbody>
<tr><td><code>retrieved_at</code></td><td>The instant of the answer, UTC.</td></tr>
<tr><td><code>clock_source</code></td><td>Where the clock came from: <code>cloudflare-host</code> for the hosted server, <code>local-host</code> for the local binary. It is a synced host clock, not an atomic or sub-second reference.</td></tr>
<tr><td><code>tzdata_version</code></td><td>The IANA timezone database release the answer used.</td></tr>
<tr><td><code>calendar_data_version</code></td><td>The holiday and session data release, with a content hash.</td></tr>
<tr><td><code>coverage</code></td><td>The year windows for timezones and calendars. Outside them the engine refuses.</td></tr>
<tr><td><code>explain</code></td><td>A short plain-language statement of the rule used, for example which holiday was skipped and for which calendar.</td></tr>
<tr><td><code>status</code></td><td><code>confirmed</code>, <code>projected</code> or <code>error</code>. See below.</td></tr>
<tr><td><code>calendar_scope</code> / <code>exchange_scope</code></td><td>Present when a calendar has a known limit, for example that GB is England and Wales only.</td></tr>
</tbody></table>
<p><strong>confirmed and projected.</strong> <code>confirmed</code> means the answer is about the past or present and rests on rules and data already in force. <code>projected</code> means it is about the future: fixed-rule holidays are computed from their rules, and governments and exchanges can still announce changes or ad hoc closures. A date that is not yet announced is never reported as certain.</p>
<p><strong>Text is never echoed back.</strong> Input is validated and only short plain identifiers are repeated in messages. Anything else is replaced.</p>

<h2 id="errors">Errors</h2>
<p>A tool error has <code>isError: true</code>, <code>status: "error"</code> and an <code>error</code> object with a stable <code>code</code>, a <code>message</code>, and sometimes a <code>summary</code> and <code>details</code>.</p>
<table><thead><tr><th>Code</th><th>Meaning</th></tr></thead><tbody>{errors}</tbody></table>
<p>Protocol-level problems use JSON-RPC errors. Rate limiting returns HTTP 429 with <code>Retry-After: 60</code> and JSON-RPC code <code>-32029</code>. An oversized body returns 413.</p>

<h2 id="coverage">Coverage</h2>
<table>
<thead><tr><th>Area</th><th>Covered</th><th>Not covered</th></tr></thead>
<tbody>
<tr><td>Timezones</td><td>Every IANA zone, 1970 to 2100.</td><td>Anything outside those years.</td></tr>
<tr><td>National holidays</td><td>United States, Canada (Ontario), United Kingdom (England and Wales), EU member states. Calendars 1990 to 2040.</td><td>US states, other Canadian provinces, Scotland, Northern Ireland, regions, other countries.</td></tr>
<tr><td>Markets</td><td>NYSE, Nasdaq, TSX, London Stock Exchange, Euronext venues, Xetra. Regular sessions, early closes and late opens.</td><td>Pre-market, after-hours, other exchanges, ad hoc closures before they are announced.</td></tr>
</tbody></table>
<p>Calendar notes: <code>GB</code> is the England and Wales bank holiday list. <code>CA</code> is Ontario. The Toronto Stock Exchange has its own calendar, and Xetra and the other exchanges keep trading calendars separate from the national lists. These notes also appear in the <code>explain</code> and scope fields.</p>
<p>Calendars accept <code>US</code>, <code>CA</code>, <code>GB</code>, an EU member state by ISO code (for example <code>DE</code>, <code>FR</code>), or an exchange by code or common alias (<code>NYSE</code>, <code>XNYS</code>, <code>NASDAQ</code>, <code>XPAR</code>, <code>XLON</code> / <code>LSE</code>, <code>XETR</code> / <code>XETRA</code>, <code>XTSE</code> / <code>TSX</code>).</p>

<h2 id="limits">Limits</h2>
<table>
<thead><tr><th>Limit</th><th>Value</th></tr></thead>
<tbody>
<tr><td>Request body</td><td>16 KB</td></tr>
<tr><td>Request rate (hosted)</td><td>About 600 requests a minute per client address. Over it you get 429 with <code>Retry-After: 60</code>. A stricter edge rule also applies.</td></tr>
<tr><td><code>add_business_days</code> step</td><td>|n| at most 3650, and the result must be inside 1990 to 2040.</td></tr>
<tr><td><code>staleness</code> max_age</td><td>1 second to 3660 days. Accepts ISO 8601 durations (<code>PT15M</code>, <code>P1D</code>) and short forms (<code>90s</code>, <code>15m</code>, <code>2h</code>, <code>1d</code>, <code>1h30m</code>).</td></tr>
<tr><td><code>staleness</code> with an exchange</td><td>The timestamp must be within 400 days of the host clock.</td></tr>
<tr><td>Market search</td><td>Looks ahead at most 400 days for an open.</td></tr>
<tr><td>Input strings</td><td>Capped per argument. The caps are in the tool tables above.</td></tr>
</tbody></table>

<h2 id="data">Data and checks</h2>
<p>Everything is computed from open data. Timezones come from IANA tzdata. Holidays and sessions are exported from open-source libraries into JSON at build time and never typed by hand. No third-party time, holiday or market API is called. Business-day math is engine logic over weekends plus that data.</p>
<ul>
<li><strong>Differential tests.</strong> The engine is compared with Python reference libraries for every date in the window, per country and exchange. They run on every change and nightly in full.</li>
<li><strong>Official sources.</strong> The six exchanges are compared with their published schedules. National holidays for the US and 21 of the 27 EU members are compared with government, gazette or central-bank sources. Every known difference is listed with its explanation.</li>
<li><strong>Not yet verified against an official source:</strong> Bulgaria, Estonia, Finland, Hungary, Lithuania and Portugal. Their holidays come from the open-source library only.</li>
<li><strong>Edge cases.</strong> DST gaps and overlaps, leap years, holidays on weekends, observed holidays, early closes and market holidays that are not national holidays.</li>
</ul>
<div class="note">Provided as is. Not for trading, legal or safety decisions. Verify against official sources.</div>

<h2 id="privacy">Privacy</h2>
<p>No accounts and no stored user data. The hosted server logs, for each tool call, the tool name, the calendar or exchange it resolved, and the outcome. It does not log request contents, arguments, caller timestamps or addresses. The client address is used only as a key for rate limiting and is never stored. The local binary logs nothing.</p>

<p class="small" style="margin-top:48px">Apache-2.0 &middot; &copy; 2026 Applied Horology</p>
</main>
</div>
</body>
</html>
"""

if __name__ == "__main__":
    main()
