#!/usr/bin/env python3
"""Verify the engine's Xetra (XETR) calendar against Deutsche Börse's own published
trading calendars, and list every difference and everything unverified.

Sources (all from Deutsche Börse / Eurex Group sites):
  * Yearly "Trading calendar" PDFs, 2014-2026 (applies to Xetra and Börse Frankfurt).
    Each states: trading Monday to Friday except the listed days.
  * The Trading Calendar page: non-trading days for 2026-2032 and the regular hours
    ("Trading on Xetra takes place from Mondays to Fridays from 9 until 17:30 CET").
  * Bekanntmachung zur Jahresschlussbörse 2020: Xetra year-end hours on 30 December 2020.

    python3 tests/oracle/official_xetra.py --fetch   # re-download and re-parse (needs pdftotext)
    python3 tests/oracle/official_xetra.py           # compare the engine with the saved fixture

Fetching writes tests/official/xetra.json.
"""
import argparse
import datetime as dt
import hashlib
import html
import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
FIXTURE = ROOT / "tests" / "official" / "xetra.json"
ENGINE = ROOT / "target" / "release" / "engine_eval"
PAGE = "https://cashmarket.deutsche-boerse.com/cash-en/trading/trading-calendar-and-trading-hours"
PDFS = {
    2014: "https://www.eurexchange.com/resource/blob/281576/967747fbc75fa120c2142e05d2e40711/data/trading-calendar-2014.pdf",
    2015: "https://www.eurexchange.com/resource/blob/252786/26a3eefdbb8b939be91ec1d3d1986347/data/trading-calendar-2015.pdf",
    2016: "https://www.eurexchange.com/resource/blob/259998/85c710e77ed5d595695f5b1d6418eac7/data/trading-calendar-2016.pdf",
    2017: "https://www.eurexchange.com/resource/blob/336572/247517da046f56e5b4dae39723f29b00/data/trading-calendar-2017.pdf",
    2018: "https://www.eurexchange.com/resource/blob/154430/366c1c9be4ce7cdb923bbf246db1d1bf/data/trading-calendar-2018.pdf",
    2019: "https://www.cashmarket.deutsche-boerse.com/resource/blob/1406548/6de0eba301a5433abb110fa3c96a5778/data/xetra-trading-calendar-2019.pdf",
    2020: "https://www.cashmarket.deutsche-boerse.com/resource/blob/1665534/112856375187d3e93671aa3d731d09d3/data/xetra-trading-calendar-2020.pdf",
    2021: "https://www.cashmarket.deutsche-boerse.com/resource/blob/2344982/ddbcd31a616628a7ffa09dc709467ec4/data/xetra-trading-calendar-2021.pdf",
    2022: "https://www.eurexchange.com/resource/blob/2833162/2f53999770c09ce9c0bee8194c1fe60d/data/xetra-trading-calendar-2022.pdf",
    2023: "https://www.eurexchange.com/resource/blob/3317408/4c8fbfbfeea62fd44600f6fe3f14f84e/data/xetra-trading-calendar-2023.pdf",
    2024: "https://www.cashmarket.deutsche-boerse.com/resource/blob/3559262/98ebe1fde231df56c9f116bc766533b2/data/xetra-trading-calendar-2024.pdf",
    2025: "https://cashmarket.deutsche-boerse.com/resource/blob/4302124/bc43304f7bdce4d4fe4f38eb2bd79d00/data/xetra-trading-calendar-2025.pdf",
    2026: "https://www.cashmarket.deutsche-boerse.com/resource/blob/4481276/1b643791fcb4d60bdd7f25efad3f4626/data/deutsche-boerse-trading-calendar-2026.pdf",
}
YEAR_END_2020 = "https://eurexchange.com/resource/blob/2344902/c4b2893e5f343601983c8d84e988d1cf/data/Bekanntmachung%20FWB%20zur%20Jahresschlussb%C3%B6rse%202020.pdf"
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
MO = "|".join(MONTHS)


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read()


