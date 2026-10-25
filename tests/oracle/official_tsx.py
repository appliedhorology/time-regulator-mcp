#!/usr/bin/env python3
"""Verify the engine's Toronto Stock Exchange (XTSE) and Canada (Ontario) calendars against
the exchange operator's own announcements, and list every difference and everything unverified.

Sources:
  * TMX Group news releases, one per closure: "Toronto Stock Exchange, TSX Venture Exchange,
    TSX Alpha Exchange and Montreal Exchange Closed for <holiday>" (Family Day, Good Friday,
    Victoria Day, Canada Day, Civic Holiday, Labour Day) and "TMX Group Thanksgiving Holiday
    Market Closures", 2016-2026, and "TMX Group Holiday Operating Schedule" (Christmas Eve
    early close, Christmas, Boxing Day, New Year's Day), 2015-2025. PDFs on s21.q4cdn.com.
  * Ontario Ministry of Labour, Your guide to the Employment Standards Act, "Public holidays":
    the nine statutory holidays (the Civic Holiday, Easter Monday and Remembrance Day are not).

TMX's own calendar pages (tsx.com, m-x.ca) were unavailable when this was written, so the
announcements are the primary source. An unannounced weekday is treated as open only for years
where every expected announcement was found.

    python3 tests/oracle/official_tsx.py --fetch   # re-download and re-parse (needs pdftotext)
    python3 tests/oracle/official_tsx.py           # compare the engine with the saved fixture

Fetching writes tests/official/tsx.json.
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
sys.path.insert(0, str(Path(__file__).resolve().parent))
FIXTURE = ROOT / "tests" / "official" / "tsx.json"
from engine_bin import ENGINE, ensure_engine  # noqa: E402

BASE = "https://s21.q4cdn.com/671813756/files/doc_news/"
FILES = [
    "2015/09/1/TMX-Group-Thanksgiving-Holiday-Market-Closures-2015-9-29-2015.pdf",
    "2015/12/1/TMX-Group-Holiday-Operating-Schedule-2015-12-1-2015.pdf",
    "2016/02/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Family-Day-2016-2-2-2016.pdf",
    "2016/10/1/TMX-Group-Thanksgiving-Holiday-Market-Closures-2016-10-3-2016.pdf",
    "2016/11/1/TMX-Group-Holiday-Operating-Schedule-2016-11-30-2016.pdf",
    "2017/02/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Family-Day-2017-2-7-2017.pdf",
    "2017/05/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Victoria-Day-2017-5-16-2017.pdf",
    "2017/06/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Canada-Day-2017-6-21-2017.pdf",
    "2017/07/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Civic-Holiday-2017-7-25-2017.pdf",
    "2017/08/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Labour-Day-2017-8-29-2017.pdf",
    "2017/10/1/TMX-Group-Thanksgiving-Holiday-Market-Closures-2017-10-5-2017.pdf",
    "2017/12/1/TMX-Group-Holiday-Operating-Schedule-2017-12-6-2017.pdf",
    "2018/02/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Family-Day-2018-2-9-2018.pdf",
    "2018/03/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Good-Friday-2018-3-13-2018.pdf",
    "2018/05/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Victoria-Day-2018-5-3-2018.pdf",
    "2018/06/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Canada-Day-2018-6-22-2018.pdf",
    "2018/07/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Civic-Holiday-2018-7-24-2018.pdf",
    "2018/08/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Labour-Day-2018-8-27-2018.pdf",
    "2018/10/1/TMX-Group-Thanksgiving-Holiday-Market-Closures-2018-10-1-2018.pdf",
    "2018/11/1/TMX-Group-Holiday-Operating-Schedule-2018-11-26-2018.pdf",
    "2019/02/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Family-Day-2019-2-11-2019.pdf",
    "2019/04/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Good-Friday-2019-4-2-2019.pdf",
    "2019/05/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Victoria-Day-2019-5-7-2019.pdf",
    "2019/06/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Canada-Day-2019-6-19-2019.pdf",
    "2019/07/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Civic-Holiday-2019-7-18-2019.pdf",
    "2019/08/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Labour-Day-2019-8-27-2019.pdf",
    "2019/10/1/TMX-Group-Thanksgiving-Holiday-Market-Closures-2019-10-8-2019.pdf",
    "2019/12/1/TMX-Group-Holiday-Operating-Schedule-2019-12-12-2019.pdf",
    "2020/02/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Family-Day-2020-2-7-2020.pdf",
    "2020/04/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Good-Friday-2020-4-3-2020.pdf",
    "2020/05/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Victoria-Day-2020-5-13-2020.pdf",
    "2020/06/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Canada-Day-2020-6-25-2020.pdf",
    "2020/07/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Civic-Holiday-2020-7-22-2020.pdf",
    "2020/08/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Labour-Day-2020-8-28-2020.pdf",
    "2020/10/1/TMX-Group-Thanksgiving-Holiday-Market-Closures-2020-10-1-2020.pdf",
    "2020/11/1/TMX-Group-Holiday-Operating-Schedule-2020-11-24-2020.pdf",
    "2021/02/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Family-Day-2021-2-8-2021.pdf",
    "2021/03/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Good-Friday-2021-3-24-2021.pdf",
    "2021/05/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Victoria-Day-2021-5-18-2021.pdf",
    "2021/06/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Canada-Day-2021-6-25-2021.pdf",
    "2021/07/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Civic-Holiday-2021-7-26-2021.pdf",
    "2021/08/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Labour-Day-2021.pdf",
    "2021/10/1/TMX-Group-Thanksgiving-Holiday-Market-Closures-2021.pdf",
    "2021/11/1/TMX-Group-Holiday-Operating-Schedule-2021.pdf",
    "2022/02/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Family-Day-2022.pdf",
    "2022/03/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Good-Friday-2022.pdf",
    "2022/05/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Victoria-Day-2022.pdf",
    "2022/06/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Canada-Day-2022.pdf",
    "2022/07/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Civic-Holiday-2022.pdf",
    "2022/08/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Labour-Day-2022.pdf",
    "2022/10/1/TMX-Group-Thanksgiving-Holiday-Market-Closures-2022.pdf",
    "2022/12/1/TMX-Group-Holiday-Operating-Schedule-2022.pdf",
    "2023/02/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Family-Day-2023.pdf",
    "2023/03/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Good-Friday-2023.pdf",
    "2023/05/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Victoria-Day-2023.pdf",
    "2023/06/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Canada-Day-2023.pdf",
    "2023/08/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Civic-Holiday-2023.pdf",
    "2023/08/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Labour-Day-2023.pdf",
    "2023/10/1/TMX-Group-Thanksgiving-Holiday-Market-Closures-2023.pdf",
    "2023/12/1/TMX-Group-Holiday-Operating-Schedule-2023.pdf",
    "2024/02/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Family-Day-2024.pdf",
    "2024/03/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Good-Friday-2024.pdf",
    "2024/05/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Victoria-Day-2024.pdf",
    "2024/07/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Civic-Holiday-2024.pdf",
    "2024/08/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Labour-Day-2024.pdf",
    "2024/09/1/TMX-Group-Thanksgiving-Holiday-Market-Closures-2024.pdf",
    "2024/12/1/TMX-Group-Holiday-Operating-Schedule-2024.pdf",
    "2025/02/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Family-Day-2025.pdf",
    "2025/04/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montreal-Exchange-Closed-for-Good-Friday-2025.pdf",
    "2025/05/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montreal-Exchange-Closed-for-Victoria-Day-2025.pdf",
    "2025/06/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montreal-Exchange-Closed-for-Canada-Day-2025.pdf",
    "2025/07/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montreal-Exchange-Closed-for-Civic-Holiday-2025.pdf",
    "2025/08/1/Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montreal-Exchange-Closed-for-Labour-Day-2025.pdf",
    "TMX-Group-Holiday-Operating-Schedule-2025.pdf",
    "TMX-Group-Thanksgiving-Holiday-Market-Closures-2025.pdf",
    "TMX-Group-Thanksgiving-Holiday-Market-Closures-2026.pdf",
    "Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Canada-Day-2026.pdf",
    "Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Civic-Holiday-2026.pdf",
    "Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Good-Friday-2026.pdf",
    "Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Labour-Day-2026.pdf",
    "Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montral-Exchange-Closed-for-Victoria-Day-2026.pdf",
    "Toronto-Stock-Exchange-TSX-Venture-Exchange-TSX-Alpha-Exchange-and-Montreal-Exchange-Closed-for-Family-Day-2026.pdf",
]
ONTARIO = "https://www.ontario.ca/document/your-guide-employment-standards-act-0/public-holidays"
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
MO = "|".join(MONTHS)
HOLIDAYS = ["Family Day", "Good Friday", "Victoria Day", "Canada Day", "Civic Holiday", "Labour Day"]
DATE = re.compile(rf"(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day, ({MO}) (\d{{1,2}})(?:, (\d{{4}}))?")


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read()


def pdf_text(data: bytes) -> str:
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "x.pdf"
        p.write_bytes(data)
        return subprocess.run(["pdftotext", "-raw", str(p), "-"], capture_output=True, text=True, check=True).stdout


def kind_of(name: str):
    n = name.lower()
    if "holiday-operating-schedule" in n:
        return "year_end", None
    if "thanksgiving" in n:
        return "single", "Thanksgiving"
    for h in HOLIDAYS:
        if f"closed-for-{h.lower().replace(' ', '-')}" in n:
            return "single", h
    sys.exit(f"unknown release {name}")


def parse_single(flat: str):
    m = re.search(rf"will be closed on ((?:\w+day), ({MO}) (\d{{1,2}}), (\d{{4}}))", flat)
    if not m:
        sys.exit(f"closure date not found: {flat[:300]}")
    return dt.date(int(m.group(4)), MONTHS.index(m.group(2)) + 1, int(m.group(3))).isoformat()


def parse_year_end(flat: str):
    """TSX rows of the timetable: closed dates and early closes."""
    year = int(re.search(r"(?:December|November) \d{1,2}, (\d{4})|(\d{4})-1[12]-\d\d|(\d{1,2})/(\d{1,2})/(\d{4})", flat).group(0)[-4:]) if False else None
    start = flat.index("Market status:") + len("Market status:")
    end = flat.index("Montréal Exchange", start)
    seg = flat[start:end]
    # The release date year anchors dates whose year wraps onto the next line.
    ym = re.search(r"((?:%s) \d{1,2}, (\d{4}))" % MO, flat)
    base_year = int(ym.group(2))
    closed, early = [], []
    hits = list(DATE.finditer(seg))
    for i, m in enumerate(hits):
        status = seg[m.end(): hits[i + 1].start() if i + 1 < len(hits) else len(seg)]
        mon = MONTHS.index(m.group(1)) + 1
        y = int(m.group(3)) if m.group(3) else (base_year + 1 if mon == 1 else base_year)
        d = dt.date(y, mon, int(m.group(2))).isoformat()
        if re.search(r"\bClosed\b", status):
            closed.append(d)
        else:
            t = re.search(r"[Oo]pen until (\d{1,2}):(\d\d)", status)
            if not t:
                if re.match(r"\s*Open\b", status):
                    continue  # open at regular hours
                sys.exit(f"unclear TSX status for {d}: {status[:120]!r}")
            early.append([d, f"{int(t.group(1)) + 12:02d}:{t.group(2)}"])
    return closed, early


def fetch():
    fx = {"retrieved": dt.date.today().isoformat(), "releases": [], "ontario": {}}
    for rel in FILES:
        raw = get(BASE + rel)
        flat = " ".join(pdf_text(raw).split())
        kind, name = kind_of(rel)
        e = {"file": rel, "sha256": hashlib.sha256(raw).hexdigest(), "kind": kind}
        if kind == "single":
            e["holiday"] = name
            e["closed"] = [parse_single(flat)]
        else:
            e["closed"], e["early_close"] = parse_year_end(flat)
        fx["releases"].append(e)
    raw = get(ONTARIO)
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", raw.decode("utf8", "replace"), flags=re.S)
    t = html.unescape(re.sub(r"<[^>]+>", "\n", t))
    m = re.search(r"Ontario has (\w+) public holidays:\s*((?:[^\n]+\n\s*){9})", t)
    names = [re.sub(r"\s*\(.*\)", "", x).strip() for x in m.group(2).splitlines() if x.strip()]
    fx["ontario"] = {"url": ONTARIO, "sha256": hashlib.sha256(raw).hexdigest(), "count_text": m.group(1), "holidays": names,
                     "not_required": re.search(r"While some employers give[^\n]*", t).group(0)}
    FIXTURE.write_text(json.dumps(fx, indent=1, sort_keys=True) + "\n")
    print("wrote", FIXTURE.relative_to(ROOT), len(fx["releases"]), "releases;", fx["ontario"]["holidays"])


def run_engine(queries):
    p = subprocess.run([str(ENGINE)], input="\n".join(json.dumps(q) for q in queries) + "\n", capture_output=True, text=True, check=True)
    return [json.loads(l) for l in p.stdout.splitlines()]


def weekdays(a, b):
    d = a
    while d <= b:
        if d.weekday() < 5:
            yield d
        d += dt.timedelta(days=1)


def run_compare():
    ensure_engine()
    fx = json.loads(FIXTURE.read_text())
    closed, early, have = {}, {}, {}
    for r in fx["releases"]:
        for d in r["closed"]:
            closed[d] = r.get("holiday") or "year-end schedule"
        for d, t in r.get("early_close", []):
            early[d] = t
        y = int(r["closed"][0][:4]) if r["kind"] == "single" else int(r["file"].split("-")[-1].split(".")[0][-4:]) if False else None
        if r["kind"] == "single":
            have.setdefault(int(r["closed"][0][:4]), set()).add(r["holiday"])
    # year-end schedule for year Y is published in Nov/Dec of Y: key by the year of the first closed date
    for r in fx["releases"]:
        if r["kind"] == "year_end":
            have.setdefault(int(min(r["closed"])[:4]), set()).add("YearEnd")
    expected = set(HOLIDAYS) | {"Thanksgiving", "YearEnd"}
    complete = sorted(y for y in have if have[y] >= expected and (y - 1) in have and "YearEnd" in have[y - 1])
    diffs, checked = [], 0

    # 1. XTSE
    for y in range(2015, 2028):
        days = list(weekdays(dt.date(y, 1, 1), dt.date(y, 12, 31)))
        ts = lambda d: int(dt.datetime(d.year, d.month, d.day, 17, 0, tzinfo=dt.timezone.utc).timestamp())
        res = run_engine([{"op": "market_status", "ex": "XTSE", "ts": ts(d)} for d in days])
        for d, r in zip(days, res):
            iso = d.isoformat()
            if "session" not in r and r.get("error"):
                continue  # before the engine's 2001 start never happens here
            eng_closed = r["reason"] == "holiday"
            eng_early = (r["session"]["closes_at_local"][11:16] if not eng_closed and r["session"]["early_close"] else None)
            if iso in closed:
                checked += 1
                if not eng_closed:
                    diffs.append(("XTSE", iso, f"TMX: closed ({closed[iso]})", "engine: " + r["reason"]))
            elif y in complete:
                checked += 1
                if eng_closed:
                    diffs.append(("XTSE", iso, "TMX: no closure announced", f"engine: closed ({r['closure_name']})"))
            if iso in early:
                checked += 1
                if eng_early != early[iso]:
                    diffs.append(("XTSE", iso, f"TMX: open until {early[iso]}", f"engine close {eng_early or r['reason']}"))
            elif y in complete and eng_early:
                checked += 1
                diffs.append(("XTSE", iso, "TMX: no early close announced", f"engine early close {eng_early}"))
    print(f"TMX announcements: {len(fx['releases'])} releases, {len(closed)} closed dates, {len(early)} early closes; "
          f"years with every announcement: {complete[0]}-{complete[-1]} ({len(complete)} years)")
    print(f"XTSE market-days compared: {checked}")
    missing = {y: sorted(expected - have.get(y, set())) for y in range(2016, 2027) if expected - have.get(y, set())}
    print(f"  years with a missing announcement (unlisted weekdays not treated as open): {missing}")

    # 2. CA (Ontario) calendar against the same announcements, minus the Civic Holiday.
    civic = {d for d, h in closed.items() if h == "Civic Holiday"}
    lo, hi = dt.date(2016, 1, 1), dt.date(2026, 12, 31)
    days = list(weekdays(lo, hi))
    res = run_engine([{"op": "is_business_day", "date": d.isoformat(), "cal": "CA"} for d in days])
    eng_hol = {}
    for d, r in zip(days, res):
        iso = d.isoformat()
        is_hol = not r["is_business_day"]
        if is_hol:
            eng_hol[iso] = r["holiday_name"]
        if iso in closed and iso not in civic and not is_hol:
            diffs.append(("CA", iso, f"TMX closed ({closed[iso]})", "engine: business day"))
        if iso in civic and is_hol:
            diffs.append(("CA", iso, "Civic Holiday (not statutory in Ontario)", f"engine: holiday ({r['holiday_name']})"))
        if is_hol and iso not in closed and d.year in complete:
            diffs.append(("CA", iso, "TMX: open", f"engine: Ontario holiday ({r['holiday_name']})"))
    print(f"CA vs TMX closures {lo} to {hi}: {len(days)} weekdays, {len(eng_hol)} engine holidays")
    # Names: the nine statutory holidays in the Ontario guide.
    norm = lambda n: re.sub(r"\s*\(.*\)", "", n).strip().replace("Labor", "Labour")
    names = {norm(x) for n in eng_hol.values() for x in n.split(";")}
    off = set(fx["ontario"]["holidays"])
    print(f"CA holiday names vs Ontario guide ({fx['ontario']['count_text']} public holidays): "
          f"{'match' if names == off else 'DIFFER'}")
    if names != off:
        diffs.append(("CA", "-", f"Ontario guide: {sorted(off)}", f"engine: {sorted(names)}"))

    known_file = ROOT / "tests" / "official" / "tsx_known_differences.json"
    known = set()
    if known_file.exists():
        known = {(k["calendar"], k["date"]) for k in json.loads(known_file.read_text())["differences"]}
    for d in diffs:
        print("   ", *d, "[explained]" if (d[0], d[1]) in known else "")
    un = [d for d in diffs if (d[0], d[1]) not in known]
    print(f"differences: {len(diffs)}, unexplained: {len(un)}")
    sys.exit(1 if un else 0)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    a = ap.parse_args()
    fetch() if a.fetch else run_compare()
