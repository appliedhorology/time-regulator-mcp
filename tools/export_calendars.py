#!/usr/bin/env python3
"""Export holiday and exchange calendar data to JSON for the engine.

Reads the open-source `holidays` (MIT) and `exchange_calendars` (Apache-2.0)
libraries and writes compact JSON under core/data/calendars/. The engine loads
that JSON and does all business-day and session math itself; nothing here is
typed by hand except country and exchange display names.

    python3 -m venv .venv && .venv/bin/pip install -r tools/requirements.txt
    .venv/bin/python tools/export_calendars.py            # all calendars
    .venv/bin/python tools/export_calendars.py --check    # re-export and compare

Output:
    holidays/<CC>.json      one per country: holiday dates and names
    exchanges/<MIC>.json    one per exchange: closed days, early closes, eras
    META.json               data version, generation date, library versions

Dates are integers yyyymmdd. Weekdays are 0=Monday.
"""
import argparse
import datetime as dt
import hashlib
import importlib.metadata as md
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "core" / "data" / "calendars"

PINS = {"pandas": "3.0.6", "exchange_calendars": "4.13.2", "holidays": "0.107"}
WINDOW_START = dt.date(1990, 1, 1)
WINDOW_END = dt.date(2040, 12, 31)

COUNTRIES = {
    "US": "United States", "AT": "Austria", "BE": "Belgium", "BG": "Bulgaria",
    "HR": "Croatia", "CY": "Cyprus", "CZ": "Czechia", "DK": "Denmark",
    "EE": "Estonia", "FI": "Finland", "FR": "France", "DE": "Germany",
    "GR": "Greece", "HU": "Hungary", "IE": "Ireland", "IT": "Italy",
    "LV": "Latvia", "LT": "Lithuania", "LU": "Luxembourg", "MT": "Malta",
    "NL": "Netherlands", "PL": "Poland", "PT": "Portugal", "RO": "Romania",
    "SK": "Slovakia", "SI": "Slovenia", "ES": "Spain", "SE": "Sweden",
    # Bank holidays are devolved. England and Wales share one list (identical in the library);
    # the London Stock Exchange follows it. Scotland and Northern Ireland differ and are not modeled.
    "GB": "United Kingdom (England and Wales)",
    # Canada has federal and provincial holidays; the library's province-free list leaves out
    # Victoria Day, Thanksgiving and Boxing Day. The Toronto Stock Exchange follows Ontario's list
    # (plus the Civic Holiday, which is not statutory), so the calendar is Ontario's.
    "CA": "Canada (Ontario)",
}
EXCHANGE_NOTES = {"XTSE": "Exchange scope: closes on the next weekday when Canada Day, New Year's Day, Christmas Day or Boxing Day falls on a weekend, and closes for the Civic Holiday. The CA calendar does not move Canada Day, and observes only one day for Christmas and Boxing Day when Christmas Day is a Sunday."}
SUBDIV = {"GB": "ENG", "CA": "ON"}
SCOPE_NOTES = {"CA": "Calendar scope: Ontario public holidays (the province of Toronto). Federal holidays and other provinces' holidays are not modeled. The Civic Holiday is not a statutory holiday. Canada Day is not moved to the next weekday when it falls on a weekend; New Year's Day, Christmas Day and Boxing Day are. The Toronto Stock Exchange (XTSE) also closes on the next weekday for Canada Day, and closes on both 26 and 27 December when Christmas Day falls on a Sunday.",
               "GB": "Calendar scope: England and Wales bank holidays. Scotland and Northern Ireland holidays are not modeled."}

