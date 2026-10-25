#!/usr/bin/env python3
"""Verify the engine's London Stock Exchange (XLON) and United Kingdom (GB) calendars
against official sources, and list every difference and everything unverified.

Sources:
  * London Stock Exchange, Business days page (lists non-trading days and half days
    from the current date forward, and states that the exchange recognises the public
    and bank holidays of England and Wales):
    https://www.londonstockexchange.com/equities-trading/business-days
  * UK Government bank holidays for England and Wales, 2019 onward:
    https://www.gov.uk/bank-holidays.json
  * London Stock Exchange, Millennium Exchange and TRADEcho Business Parameters
    (XLSX linked from the Business days page): regular trading hours of the main
    order book (SETS-L1), standard and early-close days.

    python3 tests/oracle/official_lse.py --fetch   # re-download and re-parse
    python3 tests/oracle/official_lse.py           # compare the engine with the saved fixture

Fetching writes tests/official/lse.json.
"""
import argparse
import datetime as dt
import hashlib
import html
import io
import json
import re
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
FIXTURE = ROOT / "tests" / "official" / "lse.json"
ENGINE = ROOT / "target" / "release" / "engine_eval"
PAGE = "https://www.londonstockexchange.com/equities-trading/business-days"
GOVUK = "https://www.gov.uk/bank-holidays.json"
PARAMS = "https://www.londonstockexchange.com/content/dam/lse/en_us/documents/technical-library/millennium-exchange-and-tradecho-business-parameters.xlsx"

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
WD = r"(?:Mon|Tues|Wednes|Thurs|Fri)day"


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read()


