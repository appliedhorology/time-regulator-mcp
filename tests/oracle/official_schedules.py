#!/usr/bin/env python3
"""Verify the engine's NYSE and Nasdaq holidays and early closes against the
exchanges' own published schedules, and list every difference.

Sources (all fetched from the exchanges or their parent company):
  * NYSE Group press releases announcing three-year holiday and early closing
    calendars (ICE investor site), releases from 2020 to 2025: years 2021-2028;
  * https://www.nyse.com/markets/hours-calendars (2025-2027);
  * Nasdaq's 2026 holiday schedule (nasdaq.com and nasdaqtrader.com);
  * Nasdaq's yearly trading calendar PDFs for 2021-2025. These are pictures with
    colour-coded days and have no text layer, so they were read by eye and are
    recorded in tests/official/nasdaq_pdf_calendars.json (flagged as manual).

    python3 tests/oracle/official_schedules.py --fetch   # re-download and re-parse (needs pdftotext)
    python3 tests/oracle/official_schedules.py           # compare the engine with the saved fixtures

The press releases and pages are the only ground truth used. Fetching writes
tests/official/schedules.json (parsed dates, source URLs, hashes, retrieval date).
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
FIXTURE = ROOT / "tests" / "official" / "schedules.json"
NASDAQ_PDF_FIXTURE = ROOT / "tests" / "official" / "nasdaq_pdf_calendars.json"
ENGINE = ROOT / "target" / "release" / "engine_eval"

Q4 = "https://s2.q4cdn.com/154085107/files/doc_news"
NYSE_RELEASES = [
    ("2020-11", "NYSE-Group-Announces-2021-2022-and-2023-Holiday-and-Early-Closings-Calendar-2020"),
    ("2021-12", "NYSE-Group-Announces-2022-2023-and-2024-Holiday-and-Early-Closings-Calendar-2021"),
    ("2022-12", "NYSE-Group-Announces-2023-2024-and-2025-Holiday-and-Early-Closings-Calendar-2022"),
    ("2023-11", "NYSE-Group-Announces-2024-2025-and-2026-Holiday-and-Early-Closings-Calendar-2023"),
    ("2024-11", "NYSE-Group-Announces-2025-2026-and-2027-Holiday-and-Early-Closings-Calendar-2024"),
    ("2025-12", "NYSE-Group-Announces-2026-2027-and-2028-Holiday-and-Early-Closings-Calendar-2025"),
]
NYSE_PAGE = "https://www.nyse.com/markets/hours-calendars"
NASDAQ_PAGES = [
    "https://www.nasdaq.com/market-activity/stock-market-holiday-schedule",
    "https://www.nasdaqtrader.com/Trader.aspx?id=Calendar",
]

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
WD = "|".join(WEEKDAYS)
MO = "|".join(MONTHS)


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read()


def pdf_text(data: bytes) -> str:
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "x.pdf"
        p.write_bytes(data)
        text = subprocess.run(["pdftotext", "-raw", str(p), "-"], capture_output=True, text=True, check=True).stdout
    # Drop bare page-number lines: they can split a sentence mid-date.
    return "\n".join(l for l in text.splitlines() if not re.fullmatch(r"\s*\d{1,2}\s*", l))


def html_text(data: bytes) -> str:
    t = data.decode("utf8", "replace")
    t = re.sub(r"<script.*?</script>|<style.*?</style>", "", t, flags=re.S)
    return html.unescape(re.sub(r"<[^>]+>", "\n", t))


# ---- NYSE text parsing ----

def parse_nyse_text(text: str):
    """Returns (years, holidays{year: [iso]}, early{year: [iso]}) from a NYSE release or page."""
    flat = re.sub(r"[ \t]+", " ", text)
    # The table header lists three years: "HOLIDAY 2024 2025 2026" or one per line on the web page.
    m = re.search(r"(?:HOLIDAY|Holiday)\s*((?:20\d\d\s*){2,4})", flat)
    if not m:
        sys.exit("no year header found")
    years = [int(y) for y in re.findall(r"20\d\d", m.group(1))]
    start = m.end()
    # Footnotes begin at the first line that starts with an asterisk.
    foot = re.search(r"\n\s*\*", flat[start:])
    if not foot:
        sys.exit("no footnotes found")
    table = flat[start:start + foot.start()]
    notes = flat[start + foot.start():]
    # Footnotes end where the boilerplate starts.
    end = re.search(r"NYSE Group Markets holidays|About Intercontinental|Trading Hours", notes)
    if end:
        notes = notes[:end.start()]

    holidays = {y: set() for y in years}
    # Wrapped cells ("Wednesday, December\n25***") are re-joined by allowing whitespace between month and day.
    for wd, mo, day in re.findall(rf"({WD}),?\s+({MO})\s+(\d{{1,2}})", table):
        mon = MONTHS.index(mo) + 1
        d = int(day)
        cands = [y for y in years if safe_date(y, mon, d) and safe_date(y, mon, d).strftime("%A") == wd]
        if len(cands) != 1:
            sys.exit(f"cannot place '{wd}, {mo} {day}' in years {years}: {cands}")
        holidays[cands[0]].add(safe_date(cands[0], mon, d).isoformat())
    early = {}
    for sent in re.split(r"\n\s*(?=\*)", notes):
        if "close early" not in sent and "closes early" not in sent:
            continue
        for wd, mo, day, yr in re.findall(rf"({WD}),\s+({MO})\s+(\d{{1,2}}),\s+(20\d\d)", sent):
            d = safe_date(int(yr), MONTHS.index(mo) + 1, int(day))
            if d is None or d.strftime("%A") != wd:
                sys.exit(f"early close date inconsistent: {wd}, {mo} {day}, {yr}")
            early.setdefault(int(yr), set()).add(d.isoformat())
    return years, holidays, early


def safe_date(y, m, d):
    try:
        return dt.date(y, m, d)
    except ValueError:
        return None


def parse_nyse_page(text: str):
    """The web page lists one holiday per row with three year columns, one per line."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    # Re-assemble: the three header years follow the word 'Holiday'.
    i = lines.index("Holiday")
    years = [int(x) for x in lines[i + 1:i + 4]]
    body = "\n".join(lines[i + 4:])
    foot = re.search(r"\n\*", body)
    table, notes = body[:foot.start()], body[foot.start():]
    end = re.search(r"Trading Hours", notes)
    if end:
        notes = notes[:end.start()]
    # Reuse the release parser on a synthetic header.
    synthetic = "HOLIDAY " + " ".join(map(str, years)) + "\n" + table + "\n" + notes
    return parse_nyse_text(synthetic)