def pdf_text(data: bytes) -> str:
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "x.pdf"
        p.write_bytes(data)
        return subprocess.run(["pdftotext", "-layout", str(p), "-"], capture_output=True, text=True, check=True).stdout


def parse_exceptions(text: str, year: int):
    flat = " ".join(text.split())
    m = re.search(rf"trading Mondays to Fridays in {year}, with the exception of (.*?)\.(?: |$)", flat)
    if not m:
        sys.exit(f"{year}: exception sentence not found")
    # "1 January, 24, 25, 26 and 31 December": a bare day takes the month that follows it.
    tokens = re.findall(rf"(\d{{1,2}})(?: ({MO}))?", m.group(1))
    dates, month = [], None
    for d, mo in reversed(tokens):
        month = mo or month
        if month is None:
            sys.exit(f"{year}: day {d} without a month")
        dates.append(dt.date(year, MONTHS.index(month) + 1, int(d)).isoformat())
    dates.reverse()
    return dates


def page_text(raw: bytes) -> str:
    t = raw.decode("utf8", "replace")
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", t, flags=re.S)
    t = re.sub(r"</(tr|p|li|h\d|div)>", "\n", t)
    t = re.sub(r"</t[dh]>", " | ", t)
    t = html.unescape(re.sub(r"<[^>]+>", "", t))
    t = re.sub(r"[ \t\xa0\u202f]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t)


def parse_page(text: str):
    """The multi-year table of non-trading days: {year: [dates]} (weekend dates included)."""
    start = text.index("Non-trading days at")
    end = text.index("The overview is for information purposes only")
    out = {}
    abbr = {m[:3]: i + 1 for i, m in enumerate(MONTHS)}
    for m in re.finditer(r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\s*(" + "|".join(abbr) + r") (\d{1,2}), (\d{4})", text[start:end]):
        mon, d, y = m.groups()
        out.setdefault(int(y), []).append(dt.date(int(y), abbr[mon], int(d)).isoformat())
    return {y: sorted(set(v)) for y, v in out.items()}


def fetch():
    fx = {"retrieved": dt.date.today().isoformat(), "calendars": {}, "page": {}, "year_end": {}}
    for y, url in PDFS.items():
        raw = get(url)
        fx["calendars"][str(y)] = {"url": url, "sha256": hashlib.sha256(raw).hexdigest(), "closed": parse_exceptions(pdf_text(raw), y)}
    raw = get(PAGE)
    t = page_text(raw)
    hours = re.search(r"Trading on Xetra takes place from Mondays to Fridays from (\d+) until ([\d:]+) CET", t)
    fx["page"] = {"url": PAGE, "sha256": hashlib.sha256(raw).hexdigest(), "closed_by_year": {str(k): v for k, v in parse_page(t).items()},
                  "regular_hours": {"open": f"{int(hours.group(1)):02d}:00", "close": hours.group(2)} if hours else None,
                  "regular_trading_on_holidays_2026": re.findall(r"(Ascension Day|Whit Monday|Corpus Christi) \((\d+ \w+ 2026)\)", t)}
    raw = get(YEAR_END_2020)
    t = pdf_text(raw)
    xetra = t[t.index("Markt Xetra"):]
    m = re.search(r"ab (\d\d)\.(\d\d) Uhr\s+Aufruf zur Schlussauktion", xetra)
    fx["year_end"]["2020-12-30"] = {"url": YEAR_END_2020, "sha256": hashlib.sha256(raw).hexdigest(),
                                      "closing_auction_call_starts": f"{m.group(1)}:{m.group(2)}"}
    FIXTURE.write_text(json.dumps(fx, indent=1, sort_keys=True) + "\n")
    print("wrote", FIXTURE.relative_to(ROOT), {y: len(v["closed"]) for y, v in fx["calendars"].items()})
    print("page years:", {y: len(v) for y, v in fx["page"]["closed_by_year"].items()}, fx["page"]["regular_hours"])


def run_engine(queries):
    p = subprocess.run([str(ENGINE)], input="\n".join(json.dumps(q) for q in queries) + "\n", capture_output=True, text=True, check=True)
    return [json.loads(l) for l in p.stdout.splitlines()]


def run_compare():
    if not ENGINE.exists():
        sys.exit("build the engine first: cargo build --release -p trm-core --bin engine_eval")
    fx = json.loads(FIXTURE.read_text())
    official = {int(y): set(v["closed"]) for y, v in fx["calendars"].items()}
    source = {y: "yearly PDF" for y in official}
    for y, v in fx["page"]["closed_by_year"].items():
        y = int(y)
        if y not in official:
            official[y] = set(v)
            source[y] = "page table (future years)"
    diffs, checked = [], 0
    for y in sorted(official):
        days, d = [], dt.date(y, 1, 1)
        while d.year == y:
            if d.weekday() < 5:
                days.append(d)
            d += dt.timedelta(days=1)
        ts = lambda d: int(dt.datetime(d.year, d.month, d.day, 11, 0, tzinfo=dt.timezone.utc).timestamp())
        res = run_engine([{"op": "market_status", "ex": "XETR", "ts": ts(d)} for d in days])
        for d, r in zip(days, res):
            checked += 1
            want_closed = d.isoformat() in official[y]
            is_closed = r["reason"] == "holiday"
            if want_closed != is_closed:
                diffs.append((d.isoformat(), source[y], f"official: {'closed' if want_closed else 'open'}",
                              f"engine: {r['closure_name'] if is_closed else r['reason']}"))
    print(f"Xetra official calendars (retrieved {fx['retrieved']}): yearly PDFs {min(map(int, fx['calendars']))}-{max(map(int, fx['calendars']))}, "
          f"page table up to {max(map(int, fx['page']['closed_by_year']))}")
    print(f"  weekdays compared: {checked}")
    # Regular hours
    h = fx["page"]["regular_hours"]
    r = run_engine([{"op": "market_status", "ex": "XETR", "ts": int(dt.datetime(2026, 3, 3, 12, 0, tzinfo=dt.timezone.utc).timestamp())}])[0]["session"]
    eng = (r["opens_at_local"][11:16], r["closes_at_local"][11:16])
    print(f"  regular hours: page says {h['open']}-{h['close']} CET, engine {eng[0]}-{eng[1]}")
    if eng != (h["open"], h["close"]):
        diffs.append(("-", "page", f"hours {h['open']}-{h['close']}", f"engine {eng}"))
    # Year-end: 30 December 2020
    ye = fx["year_end"]["2020-12-30"]
    r = run_engine([{"op": "market_status", "ex": "XETR", "ts": int(dt.datetime(2020, 12, 30, 11, 0, tzinfo=dt.timezone.utc).timestamp())}])[0]["session"]
    got = r["closes_at_local"][11:16]
    print(f"  2020-12-30: circular says closing auction call from {ye['closing_auction_call_starts']}, engine session ends {got} (early_close={r['early_close']})")
    if got != ye["closing_auction_call_starts"]:
        diffs.append(("2020-12-30", "year-end circular", ye["closing_auction_call_starts"], got))
    known_file = ROOT / "tests" / "official" / "xetra_known_differences.json"
    known = set()
    if known_file.exists():
        known = {k["date"] for k in json.loads(known_file.read_text())["differences"]}
    for d in diffs:
        print("   ", *d, "[explained]" if d[0] in known else "")
    unexplained = [d for d in diffs if d[0] not in known]
    print(f"  differences: {len(diffs)}, unexplained: {len(unexplained)}")
    sys.exit(1 if unexplained else 0)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    a = ap.parse_args()
    fetch() if a.fetch else run_compare()