# Public name -> (exchange_calendars code, display name, aliases the engine accepts)
EXCHANGES = {
    "XNYS": ("XNYS", "New York Stock Exchange", ["NYSE"]),
    # exchange_calendars defines XNAS as an alias of the XNYS calendar. It is
    # exported as its own file so it can be verified and corrected separately.
    "XNAS": ("XNAS", "Nasdaq", ["NASDAQ"]),
    # Euronext cash markets that exchange_calendars models (each has its own calendar).
    "XPAR": ("XPAR", "Euronext Paris", ["PARIS"]),
    "XAMS": ("XAMS", "Euronext Amsterdam", ["AMSTERDAM"]),
    "XBRU": ("XBRU", "Euronext Brussels", ["BRUSSELS"]),
    "XLIS": ("XLIS", "Euronext Lisbon", ["LISBON"]),
    "XDUB": ("XDUB", "Euronext Dublin", ["DUBLIN"]),
    "XMIL": ("XMIL", "Euronext Milan", ["MILAN"]),
    "XOSL": ("XOSL", "Euronext Oslo", ["OSLO"]),
    "XLON": ("XLON", "London Stock Exchange", ["LSE"]),
    # XFRA (Frankfurt floor) has the identical calendar in exchange_calendars and is not exported.
    "XETR": ("XETR", "Xetra", ["XETRA"]),
    "XTSE": ("XTSE", "Toronto Stock Exchange", ["TSX"]),
}
# Euronext began trading in September 2000, so its venues are covered from 2001.
# Earlier years would be the separate national bourses (Paris Bourse, Amsterdam, ...).
EXCHANGE_START_YEAR = {k: 2001 for k in ("XPAR", "XAMS", "XBRU", "XLIS", "XDUB", "XMIL", "XOSL")}
# London is covered from 2001 too: the library models one fixed 08:00-16:30 session for every
# year, and earlier trading hours and closures are not verified.
EXCHANGE_START_YEAR["XLON"] = 2001
EXCHANGE_START_YEAR["XETR"] = 2001
EXCHANGE_START_YEAR["XTSE"] = 2001


def ymd(d) -> int:
    return d.year * 10000 + d.month * 100 + d.day


def check_pins() -> dict:
    found = {}
    for pkg, want in PINS.items():
        have = md.version(pkg)
        if have != want:
            sys.exit(f"{pkg}=={have} installed, tools/requirements.txt pins {want}")
        found[pkg] = have
    return found


