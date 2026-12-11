#!/usr/bin/env python3
"""Differential test: engine calendars vs the Python libraries, every date 1990-2040.

The oracles call `holidays` and `exchange_calendars` directly (not the exported
JSON), so a bug in tools/export_calendars.py shows up as a mismatch.

  * countries (US + 27 EU members): is_business_day for every date in the
    window, add_business_days from every date with several n, plus dates
    outside the country's coverage (must be refused);
  * exchanges (NYSE, NASDAQ): is_business_day and add_business_days over
    sessions, market_status at local noon every day and at open-1m, open,
    close-1m, close of every session, and next_market_open at the same instants;
  * staleness: randomized timestamps and max_age strings against datetime math, and market-time
    staleness (optional exchange) against exchange_calendars session open/close overlap.

    .venv/bin/pip install -r tools/requirements.txt
    cargo build --release -p trm-core --bin engine_eval
    .venv/bin/python tests/oracle/calendars_differential.py [--quick]

Exit status is 1 if anything differs.
"""
import argparse
import bisect
import datetime as dt
import json
import multiprocessing as mp
import random
import subprocess
import sys
import threading
import time
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent.parent
from engine_bin import ENGINE, ensure_engine  # noqa: E402
META = json.loads((ROOT / "core" / "data" / "calendars" / "META.json").read_text())
GENERATED = dt.date.fromisoformat(META["generated"])
CLOCK = dt.datetime(2026, 10, 25, 12, 0, 0, tzinfo=dt.timezone.utc)  # engine_eval's fixed clock
CLOCK_DATE = CLOCK.date()
WIN_FIRST, WIN_LAST = dt.date(1990, 1, 1), dt.date(2040, 12, 31)
NY = ZoneInfo("America/New_York")
UTC = dt.timezone.utc

COUNTRIES = "US AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE GB CA".split()
# public name -> (MIC, first year covered). Euronext venues start in 2001 (Euronext began trading in 2000).
EXCHANGES = {"NYSE": ("XNYS", 1990), "NASDAQ": ("XNAS", 1990), "XPAR": ("XPAR", 2001), "XAMS": ("XAMS", 2001),
             "XBRU": ("XBRU", 2001), "XLIS": ("XLIS", 2001), "XDUB": ("XDUB", 2001), "XMIL": ("XMIL", 2001),
             "XOSL": ("XOSL", 2001), "XLON": ("XLON", 2001), "XETR": ("XETR", 2001), "XTSE": ("XTSE", 2001)}
N_VALUES = [-10, -1, 0, 1, 5, 22]
DAY = dt.timedelta(days=1)


def daterange(a, b):
    d = a
    while d <= b:
        yield d
        d += DAY


def status_for(latest: dt.date) -> str:
    return "confirmed" if latest <= CLOCK_DATE and latest <= GENERATED else "projected"