# ---- Nasdaq text parsing ----

def parse_nasdaq_text(text: str):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    hol, early = {}, {}
    for i, l in enumerate(lines):
        m = re.fullmatch(rf"({MO}) (\d{{1,2}}), (20\d\d)", l)
        if not m:
            continue
        d = safe_date(int(m.group(3)), MONTHS.index(m.group(1)) + 1, int(m.group(2)))
        window = lines[max(0, i - 2):i + 3]
        # Status sits next to the date: 'Closed' or a time like '1:00 p.m.'.
        status = next((w for w in lines[i + 1:i + 4] if w == "Closed" or "p.m." in w), None)
        if status == "Closed":
            hol.setdefault(d.year, set()).add(d.isoformat())
        elif status and "1:00" in status:
            early.setdefault(d.year, set()).add(d.isoformat())
        elif status:
            sys.exit(f"unexpected Nasdaq status {status!r} near {l}")
    return hol, early


# ---- fetch ----

def fetch():
    out = {"retrieved": dt.date.today().isoformat(), "nyse": [], "nasdaq": []}
    for tag, name in NYSE_RELEASES:
        url = f"{Q4}/{name}.pdf"
        data = get(url)
        years, hol, early = parse_nyse_text(pdf_text(data))
        out["nyse"].append({"source": f"NYSE Group press release {tag}", "url": url, "sha256": hashlib.sha256(data).hexdigest(),
                            "years": years, "holidays": {str(y): sorted(v) for y, v in hol.items()},
                            "early_closes": {str(y): sorted(v) for y, v in early.items()}})
    data = get(NYSE_PAGE)
    years, hol, early = parse_nyse_page(html_text(data))
    out["nyse"].append({"source": "nyse.com hours-calendars page", "url": NYSE_PAGE, "sha256": hashlib.sha256(data).hexdigest(),
                        "years": years, "holidays": {str(y): sorted(v) for y, v in hol.items()},
                        "early_closes": {str(y): sorted(v) for y, v in early.items()}})
    for url in NASDAQ_PAGES:
        data = get(url)
        hol, early = parse_nasdaq_text(html_text(data))
        out["nasdaq"].append({"source": "Nasdaq page", "url": url, "sha256": hashlib.sha256(data).hexdigest(),
                              "years": sorted(hol), "holidays": {str(y): sorted(v) for y, v in hol.items()},
                              "early_closes": {str(y): sorted(v) for y, v in early.items()}})
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    print(f"wrote {FIXTURE.relative_to(ROOT)}")


# ---- compare ----

