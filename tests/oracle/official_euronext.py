#!/usr/bin/env python3
"""Verify the engine's Euronext holidays and half days against Euronext's own
published holiday calendars, and list every difference.

Source: https://live.euronext.com/en/resources/trading-hours-holidays
  * 2022-2026: tables per market (Amsterdam, Brussels, Dublin, Lisbon, Milan, Oslo, Paris).
    Milan appears from 2023; the 2022 and earlier tables have no Milan column.
  * 2019-2021: prose lists of closed days and half days.
Euronext lists only the exceptions to "open Monday to Friday". Weekday dates that
are not listed are full trading days. Milan's own calendar is Borsa Italiana's;
Euronext's page only covers Milan from 2023.

    python3 tests/oracle/official_euronext.py --fetch   # re-download and re-parse
    python3 tests/oracle/official_euronext.py           # compare the engine with the saved fixture

Fetching writes tests/official/euronext.json (parsed dates, source URL, hash,
retrieval date).
"""
import argparse
import datetime as dt
import hashlib
import html
import json
import re
import subprocess
import sys
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
FIXTURE = ROOT / "tests" / "official" / "euronext.json"
ENGINE = ROOT / "target" / "release" / "engine_eval"
URL = "https://live.euronext.com/en/resources/trading-hours-holidays"

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
MO = "|".join(MONTHS)
MARKETS = {"Amsterdam": "XAMS", "Brussels": "XBRU", "Dublin": "XDUB", "Lisbon": "XLIS",
           "Milan": "XMIL", "Oslo": "XOSL", "Paris": "XPAR"}
CORE = ["XAMS", "XBRU", "XLIS", "XPAR"]


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read()