def utc_str(t: dt.datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S") + ".000Z"


# ---- oracles ----

class Oracle:
    """Business-day oracle: a coverage range, a business-day list, and a way to
    classify a non-business day."""

    def __init__(self, code, first, last, is_weekend, holiday_name, business_days):
        self.code, self.first, self.last = code, first, last
        self.is_weekend, self.holiday_name = is_weekend, holiday_name
        self.bd = business_days  # sorted list of dates inside coverage

    def covers(self, d):
        return self.first <= d <= self.last

    def classify(self, d):
        if self.is_weekend(d):
            return "weekend", None
        n = self.holiday_name(d)
        return ("holiday", n) if n is not None else ("business_day", None)

    def expect_is_bd(self, d, exchange):
        if not self.covers(d):
            return {"error": {"code": "out_of_coverage"}}
        reason, name = self.classify(d)
        if exchange:
            reason = {"business_day": "trading_day", "holiday": "market_holiday"}.get(reason, reason)
        key = "is_trading_day" if exchange else "is_business_day"
        e = {"date": d.isoformat(), "calendar": self.code, "reason": reason,
             key: reason in ("business_day", "trading_day"), "status": status_for(d),
             "weekday": d.strftime("%A")}
        if reason == "holiday" and not exchange:
            e["holiday_name"] = name
        return e

    def expect_add(self, d, n, exchange):
        if not self.covers(d):
            return {"error": {"code": "out_of_coverage"}}
        if n == 0:
            return self._add_result(d, d, n, exchange)
        if n > 0:
            i = bisect.bisect_right(self.bd, d) + n - 1
        else:
            i = bisect.bisect_left(self.bd, d) + n
        if i < 0 or i >= len(self.bd):
            return {"error": {"code": "out_of_coverage"}}
        return self._add_result(d, self.bd[i], n, exchange)

    def _add_result(self, start, res, n, exchange):
        lo, hi = (start, res) if start <= res else (res, start)
        wk, hol = 0, []
        d = lo + DAY
        while d < hi:
            reason, name = self.classify(d)
            if reason == "weekend":
                wk += 1
            elif reason == "holiday":
                hol.append({"date": d.isoformat(), "name": name})
            d += DAY
        e = {"start_date": start.isoformat(), "n": n, "calendar": self.code,
             "result_date": res.isoformat(), "result_weekday": res.strftime("%A"),
             "skipped_weekend_days": wk, "skipped_holiday_count": len(hol),
             "status": status_for(max(start, res))}
        if not exchange:
            e["skipped_holidays"] = hol[:20]
        return e


def country_oracle(code):
    import holidays
    sub = {"GB": "ENG", "CA": "ON"}.get(code)
    start = getattr(holidays.country_holidays(code, subdiv=sub, years=2000).__class__, "start_year", 1900)
    from_year = max(1990, start)
    h = holidays.country_holidays(code, subdiv=sub, years=range(from_year, 2041), language="en_US")
    first = dt.date(from_year, 1, 1)
    wk = set(h.weekend)
    bd = [d for d in daterange(first, WIN_LAST) if d.weekday() not in wk and d not in h]
    return Oracle(code, first, WIN_LAST, lambda d: d.weekday() in wk, lambda d: h.get(d), bd)


def exchange_cal(mic, first):
    import exchange_calendars as xc
    return xc.get_calendar(mic, start=str(first), end=str(WIN_LAST))


def exchange_oracle(public, mic, first):
    cal = exchange_cal(mic, first)
    sessions = {s.date() for s in cal.sessions}
    bd = sorted(sessions)
    # Holiday names are not compared for exchanges; 'holiday' only needs to mean "closed weekday".
    return Oracle(mic, first, WIN_LAST, lambda d: d.weekday() >= 5,
                  lambda d: "closed" if d not in sessions else None, bd), cal


# ---- engine process helper ----

class Engine:
    def __init__(self):
        self.p = subprocess.Popen([str(ENGINE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True, bufsize=1 << 20)

    def run(self, cases):
        """cases: list of (query, expected). Returns list of mismatch dicts."""
        payload = "\n".join(json.dumps(q) for q, _ in cases) + "\n"
        w = threading.Thread(target=lambda: (self.p.stdin.write(payload), self.p.stdin.flush()))
        w.start()
        bad = []
        for q, exp in cases:
            got = json.loads(self.p.stdout.readline())
            diffs = diff(exp, got, "")
            if diffs:
                bad.append({"query": q, "diffs": diffs[:4]})
        w.join()
        return bad

    def close(self):
        self.p.stdin.close()
        self.p.wait()


def diff(e, g, path):
    out = []
    if isinstance(e, dict):
        if not isinstance(g, dict):
            return [(path, e, g)]
        for k, v in e.items():
            if k not in g:
                out.append((f"{path}.{k}", v, "<missing>"))
            else:
                out += diff(v, g[k], f"{path}.{k}")
    elif isinstance(e, list):
        if not isinstance(g, list) or len(e) != len(g):
            return [(path, e, g)]
        for i, (a, b) in enumerate(zip(e, g)):
            out += diff(a, b, f"{path}[{i}]")
    elif e != g:
        out.append((path, e, g))
    return out


# ---- jobs ----

def bd_cases(public, o, exchange, step, first=WIN_FIRST):
    days = list(daterange(first - 3 * DAY, WIN_LAST + 3 * DAY))[::step]
    for d in days:
        yield {"op": "is_business_day", "date": d.isoformat(), "cal": public}, o.expect_is_bd(d, exchange)
    for d in days:
        if not o.covers(d):
            continue
        for n in N_VALUES:
            yield {"op": "add_business_days", "date": d.isoformat(), "n": n, "cal": public}, o.expect_add(d, n, exchange)


def country_job(args):
    code, step = args
    o = country_oracle(code)
    eng = Engine()
    cases = list(bd_cases(code, o, False, step))
    bad = eng.run(cases)
    eng.close()
    return code, len(cases), bad


def local_noon(d, tz):
    return dt.datetime(d.year, d.month, d.day, 12, 0, tzinfo=tz).astimezone(UTC)


def ts_of(t):
    return int(t.timestamp())


def market_cases(public, mic, cal, o, step, first):
    import pandas as pd
    NY = ZoneInfo(cal.tz.key)  # the exchange's own zone
    sched = cal.schedule
    early = {x.date() for x in cal.early_closes}
    first_min, last_min = cal.first_minute, cal.last_minute

    def next_open(t):
        # The library cannot answer before its first minute; the next open is then the first one.
        if pd.Timestamp(t) < first_min:
            return first_min
        try:
            return cal.next_open(pd.Timestamp(t))
        except Exception:
            return None

    def is_open(t):
        if pd.Timestamp(t) < first_min:
            return False  # before the library's first minute
        return cal.is_open_on_minute(pd.Timestamp(t))

    def status_exp(t, d):
        """Expected market_status answer at UTC instant t on local date d."""
        sess = d in o.bd_set
        if sess:
            row = sched.loc[pd.Timestamp(d)]
            op, cl = row["open"].to_pydatetime(), row["close"].to_pydatetime()
        e = {"at": utc_str(t), "exchange": {"code": mic}}
        if sess:
            e["session"] = {"date": d.isoformat(), "opens_at_utc": utc_str(op), "closes_at_utc": utc_str(cl),
                            "early_close": d in early, "late_open": False}
            if op <= t < cl:
                e.update(state="open", is_open=True, reason="regular_session")
                e["next_close"] = {"closes_at_utc": utc_str(cl)}
            else:
                e.update(state="closed", is_open=False, reason="before_open" if t < op else "after_close")
        else:
            e.update(state="closed", is_open=False, reason="weekend" if d.weekday() >= 5 else "holiday")
        if not e["is_open"]:
            nx = next_open(t)
            if nx is None:
                return {"error": {"code": "out_of_coverage"}}
            e["next_open"] = {"opens_at_utc": utc_str(nx.to_pydatetime())}
        e["status"] = status_for(max(d, (nx.to_pydatetime().astimezone(NY).date() if not e["is_open"] else d)))
        return e

    def next_exp(t, d):
        nx = next_open(t)
        if nx is None:
            return {"error": {"code": "out_of_coverage"}}
        nd = nx.to_pydatetime().astimezone(NY).date()
        return {"after": utc_str(t), "currently_open": bool(is_open(t)),
                "next_open": {"opens_at_utc": utc_str(nx.to_pydatetime()), "date": nd.isoformat(),
                              "early_close": nd in early},
                "status": status_for(max(d, nd))}

    days = list(daterange(first, WIN_LAST))[::step]
    for d in days:
        t = local_noon(d, NY)
        yield {"op": "market_status", "ex": public, "ts": ts_of(t)}, status_exp(t, d)
        yield {"op": "next_market_open", "ex": public, "ts": ts_of(t)}, next_exp(t, d)
    one = dt.timedelta(minutes=1)
    for d in days:
        if d not in o.bd_set:
            continue
        row = sched.loc[pd.Timestamp(d)]
        op, cl = row["open"].to_pydatetime(), row["close"].to_pydatetime()
        for t in (op - one, op, cl - one, cl):
            if not (first_min - dt.timedelta(days=0) <= pd.Timestamp(t) <= last_min + one):
                continue
            yield {"op": "market_status", "ex": public, "ts": ts_of(t)}, status_exp(t, t.astimezone(NY).date())
            yield {"op": "next_market_open", "ex": public, "ts": ts_of(t)}, next_exp(t, t.astimezone(NY).date())


MARKET_SPAN = dt.timedelta(days=399)  # the engine accepts timestamps within 400 days of the clock


def market_staleness_cases(public, mic, cal, step, first):
    """Market-time staleness against exchange_calendars sessions (open/close columns, which
    include early closes and late opens). The oracle sums session overlap with prefix sums,
    so it shares no code with the engine's day-by-day walk. Each query carries its own clock."""
    import bisect
    sched = cal.schedule
    opens = [int(round(x.timestamp())) * 1000 for x in sched["open"]]
    closes = [int(round(x.timestamp())) * 1000 for x in sched["close"]]
    prefix = [0]
    for o, c in zip(opens, closes):
        prefix.append(prefix[-1] + (c - o))
    tz = ZoneInfo(cal.tz.key)

    def upto(t_ms):
        """Open-session milliseconds from the start of the data to t_ms."""
        i = bisect.bisect_right(closes, t_ms)  # sessions that closed at or before t_ms
        extra = max(0, t_ms - opens[i]) if i < len(opens) else 0
        return prefix[i] + extra

    def local_date(ms):
        return dt.datetime.fromtimestamp(ms / 1000, tz=UTC).astimezone(tz).date()

    def iso(ms):
        t = dt.datetime.fromtimestamp(ms // 1000, tz=UTC)
        return t.strftime("%Y-%m-%dT%H:%M:%S") + (f".{ms % 1000:03d}" if ms % 1000 else "") + "Z"

    def utc_ms(ms):  # the engine always prints milliseconds
        return dt.datetime.fromtimestamp(ms // 1000, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S") + f".{ms % 1000:03d}Z"

    lo_date, hi_date = first + dt.timedelta(days=420), WIN_LAST - dt.timedelta(days=420)
    rng = random.Random(f"staleness-{mic}")
    sessions = [i for i in range(len(opens)) if lo_date <= local_date(opens[i]) <= hi_date]
    picks = sessions[:: max(1, step)]

    def case(ts_ms, clock_ms, max_s):
        clock_ms = clock_ms // 1000 * 1000  # the engine takes the clock in whole seconds
        wall_ms = clock_ms - ts_ms
        market_ms = upto(clock_ms) - upto(ts_ms)  # negative when the timestamp is in the future
        latest = max(local_date(ts_ms), local_date(clock_ms))
        status = "confirmed" if latest <= clock_ms_date(clock_ms) and latest <= GENERATED else "projected"
        exp = {"measured_in": "market_time", "exchange": {"code": mic}, "timestamp": utc_ms(ts_ms),
               "wall_age_seconds": wall_ms / 1000, "market_age_seconds": market_ms / 1000,
               "max_age_seconds": max_s, "is_stale": market_ms > max_s * 1000, "is_future": wall_ms < 0,
               "margin_seconds": (max_s * 1000 - market_ms) / 1000, "status": status}
        return ({"op": "staleness", "timestamp": iso(ts_ms), "max_age": f"{max_s}s", "ex": public,
                 "clock": clock_ms // 1000}, exp)

    def clock_ms_date(ms):
        return dt.datetime.fromtimestamp(ms / 1000, tz=UTC).date()

    span_ms = int(MARKET_SPAN.total_seconds()) * 1000
    for i in picks:
        # The timestamp sits at a session edge; the clock is a random instant up to 399 days later
        # (and, every fourth case, earlier, so the timestamp is in the future).
        for ts_ms in (opens[i] - 1000, opens[i], opens[i] + 1000, closes[i] - 1000, closes[i], closes[i] + 1000):
            delta = rng.randint(0, span_ms) if rng.random() < 0.75 else -rng.randint(0, 7 * 86_400_000)
            clock_ms = (ts_ms + delta) // 1000 * 1000
            market_s = abs(upto(clock_ms) - upto(ts_ms)) // 1000
            max_s = max(1, market_s + rng.choice([-1, 0, 1])) if rng.random() < 0.7 else rng.choice([60, 3600, 86400])
            yield case(ts_ms, clock_ms, min(max_s, 3660 * 86400))
    for _ in range(max(40, 400 // max(1, step))):
        i = rng.choice(sessions)
        ts_ms = opens[i] + rng.randint(-3 * 86_400_000, 3 * 86_400_000) // 1000 * 1000 + rng.choice([0, 0, 250, 999])
        clock_ms = ts_ms + rng.randint(-5 * 86_400_000, span_ms)
        yield case(ts_ms, clock_ms, rng.choice([60, 900, 3600, 7200, 86400, 604800]))
    # Out of the 400-day span is refused, whatever the calendar says.
    ts_ms = opens[sessions[0]]
    yield ({"op": "staleness", "timestamp": iso(ts_ms), "max_age": "1h", "ex": public,
            "clock": (ts_ms + span_ms + 2 * 86_400_000) // 1000}, {"error": {"code": "invalid_timestamp"}})


def exchange_job(args):
    public, step = args
    mic, first_year = EXCHANGES[public]
    first = dt.date(first_year, 1, 1)
    o, cal = exchange_oracle(public, mic, first)
    o.bd_set = set(o.bd)
    eng = Engine()
    cases = list(bd_cases(public, o, True, step, first)) + list(market_cases(public, mic, cal, o, step, first))
    cases += list(market_staleness_cases(public, mic, cal, step, first))
    bad = eng.run(cases)
    eng.close()
    return public, len(cases), bad


# ---- staleness ----

DURATIONS = [("PT15M", 900), ("P1D", 86400), ("90s", 90), ("1h30m", 5400), ("2w", 1209600), ("P1DT2H", 93600),
             ("PT1S", 1), ("30M", 1800), ("PT36H", 129600), ("P2W", 1209600), ("45s", 45), ("3d", 259200)]


def staleness_job(step):
    rng = random.Random(20261025)
    eng = Engine()
    cases = []
    for _ in range(20000 // step):
        dur, secs = rng.choice(DURATIONS)
        # Mostly near the boundary, sometimes far away, sometimes in the future.
        delta = secs + rng.choice([-2, -1, 0, 1, 2]) if rng.random() < 0.6 else rng.randint(-100000, 5_000_000)
        ms = rng.choice([0, 0, 0, 250, 999])
        t = CLOCK - dt.timedelta(seconds=delta, milliseconds=0) + dt.timedelta(milliseconds=ms)
        tz = dt.timezone(dt.timedelta(minutes=rng.choice([0, 0, 60, -300, 330, 345])))
        s = t.astimezone(tz).isoformat(timespec="milliseconds" if ms else "seconds")
        if s.endswith("+00:00") and rng.random() < 0.5:
            s = s[:-6] + "Z"
        age_ms = int(round((CLOCK - t).total_seconds() * 1000))
        exp = {"timestamp": utc_str(t) if not ms else t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms:03d}Z",
               "age_seconds": age_ms / 1000, "max_age_seconds": secs,
               "is_stale": age_ms > secs * 1000, "is_future": age_ms < 0,
               "margin_seconds": (secs * 1000 - age_ms) / 1000, "status": "confirmed"}
        cases.append(({"op": "staleness", "timestamp": s, "max_age": dur}, exp))
    bad = eng.run(cases)
    eng.close()
    return "staleness", len(cases), bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--jobs", type=int, default=mp.cpu_count())
    ap.add_argument("--show", type=int, default=12)
    a = ap.parse_args()
    ensure_engine()
    step = 37 if a.quick else 1  # every 37th day in quick mode

    t0 = time.time()
    with mp.Pool(a.jobs) as pool:
        jobs = [pool.apply_async(exchange_job, ((p, step),)) for p in EXCHANGES]
        jobs += [pool.apply_async(country_job, ((c, step),)) for c in COUNTRIES]
        jobs += [pool.apply_async(staleness_job, (step if step > 1 else 1,))]
        results = [j.get() for j in jobs]
    total = sum(n for _, n, _ in results)
    bad = [(name, m) for name, _, ms in results for m in ms]
    print(f"calendar data {META['calendar_data_version']}, window 1990-2040, {time.time() - t0:.0f}s"
          f"{' (quick: every 37th day)' if a.quick else ''}")
    for name, n, ms in results:
        print(f"  {name:<10} {n:>9} queries  {len(ms):>6} mismatches")
    print(f"  total      {total:>9} queries  {len(bad):>6} mismatches")
    for name, m in bad[: a.show]:
        print(name, json.dumps(m)[:600])
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