def dump(path: Path, obj) -> bytes:
    data = (json.dumps(obj, separators=(",", ":"), ensure_ascii=False, sort_keys=True) + "\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


# ---- holidays ----

def export_country(code: str, name: str) -> dict:
    import holidays

    sub = SUBDIV.get(code)
    cls = holidays.country_holidays(code, subdiv=sub, years=2000).__class__
    start_year = getattr(cls, "start_year", 1900)
    from_year = max(WINDOW_START.year, start_year)
    years = range(from_year, WINDOW_END.year + 1)
    try:
        h = holidays.country_holidays(code, subdiv=sub, years=years, language="en_US")
        lang = "en_US"
    except Exception:
        h = holidays.country_holidays(code, subdiv=sub, years=years)
        lang = h.default_language or "default"
    names, idx = [], {}
    rows = []
    for d, n in sorted(h.items()):
        if n not in idx:
            idx[n] = len(names)
            names.append(n)
        rows.append([ymd(d), idx[n]])
    weekend = sorted(h.weekend)
    extra = {"scope_note": SCOPE_NOTES[code]} if code in SCOPE_NOTES else {}
    return {
        **extra,
        "schema": 1, "kind": "holidays", "code": code, "name": name,
        "source": "holidays", "names_language": lang,
        "from_year": from_year, "to_year": WINDOW_END.year,
        "weekend": weekend, "names": names, "holidays": rows,
    }


# ---- exchanges ----

def camel_to_words(s: str) -> str:
    """HurricaneSandyClosings -> 'Hurricane Sandy Closings' (module variable names)."""
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", s)
    return s.replace("Daysof", "Days of")


def build_name_maps(cal, start, end):
    """date -> name for closures and for early closes / late opens."""
    import pandas as pd

    mod = sys.modules[type(cal).__module__]
    closed_names = {}
    # Regular holidays: rule names.
    for rule in cal.regular_holidays.rules:
        for d in rule.dates(pd.Timestamp(start), pd.Timestamp(end)):
            closed_names.setdefault(d.date(), rule.name)
    # Ad hoc closures: the module-level list a date came from names the event.
    for var, val in vars(mod).items():
        if var.startswith("_") or hasattr(val, "rules"):
            continue
        if isinstance(val, (list, pd.DatetimeIndex)) and len(val) and all(isinstance(x, pd.Timestamp) for x in val):
            for x in val:
                closed_names.setdefault(x.date(), "Special closure: " + camel_to_words(var))
    early_names = {}
    for _t, hc in cal.special_closes:
        for rule in hc.rules:
            for d in rule.dates(pd.Timestamp(start), pd.Timestamp(end)):
                early_names.setdefault(d.date(), rule.name)
    for _t, hc in cal.special_opens:
        for rule in hc.rules:
            for d in rule.dates(pd.Timestamp(start), pd.Timestamp(end)):
                early_names.setdefault(d.date(), rule.name)
    return closed_names, early_names


def era_list(times):
    out = []
    for start, t in times:
        if not isinstance(t, dt.time):
            sys.exit(f"unsupported era time entry {start!r} {t!r}")
        out.append([None if start is None else ymd(start.date() if hasattr(start, "date") else start), t.strftime("%H:%M")])
    return out


def era_at(eras, d):
    cur = None
    for start, t in eras:
        if start is None or start <= ymd(d):
            cur = t
    return cur


def export_exchange(key: str) -> dict:
    import exchange_calendars as xc
    import pandas as pd

    mic, display, aliases = EXCHANGES[key]
    start = dt.date(EXCHANGE_START_YEAR.get(key, WINDOW_START.year), 1, 1)
    cal = xc.get_calendar(mic, start=str(start), end=str(WINDOW_END))
    tzname = cal.tz.key
    weekend = [i for i, c in enumerate(cal.weekmask) if c == "0"]
    if getattr(cal, "break_start_nanos", None) is not None and cal.has_break:
        sys.exit(f"{mic}: lunch breaks are not supported by the engine format")
    if not all(c == "1" or c == "0" for c in cal.weekmask):
        sys.exit("odd weekmask")

    sess = {s.date() for s in cal.sessions}
    closed_names, early_names = build_name_maps(cal, start, WINDOW_END)
    names, idx = [], {}

    def nm(n):
        if n not in idx:
            idx[n] = len(names)
            names.append(n)
        return idx[n]

    open_eras = era_list(cal.open_times)
    close_eras = era_list(cal.close_times)

    closed, exceptions = [], []
    d = start
    sched = cal.schedule
    one = dt.timedelta(days=1)
    while d <= WINDOW_END:
        if d.weekday() not in weekend:
            if d not in sess:
                closed.append([ymd(d), nm(closed_names.get(d, "Closed (no rule name)"))])
            else:
                row = sched.loc[pd.Timestamp(d)]
                lo = row["open"].tz_convert(tzname)
                lc = row["close"].tz_convert(tzname)
                if lo.date() != d or lc.date() != d:
                    sys.exit(f"{mic} {d}: session crosses midnight, unsupported")
                o, c = lo.strftime("%H:%M"), lc.strftime("%H:%M")
                if lo.second or lc.second:
                    sys.exit(f"{mic} {d}: seconds in session times")
                ro, rc = era_at(open_eras, d), era_at(close_eras, d)
                if o != ro or c != rc:
                    exceptions.append([
                        ymd(d), o if o != ro else None, c if c != rc else None,
                        nm(early_names.get(d, "Early close" if c != rc else "Late open")),
                    ])
        d += one
    out = {
        **({"scope_note": EXCHANGE_NOTES[key]} if key in EXCHANGE_NOTES else {}),
        "schema": 1, "kind": "exchange", "code": mic, "name": display, "aliases": aliases,
        "source": "exchange_calendars", "tz": tzname,
        "from": ymd(start), "to": ymd(WINDOW_END),
        "weekend": weekend, "open_times": open_eras, "close_times": close_eras,
        "names": names, "closed": closed, "exceptions": exceptions,
    }
    self_check_exchange(out, cal, start)
    return out


def self_check_exchange(data, cal, start):
    """Rebuild every session from the exported rules and compare with the library."""
    import pandas as pd
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(data["tz"])
    closed = {r[0] for r in data["closed"]}
    exc = {r[0]: r for r in data["exceptions"]}
    got = {}
    d = start
    while d <= WINDOW_END:
        k = ymd(d)
        if d.weekday() not in data["weekend"] and k not in closed:
            o, c = era_at(data["open_times"], d), era_at(data["close_times"], d)
            if k in exc:
                o = exc[k][1] or o
                c = exc[k][2] or c
            def at(hm):
                h, m = map(int, hm.split(":"))
                return dt.datetime(d.year, d.month, d.day, h, m, tzinfo=tz).astimezone(dt.timezone.utc)
            got[d] = (at(o), at(c))
        d += dt.timedelta(days=1)
    want = {s.date(): (r["open"].to_pydatetime(), r["close"].to_pydatetime()) for s, r in cal.schedule.iterrows()}
    if got != want:
        bad = [k for k in sorted(set(got) | set(want)) if got.get(k) != want.get(k)]
        sys.exit(f"{data['code']}: export does not reproduce the library schedule, first diff {bad[:3]}")


def build(as_of: dt.date):
    libs = check_pins()
    files = {}
    for code, name in COUNTRIES.items():
        files[f"holidays/{code}.json"] = export_country(code, name)
    for key in EXCHANGES:
        files[f"exchanges/{key}.json"] = export_exchange(key)
    h = hashlib.sha256()
    blobs = {}
    for rel in sorted(files):
        b = (json.dumps(files[rel], separators=(",", ":"), ensure_ascii=False, sort_keys=True) + "\n").encode()
        blobs[rel] = b
        h.update(rel.encode() + b"\0" + b)
    version = f"{as_of.isoformat()}+{h.hexdigest()[:8]}"
    meta = {
        "schema": 1, "calendar_data_version": version, "generated": as_of.isoformat(),
        "window": {"from": ymd(WINDOW_START), "to": ymd(WINDOW_END)},
        "sources": {
            "holidays": {"version": libs["holidays"], "license": "MIT"},
            "exchange_calendars": {"version": libs["exchange_calendars"], "license": "Apache-2.0"},
            "pandas": {"version": libs["pandas"], "license": "BSD-3-Clause", "use": "build time only"},
        },
    }
    blobs["META.json"] = (json.dumps(meta, separators=(",", ":"), sort_keys=True) + "\n").encode()
    return blobs, version


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="rebuild and compare with the committed files")
    ap.add_argument("--as-of", help="generation date YYYY-MM-DD (default: today, or the committed date with --check)")
    a = ap.parse_args()
    if a.check:
        committed = json.loads((OUT / "META.json").read_text())
        as_of = dt.date.fromisoformat(committed["generated"])
    else:
        as_of = dt.date.fromisoformat(a.as_of) if a.as_of else dt.date.today()
    blobs, version = build(as_of)
    if a.check:
        bad = [r for r, b in blobs.items() if not (OUT / r).exists() or (OUT / r).read_bytes() != b]
        if bad:
            sys.exit(f"differs from committed: {bad[:5]}")
        print(f"verified {version}: {len(blobs)} files")
        return
    for rel, b in blobs.items():
        p = OUT / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b)
    total = sum(len(b) for b in blobs.values())
    print(f"calendar data {version}: {len(blobs)} files, {total} bytes")


if __name__ == "__main__":
    main()