def page_text(raw: bytes) -> str:
    t = raw.decode("utf8", "replace")
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", t, flags=re.S)
    t = html.unescape(re.sub(r"<[^>]+>", "\n", t))
    t = re.sub(r"[ \t\xa0]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t)


def parse_page(text: str):
    """Entries: date, name, kind ('closed' or 'half')."""
    out = []
    parts = re.split(rf"\n(?=(?:{WD}) \d{{1,2}} (?:{'|'.join(MONTHS)}) \d{{4}}\n)", text)
    for part in parts:
        m = re.match(rf"({WD}) (\d{{1,2}}) ({'|'.join(MONTHS)}) (\d{{4}})\n([^\n]+)\n(.*)", part, flags=re.S)
        if not m:
            continue
        _, d, mon, y, name, rest = m.groups()
        rest = rest.split("Documents and downloads")[0]
        date = dt.date(int(y), MONTHS.index(mon) + 1, int(d))
        if "NON-trading day" in rest:
            kind = "closed"
        elif "closing process commences from 12:30" in rest:
            kind = "half"
        else:
            sys.exit(f"cannot classify LSE page entry {date} {name!r}: {rest[:80]!r}")
        out.append({"date": date.isoformat(), "name": name.strip(), "kind": kind})
    return out


def parse_params(raw: bytes):
    """SETS-L1 regular trading start and end on standard and early-close days, as HH:MM."""
    z = zipfile.ZipFile(io.BytesIO(raw))
    ss = [re.sub(r"<[^>]+>", "", x) for x in re.findall(r"<si>(.*?)</si>", z.read("xl/sharedStrings.xml").decode(), flags=re.S)]
    rels = {}
    for m in re.finditer(r"<Relationship [^>]*>", z.read("xl/_rels/workbook.xml.rels").decode()):
        tag = m.group(0)
        rels[re.search(r'Id="([^"]+)"', tag).group(1)] = re.search(r'Target="([^"]+)"', tag).group(1)
    sheets = {}
    for m in re.finditer(r"<sheet [^>]*>", z.read("xl/workbook.xml").decode()):
        tag = m.group(0)
        sheets[re.search(r'name="([^"]+)"', tag).group(1)] = re.search(r'r:id="([^"]+)"', tag).group(1)
    path = "xl/" + rels[sheets["Trading Cycles"]].replace("/xl/", "").lstrip("/").replace("xl/", "")
    sh = z.read(path).decode()
    rows = []
    for rn, body in re.findall(r'<row [^>]*r="(\d+)"[^>]*>(.*?)</row>', sh, flags=re.S):
        vals = {}
        for col, attr, cell in re.findall(r'<c r="([A-Z]+)\d+"([^>]*?)(?:/>|>(.*?)</c>)', body, flags=re.S):
            v = re.search(r"<v>(.*?)</v>", cell or "")
            if v:
                vals[col] = ss[int(v.group(1))] if 't="s"' in attr else v.group(1)
        rows.append((int(rn), vals))

    def hm(x):
        if isinstance(x, str) and x.startswith("*"):
            return x[1:6]
        f = float(x)
        mins = round(f * 24 * 60)
        return f"{mins // 60:02d}:{mins % 60:02d}"

    start = next(i for i, (_, v) in enumerate(rows) if v.get("A") == "SETS-L1")
    block = []
    for _, v in rows[start:start + 12]:
        block.append(v)
        if v.get("A") == "Segment/Sectors:":
            break
    reg = next(v for v in block if v.get("B") == "Regular Trading")
    close_call = next(v for v in block if v.get("B") == "Closing Auction Call")
    return {
        "segment": "SETS-L1",
        "regular_trading_start": hm(reg["C"]),
        "regular_trading_end_standard_day": hm(reg["D"]),
        "regular_trading_end_early_close_day": hm(reg["G"]),
        "closing_auction_uncross_standard_day": hm(close_call["D"]),
        "closing_auction_uncross_early_close_day": hm(close_call["G"]),
    }


def fetch():
    page = get(PAGE)
    gov = get(GOVUK)
    params = get(PARAMS)
    events = parse_page(page_text(page))
    g = json.loads(gov)["england-and-wales"]["events"]
    fx = {
        "retrieved": dt.date.today().isoformat(),
        "lse_page": {"url": PAGE, "sha256": hashlib.sha256(page).hexdigest(), "events": events},
        "govuk": {"url": GOVUK, "sha256": hashlib.sha256(gov).hexdigest(),
                  "england_and_wales": [{"date": e["date"], "title": e["title"]} for e in g]},
        "business_parameters": {"url": PARAMS, "sha256": hashlib.sha256(params).hexdigest(), **parse_params(params)},
    }
    FIXTURE.write_text(json.dumps(fx, indent=1, sort_keys=True) + "\n")
    print("wrote", FIXTURE.relative_to(ROOT), f"lse page entries: {len(events)}, gov.uk E&W events: {len(g)}")


# ---- compare ----

def run_engine(queries):
    p = subprocess.run([str(ENGINE)], input="\n".join(json.dumps(q) for q in queries) + "\n",
                       capture_output=True, text=True, check=True)
    return [json.loads(l) for l in p.stdout.splitlines()]


def weekdays(a, b):
    d = a
    while d <= b:
        if d.weekday() < 5:
            yield d
        d += dt.timedelta(days=1)


def run_compare():
    if not ENGINE.exists():
        sys.exit("build the engine first: cargo build --release -p trm-core --bin engine_eval")
    fx = json.loads(FIXTURE.read_text())
    gov = {e["date"]: e["title"] for e in fx["govuk"]["england_and_wales"]}
    gfirst, glast = min(gov), max(gov)
    gfirst = dt.date.fromisoformat("2019-01-01")
    glast = dt.date.fromisoformat("2028-12-31")
    page = {e["date"]: e for e in fx["lse_page"]["events"]}
    p_first = min(page)
    p_last = dt.date.fromisoformat(max(page))
    diffs = []

    # 1. GB bank-holiday calendar vs gov.uk, every weekday 2019-2028.
    days = list(weekdays(gfirst, glast))
    res = run_engine([{"op": "is_business_day", "date": d.isoformat(), "cal": "GB"} for d in days])
    for d, r in zip(days, res):
        want_closed = d.isoformat() in gov
        if (not r["is_business_day"]) != want_closed:
            diffs.append(("GB", d.isoformat(), f"gov.uk: {'bank holiday ' + gov[d.isoformat()] if want_closed else 'working day'}",
                          f"engine: {r['reason']}{' ' + r['holiday_name'] if r.get('holiday_name') else ''}"))
    print(f"GB vs gov.uk England and Wales: {len(days)} weekdays {gfirst} to {glast}, differences {sum(1 for d in diffs if d[0]=='GB')}")

    # 2. XLON closures vs the exchange's stated rule (England and Wales bank holidays), 2019-2028.
    ts = lambda d: int(dt.datetime(d.year, d.month, d.day, 11, 0, tzinfo=dt.timezone.utc).timestamp())
    res = run_engine([{"op": "market_status", "ex": "XLON", "ts": ts(d)} for d in days])
    engine_half = {}
    for d, r in zip(days, res):
        iso = d.isoformat()
        want_closed = iso in gov or (iso in page and page[iso]["kind"] == "closed")
        is_closed = r["reason"] == "holiday"
        if is_closed != want_closed:
            diffs.append(("XLON", iso, f"official: {'closed' if want_closed else 'open'}", f"engine: {r['reason']}"))
        elif not is_closed and r["session"]["early_close"]:
            engine_half[iso] = r["session"]["closes_at_local"][11:16]
    print(f"XLON closures vs gov.uk England and Wales list: {len(days)} weekdays, "
          f"differences {sum(1 for d in diffs if d[0]=='XLON')}")

    # 3. XLON against the LSE's own page, from its first date to the end of 2028: every listed
    #    date, and every unlisted weekday must be a normal full day.
    lo, hi = dt.date.fromisoformat(p_first), dt.date(2028, 12, 31)
    checked_page = 0
    for d in weekdays(lo, hi):
        iso = d.isoformat()
        r = res[days.index(d)]
        ev = page.get(iso)
        want = ev["kind"] if ev else "full"
        got = "closed" if r["reason"] == "holiday" else ("half" if r["session"]["early_close"] else "full")
        checked_page += 1
        if got != want:
            diffs.append(("XLON", iso, f"LSE page: {want}", f"engine: {got}"))
        elif want == "half" and r["session"]["closes_at_local"][11:16] != "12:30":
            diffs.append(("XLON", iso, "LSE page: closing process from 12:30", f"engine close {r['session']['closes_at_local'][11:16]}"))
    print(f"XLON vs LSE business-days page: {checked_page} weekdays {lo} to {hi}, {len(page)} listed entries "
          f"({sum(1 for e in page.values() if e['kind']=='closed')} closed, {sum(1 for e in page.values() if e['kind']=='half')} half days)")

    # 4. Regular hours against the Business Parameters workbook.
    bp = fx["business_parameters"]
    std = run_engine([{"op": "market_status", "ex": "XLON", "ts": int(dt.datetime(2026, 3, 3, 12, 0, tzinfo=dt.timezone.utc).timestamp())},
                      {"op": "market_status", "ex": "XLON", "ts": int(dt.datetime(2026, 7, 7, 12, 0, tzinfo=dt.timezone.utc).timestamp())}])
    for r in std:
        o, c = r["session"]["opens_at_local"][11:16], r["session"]["closes_at_local"][11:16]
        if (o, c) != (bp["regular_trading_start"], bp["regular_trading_end_standard_day"]):
            diffs.append(("XLON", r["session"]["date"], f"workbook hours {bp['regular_trading_start']}-{bp['regular_trading_end_standard_day']}", f"engine {o}-{c}"))
    if bp["regular_trading_end_early_close_day"] != "12:30":
        diffs.append(("XLON", "-", f"workbook early close {bp['regular_trading_end_early_close_day']}", "engine 12:30"))
    print(f"XLON hours vs workbook ({bp['segment']}): regular trading {bp['regular_trading_start']}-{bp['regular_trading_end_standard_day']} "
          f"standard, ends {bp['regular_trading_end_early_close_day']} on early-close days; closing auction uncrosses "
          f"{bp['closing_auction_uncross_standard_day']} / {bp['closing_auction_uncross_early_close_day']} (not modeled)")

    # Unverified: half days before the LSE page's first date.
    unver = {k: v for k, v in engine_half.items() if k < p_first}
    print(f"unverified against an official source: {len(unver)} engine half days from 2019-01-01 to {p_first} "
          f"(the LSE page lists only upcoming dates); and all years before 2019")

    known_file = ROOT / "tests" / "official" / "lse_known_differences.json"
    known = set()
    if known_file.exists():
        known = {(k["calendar"], k["date"]) for k in json.loads(known_file.read_text())["differences"]}
    unexplained = [d for d in diffs if (d[0], d[1]) not in known]
    for d in diffs:
        print("   ", *d, "[explained]" if (d[0], d[1]) in known else "")
    print(f"differences: {len(diffs)}, unexplained: {len(unexplained)}")
    sys.exit(1 if unexplained else 0)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    a = ap.parse_args()
    fetch() if a.fetch else run_compare()