class Page(HTMLParser):
    """Events in page order: ('text', str) and ('cell', str, new_row_flag)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.events = []
        self.skip = 0
        self.in_cell = False
        self.cell = []
        self.new_row = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "tr":
            self.new_row = True
        elif tag in ("td", "th"):
            self.in_cell, self.cell = True, []
        elif tag in ("p", "li", "h1", "h2", "h3", "h4", "div", "br") and not self.in_cell:
            self.events.append(("break", ""))

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip -= 1
        elif tag in ("td", "th") and self.in_cell:
            self.in_cell = False
            self.events.append(("cell", " ".join("".join(self.cell).split()), self.new_row))
            self.new_row = False

    def handle_data(self, data):
        if self.skip:
            return
        if self.in_cell:
            self.cell.append(data)
        else:
            self.events.append(("text", data))


def to_date(day, month, year):
    return dt.date(int(year), MONTHS.index(month) + 1, int(day))


def classify(cell: str):
    if "Closed" in cell:
        return "closed"
    if "Half" in cell:
        return "half"
    return "full"


def parse_tables(events):
    """Table rows -> {year: {market: {'closed': [...], 'half': [...]}}}."""
    out = {}
    year = None
    markets = None
    row = None
    rows = []
    for ev in events:
        if ev[0] == "text":
            m = re.search(r"(\d{4}) Holiday Calendar|Calendar of business days (\d{4})", ev[1])
            if m:
                year = int(m.group(1) or m.group(2))
        elif ev[0] == "cell":
            _, text, new_row = ev
            if new_row or row is None:
                row = []
                rows.append((year, row))
            row.append(text)
    for year, cells in rows:
        names = [c for c in cells if c in MARKETS]
        if len(names) >= 6 and len(names) == len([c for c in cells if c]) - len([c for c in cells if c and c not in MARKETS]):
            markets = [MARKETS[c] for c in cells if c in MARKETS]
            continue
        if not markets or len(cells) < len(markets) + 1:
            continue
        width = len(markets) + 1
        for i in range(0, len(cells) - width + 1, width):
            chunk = cells[i:i + width]
            states = [classify(c) for c in chunk[1:]]
            if all(s == "full" for s in states):
                continue
            label = chunk[0]
            m = re.search(rf"(\d{{1,2}})\s*(?:and|to|–|-)\s*", label)
            dates = re.findall(rf"(\d{{1,2}})\s+({MO})(?:\s+(\d{{4}}))?", label)
            if len(dates) != 1 or re.search(r"\band\b|\bto\b|–", label.split("(")[0]):
                sys.exit(f"cannot parse a non-full row with several dates: {label!r}")
            d, mon, y = dates[0]
            date = to_date(d, mon, y or year)
            if y and int(y) != year:
                sys.exit(f"year mismatch in {label!r} under {year}")
            for mk, s in zip(markets, states):
                if s != "full":
                    slot = out.setdefault(year, {}).setdefault(mk, {"closed": [], "half": [], "label": {}})
                    slot[s].append(date.isoformat())
                    slot["label"][date.isoformat()] = label
    return out


def parse_prose(text: str, year: int):
    """2019-2021 prose lists. Returns {market: {'closed': [...], 'half': [...]}}.

    A line that names a date and a market-specific closure ("Oslo Børs closed",
    "Euronext Dublin closed") applies to that market only; other date lines are
    closures for every market in the table. Half-day sentences apply to every
    market except where the text says Oslo Børs is closed or is the only market
    with a half day.
    """
    out = {}

    def add(mk, kind, date, label):
        slot = out.setdefault(mk, {"closed": [], "half": [], "label": {}})
        slot[kind].append(date.isoformat())
        slot["label"][date.isoformat()] = label

    everyone = CORE if year == 2019 else CORE + ["XDUB", "XOSL"]
    half_markets = CORE + ["XDUB"]
    date_re = re.compile(rf"(\d{{1,2}}) ({MO}) (\d{{4}})")
    items = []
    for raw in text.splitlines():
        raw = raw.strip()
        if not raw:
            continue
        if items and not re.match(r"(Monday|Tuesday|Wednesday|Thursday|Friday|On |The |For |Contacts)", raw):
            items[-1] += " " + raw
        else:
            items.append(raw)
    lines = []
    for it in items:
        lines += re.split(r"(?<=[.)])\s+(?=On )", it)
    for line in lines:
        low = line.lower()
        dates = [to_date(*m.groups()) for m in date_re.finditer(line)]
        if "half day" in low and dates:
            if "oslo" in low and "exception" not in low:
                for d in dates:
                    add("XOSL", "half", d, line[:90])
            else:
                # Only the dates named before the first "trading will be" are the half days.
                head = line.split("trading will be")[0].split("trading on")[0]
                hd = [to_date(*m.groups()) for m in date_re.finditer(head)] or dates
                for d in hd:
                    for mk in half_markets:
                        add(mk, "half", d, line[:90])
                    if "exception of oslo" in low and "closed" in low:
                        add("XOSL", "closed", d, line[:90])
            continue
        m = re.match(rf"^(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) (\d{{1,2}}) ({MO}) (\d{{4}})\s*(?:\((.*)\))?[.]?$", line)
        if m:
            d = to_date(*m.groups()[:3])
            note = (m.group(4) or "").lower()
            if "oslo" in note and "closed" in note:
                targets = ["XOSL"]
            elif "dublin" in note and "closed" in note:
                targets = ["XDUB"]
            else:
                targets = everyone
            for t in targets:
                add(t, "closed", d, line[:90])
    return out


def fetch():
    raw = get(URL)
    p = Page()
    p.feed(raw.decode("utf8", "replace"))
    tables = parse_tables(p.events)

    text = html.unescape(re.sub(r"<[^>]+>", "\n", re.sub(r"<script.*?</script>|<style.*?</style>", "", raw.decode("utf8", "replace"), flags=re.S)))
    text = re.sub(r"[ \t​\xa0]+", " ", text)
    prose = {}
    for y in (2019, 2020, 2021):
        i = text.find(f"Calendar of business days {y}")
        j = text.find("Calendar of business days", i + 10)
        if j < 0:
            j = text.find("Contacts", i)
        prose[y] = (i, text[i:j if j > 0 else i + 6000])
    out_years = {str(y): v for y, v in tables.items()}
    notes = {}
    for y, (i, block) in prose.items():
        mk = parse_prose(block, y)
        # half days: stated in sentences
        half_all = [to_date(d, mo, yy).isoformat() for d, mo, yy in re.findall(rf"on (?:\w+day )?(\d{{1,2}}) ({MO}) (\d{{4}}) \((?:Christmas|New Year)", block, flags=re.I)]
        out_years.setdefault(str(y), {})
        for k, v in mk.items():
            out_years[str(y)][k] = v
        notes[y] = block.strip()[:1500]
    fx = {
        "source": URL,
        "retrieved": dt.date.today().isoformat(),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "years": out_years,
        "prose_blocks": notes,
    }
    FIXTURE.write_text(json.dumps(fx, indent=1, sort_keys=True) + "\n")
    print("wrote", FIXTURE.relative_to(ROOT), {y: sorted(v) for y, v in out_years.items()})


# ---- compare ----

# Half-day closing times stated on the page, as local wall-clock times:
# 14:05 CET for Amsterdam, Brussels, Paris; 13:05 in Lisbon (one hour behind CET);
# Dublin equities 12:28 Dublin time (13:28 CET). Oslo's half-day hours are in a
# separate download that is not read here, so Oslo half-day close times are not checked.
PARTIAL = {("XDUB", "2019"), ("XOSL", "2020")}
HALF_CLOSE = {"XAMS": "14:05", "XBRU": "14:05", "XPAR": "14:05", "XLIS": "13:05", "XDUB": "12:28"}


def engine_year(mic: str, year: int):
    qs, days = [], []
    d = dt.date(year, 1, 1)
    while d.year == year:
        if d.weekday() < 5:
            t = dt.datetime(d.year, d.month, d.day, 10, 0, tzinfo=dt.timezone.utc)
            qs.append(json.dumps({"op": "market_status", "ex": mic, "ts": int(t.timestamp())}))
            days.append(d)
        d += dt.timedelta(days=1)
    p = subprocess.run([str(ENGINE)], input="\n".join(qs) + "\n", capture_output=True, text=True, check=True)
    out = {}
    for day, line in zip(days, p.stdout.splitlines()):
        r = json.loads(line)
        if r["reason"] == "holiday":
            out[day.isoformat()] = ("closed", r.get("closure_name"), None)
        else:
            s = r["session"]
            out[day.isoformat()] = ("half" if s["early_close"] else "full", s.get("note"), s["closes_at_local"][11:16])
    return out


def run_compare():
    if not ENGINE.exists():
        sys.exit("build the engine first: cargo build --release -p trm-core --bin engine_eval")
    fx = json.loads(FIXTURE.read_text())
    diffs, checked, notes = [], 0, []
    for year, markets in sorted(fx["years"].items()):
        for mic, slot in sorted(markets.items()):
            closed, half = set(slot["closed"]), set(slot["half"])
            # Euronext's own lists omit these: the 2019 list says nothing about Dublin's local
            # closures, and the 2020 list leaves Oslo's holidays to Oslo Bors. Only dates the
            # page does list are checked for them.
            partial = (mic, year) in PARTIAL
            eng = engine_year(mic, int(year))
            for day, (state, name, close) in sorted(eng.items()):
                want = "closed" if day in closed else "half" if day in half else "full"
                if partial and want == "full":
                    continue
                checked += 1
                if state != want:
                    diffs.append((mic, day, f"official {want}", f"engine {state}" + (f" ({name})" if name else "")))
                elif want == "half" and mic in HALF_CLOSE and close != HALF_CLOSE[mic]:
                    diffs.append((mic, day, f"official half-day close {HALF_CLOSE[mic]}", f"engine close {close}"))
    print(f"Euronext official calendars (retrieved {fx['retrieved']}, sha256 {fx['sha256'][:12]}): years {min(fx['years'])}-{max(fx['years'])}")
    print(f"  market-days compared: {checked}")
    print(f"  differences: {len(diffs)}")
    known_file = ROOT / "tests" / "official" / "euronext_known_differences.json"
    known = set()
    if known_file.exists():
        known = {(k["exchange"], k["date"]) for k in json.loads(known_file.read_text())["differences"]}
    unexplained = [d for d in diffs if (d[0], d[1]) not in known]
    for d in diffs:
        print("   ", *d, "" if (d[0], d[1]) not in known else "[explained]")
    print(f"  unexplained: {len(unexplained)}")
    sys.exit(1 if unexplained else 0)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    a = ap.parse_args()
    fetch() if a.fetch else run_compare()