def engine_year(exchange: str, year: int):
    """Engine view of one year: closed weekdays and early-close sessions."""
    qs = []
    d = dt.date(year, 1, 1)
    days = []
    while d.year == year:
        if d.weekday() < 5:
            noon = dt.datetime(d.year, d.month, d.day, 17, 0, tzinfo=dt.timezone.utc)  # noon EST / 1pm EDT, same local date
            qs.append(json.dumps({"op": "market_status", "ex": exchange, "ts": int(noon.timestamp())}))
            days.append(d)
        d += dt.timedelta(days=1)
    p = subprocess.run([str(ENGINE)], input="\n".join(qs) + "\n", capture_output=True, text=True, check=True)
    closed, early, hours = set(), {}, {}
    for day, line in zip(days, p.stdout.splitlines()):
        r = json.loads(line)
        if r["reason"] == "holiday":
            closed.add(day.isoformat())
        elif "session" in r:
            s = r["session"]
            hours[day.isoformat()] = (s["opens_at_local"][11:16], s["closes_at_local"][11:16])
            if s["early_close"]:
                early[day.isoformat()] = s["closes_at_local"][11:16]
    return closed, early, hours


def compare(exchange: str, label: str, years, official_hol, official_early, report, early_time="13:00"):
    for y in sorted(years):
        closed, early, hours = engine_year(exchange, y)
        oh = set(official_hol.get(str(y), []))
        oe = set(official_early.get(str(y), []))
        report["checked"] += len(oh) + len(oe)
        for d in sorted(oh - closed):
            report["diffs"].append((exchange, label, y, d, "official holiday, engine has a session"))
        for d in sorted(closed - oh):
            report["diffs"].append((exchange, label, y, d, "engine holiday, not an official holiday"))
        for d in sorted(oe - set(early)):
            report["diffs"].append((exchange, label, y, d, "official early close, engine has a normal close"))
        for d in sorted(set(early) - oe):
            report["diffs"].append((exchange, label, y, d, f"engine early close ({early[d]}), not an official early close"))
        for d in sorted(oe & set(early)):
            if early[d] != early_time:
                report["diffs"].append((exchange, label, y, d, f"early close time {early[d]}, official {early_time}"))
        bad_hours = [d for d, h in hours.items() if d not in early and h != ("09:30", "16:00")]
        if bad_hours:
            report["diffs"].append((exchange, label, y, bad_hours[0], "regular hours differ from 09:30-16:00"))
        report["years"].setdefault((exchange, label), set()).add(y)


def run_compare():
    if not ENGINE.exists():
        sys.exit("build the engine first: cargo build --release -p trm-core --bin engine_eval")
    fx = json.loads(FIXTURE.read_text())
    pdfs = json.loads(NASDAQ_PDF_FIXTURE.read_text())

    # Per exchange and year, the latest announcement is authoritative: an exchange can change
    # its plan (NYSE added Juneteenth after its 2020 release). Earlier announcements are
    # compared too but reported separately as superseded.
    sources = {"NYSE": [], "NASDAQ": []}
    for src in fx["nyse"]:
        sources["NYSE"].append((src["source"], src["years"], src["holidays"], src["early_closes"]))
    for src in fx["nasdaq"]:
        sources["NASDAQ"].append((f"{src['source']} ({src['url'].split('/')[2]})", src["years"], src["holidays"], src["early_closes"]))
    sources["NASDAQ"].insert(0, ("Nasdaq trading calendar PDFs (read by eye)", [int(y) for y in pdfs["holidays"]],
                                 pdfs["holidays"], pdfs["early_closes"]))
    known = json.loads((ROOT / "tests" / "official" / "known_differences.json").read_text())["differences"]
    known_keys = {(k["exchange"], k["date"], k["kind"]) for k in known}

    report = {"checked": 0, "diffs": [], "years": {}}
    superseded = []
    unexplained, explained = [], []
    for ex, srcs in sources.items():
        latest = {}
        for order, (label, years, hol, early) in enumerate(srcs):
            for y in years:
                latest[y] = order
        for order, (label, years, hol, early) in enumerate(srcs):
            auth = [y for y in years if latest[y] == order]
            old = [y for y in years if latest[y] != order]
            if auth:
                compare(ex, label, auth, hol, early, report)
            if old:
                tmp = {"checked": 0, "diffs": [], "years": {}}
                compare(ex, label, old, hol, early, tmp)
                superseded += tmp["diffs"]
    for d in report["diffs"]:
        ex, label, y, date, what = d
        kind = "holiday" if "holiday" in what else "early_close"
        (explained if (ex, date, kind) in known_keys else unexplained).append(d)

    print(f"fixtures retrieved {fx['retrieved']}; engine calendar data checked against official schedules")
    for (ex, label), ys in sorted(report["years"].items()):
        print(f"  {ex:<6} {label}: years {min(ys)}-{max(ys)} ({len(ys)})")
    print(f"  official holiday and early-close dates checked: {report['checked']}")
    print(f"  differences (unexplained): {len(unexplained)}")
    for d in unexplained:
        print("   ", *d)
    print(f"  differences (explained in tests/official/known_differences.json): {len(explained)}")
    for d in explained:
        print("   ", *d)
    print(f"  superseded announcements that differ from the final plan (information only): {len(superseded)}")
    for d in superseded:
        print("   ", *d)
    sys.exit(1 if unexplained else 0)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    a = ap.parse_args()
    fetch() if a.fetch else run_compare()
