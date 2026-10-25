#!/usr/bin/env python3
"""Differential test: Rust engine vs Python zoneinfo, every IANA zone, 1970-2100.

Python's zoneinfo (a separate TZif reader and rules engine) is the oracle. It
loads the same compiled zone bytes the engine embeds (core/data/tzdb.bin), so
this checks the engine's logic, parsing and formatting, not zic's output.

For each zone name it checks:
  * instants: offset, abbreviation, DST flag and local time at a grid of
    instants, and at T-1s, T, T+1s around every transition found by scanning;
  * wall times: unique, nonexistent (gap) and ambiguous (overlap) resolution,
    with reject / earlier / later, on a grid and every 15 minutes within +-3h
    of every transition, converted to a second zone.

    cargo build --release -p trm-core --bin engine_eval
    python3 tests/oracle/differential.py            # full: all zones
    python3 tests/oracle/differential.py --quick    # subset for fast runs

Exit status is 1 if anything differs.
"""
import argparse
import io
import json
import multiprocessing as mp
import re
import struct
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent.parent
BLOB = ROOT / "core" / "data" / "tzdb.bin"
ENGINE = ROOT / "target" / "release" / "engine_eval"

UTC = timezone.utc
START = datetime(1970, 1, 3, tzinfo=UTC)
END = datetime(2100, 12, 28, tzinfo=UTC)
CLOCK = datetime(2026, 10, 25, 12, 0, 0, tzinfo=UTC)  # matches engine_eval
DAY = 86400

# Destination zones for converts, rotated per query.
TO_ZONES = ["UTC", "America/New_York", "Asia/Kolkata", "Australia/Lord_Howe",
            "Pacific/Chatham", "Europe/Dublin", "Asia/Kathmandu", "Africa/Casablanca"]

QUICK_ZONES = [
    "UTC", "America/New_York", "America/Sao_Paulo", "Europe/London", "Europe/Dublin",
    "Europe/Moscow", "Africa/Casablanca", "Africa/Monrovia", "Asia/Kolkata",
    "Asia/Kathmandu", "Asia/Tehran", "Australia/Sydney", "Australia/Lord_Howe",
    "Pacific/Apia", "Pacific/Chatham", "Pacific/Kiritimati", "America/St_Johns",
    "Antarctica/Troll", "America/Godthab", "Asia/Gaza", "US/Eastern", "Etc/GMT+12",
]


def load_blob(path: Path) -> dict[str, bytes]:
    b = path.read_bytes()
    assert b[:8] == b"TRMTZ1\0\0"
    (count,) = struct.unpack_from("<I", b, 8)
    i, idx = 12, []
    for _ in range(count):
        n = b[i]
        name = b[i + 1:i + 1 + n].decode()
        off, ln = struct.unpack_from("<II", b, i + 1 + n)
        idx.append((name, off, ln))
        i += 1 + n + 8
    return {name: b[i + off:i + off + ln] for name, off, ln in idx}


def zone(name: str, data: bytes) -> ZoneInfo:
    return ZoneInfo.from_file(io.BytesIO(data), key=name)


def sig(z: ZoneInfo, ts: int):
    d = datetime.fromtimestamp(ts, z)
    return (d.utcoffset(), d.tzname(), d.dst())


def transitions(z: ZoneInfo) -> list[int]:
    """Unix seconds of every offset/abbreviation/DST change in the window."""
    out = []
    lo = int(START.timestamp())
    hi = int(END.timestamp())
    prev = sig(z, lo)
    t = lo
    while t < hi:
        nxt = min(t + DAY, hi)
        cur = sig(z, nxt)
        if cur != prev:
            a, b = t, nxt  # change in (a, b]; bisect to the first second of the new state
            while b - a > 1:
                m = (a + b) // 2
                if sig(z, m) == prev:
                    a = m
                else:
                    b = m
            out.append(b)
        prev, t = cur, nxt
    return out


# ---- expected values, computed only with zoneinfo/datetime ----

def fmt_off(td: timedelta) -> str:
    s = int(td.total_seconds())
    sign = "-" if s < 0 else "+"
    a = abs(s)
    if a % 60:
        return f"{sign}{a // 3600:02}:{a % 3600 // 60:02}:{a % 60:02}"
    return f"{sign}{a // 3600:02}:{a % 3600 // 60:02}"


def fmt_local(d: datetime) -> str:
    base = d.strftime("%Y-%m-%dT%H:%M:%S")
    if d.microsecond:
        base += f".{d.microsecond // 1000:03}"
    return base + fmt_off(d.utcoffset())


def view(z_name: str, z: ZoneInfo, utc_dt: datetime) -> dict:
    d = utc_dt.astimezone(z)
    off = d.utcoffset()
    return {
        "timezone": z_name,
        "local_time": fmt_local(d),
        "utc_offset": fmt_off(off),
        "utc_offset_seconds": int(off.total_seconds()),
        "abbreviation": d.tzname(),
        "is_dst": bool(d.dst()),
    }


def fmt_utc(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S") + f".{d.microsecond // 1000:03}Z"


def expect_now(name, z, ts):
    u = datetime.fromtimestamp(ts, UTC)
    v = view(name, z, u)
    v["utc"] = fmt_utc(u)
    return v


def cand(inst: datetime, read: datetime) -> dict:
    """A candidate instant plus the offset and abbreviation used to read the
    wall time into it. `read` is the fold=0 or fold=1 reading of the wall time."""
    return {"instant": fmt_utc(inst),
            "read_with_offset": fmt_off(read.utcoffset()),
            "read_with_abbreviation": read.tzname()}


def label(c: dict) -> str:
    t = c["instant"]
    return f"{t[11:16]}Z on {t[:10]} (read with {c['read_with_abbreviation']}, {c['read_with_offset']})"


def wall_label(naive: datetime) -> str:
    w = naive.strftime("%H:%M:%S")
    if naive.microsecond:
        w += f".{naive.microsecond // 1000:03}"
    return f"{w} {naive.strftime('%Y-%m-%d')}"


def expect_convert(name, z, to_name, to_z, naive: datetime, d: str):
    """Returns the expected engine answer for a wall time, or an error stub."""
    d0 = naive.replace(tzinfo=z, fold=0)
    d1 = naive.replace(tzinfo=z, fold=1)
    u0, u1 = d0.astimezone(UTC), d1.astimezone(UTC)
    if u0 == u1:
        kind, inst = "unique", u0
    else:
        back = u0.astimezone(z).replace(tzinfo=None) == naive
        kind = "overlap" if back else "gap"
        early, late = min(u0, u1), max(u0, u1)
        if d == "reject":
            code = "ambiguous_local_time" if kind == "overlap" else "nonexistent_local_time"
            # Each candidate carries the offset/abbreviation of the reading that produced it.
            reads = {u0: d0, u1: d1}
            e, l = cand(early, reads[early]), cand(late, reads[late])
            parts = [wall_label(naive), name, label(e), label(l),
                     "happens twice" if kind == "overlap" else "does not exist"]
            return {"error": {"code": code, "details": {"earlier": e, "later": l}},
                    "_summary_parts": parts}, kind
        inst = early if d == "earlier" else late
    res = {
        "utc": fmt_utc(inst),
        "from": view(name, z, inst),
        "to": view(to_name, to_z, inst),
        "status": "projected" if inst > CLOCK else "confirmed",
        "resolution": {"unique": "unique",
                       "overlap": f"ambiguous_{d}", "gap": f"gap_{d}"}[kind],
    }
    return res, kind


# ---- query generation per zone ----

def gen_cases(name, z, trans, grid_days, zones):
    """Yield (query, expected) pairs."""
    # Instant grid and transition neighbours.
    ts = int(START.timestamp()) + 3600 * 5 + 17 * 60 + 41
    stop = int(END.timestamp())
    inst = []
    while ts < stop:
        inst.append(ts)
        ts += grid_days * DAY
    for t in trans:
        inst += [t - 1, t, t + 1]
    for t in inst:
        yield {"op": "now", "tz": name, "ts": t}, expect_now(name, z, t)

    # Wall times: a grid plus every 15 minutes within +-3h of each transition.
    walls = []
    base = START.replace(tzinfo=None) + timedelta(hours=11, minutes=7, seconds=13)
    end_n = END.replace(tzinfo=None)
    k = 0
    cur = base
    while cur < end_n:
        w = cur + timedelta(milliseconds=250) if k % 7 == 0 else cur
        walls.append(w)
        cur += timedelta(days=grid_days)
        k += 1
    for t in trans:
        # Cover both the pre- and post-transition local clocks.
        local_lo = datetime.fromtimestamp(t - 1, UTC).astimezone(z).replace(tzinfo=None)
        local_hi = datetime.fromtimestamp(t, UTC).astimezone(z).replace(tzinfo=None)
        for centre in (local_lo, local_hi):
            for step in range(-12, 13):
                walls.append(centre + timedelta(minutes=15 * step))
    for i, w in enumerate(walls):
        if not (START.replace(tzinfo=None) + timedelta(days=1) < w < end_n - timedelta(days=1)):
            continue
        to_name = zones[i % len(zones)]
        to_z = zones_cache(to_name)
        time_s = w.strftime("%Y-%m-%dT%H:%M:%S") + (f".{w.microsecond // 1000:03}" if w.microsecond else "")
        exp, kind = expect_convert(name, z, to_name, to_z, w, "reject")
        yield {"op": "convert", "time": time_s, "from": name, "to": to_name, "d": "reject"}, exp
        if kind != "unique":
            for d in ("earlier", "later"):
                exp, _ = expect_convert(name, z, to_name, to_z, w, d)
                yield {"op": "convert", "time": time_s, "from": name, "to": to_name, "d": d}, exp
        else:
            exp, _ = expect_convert(name, z, to_name, to_z, w, "later")
            yield {"op": "convert", "time": time_s, "from": name, "to": to_name, "d": "later"}, exp


_ZC: dict[str, ZoneInfo] = {}
_BLOB: dict[str, bytes] = {}


def zones_cache(name):
    if name not in _ZC:
        _ZC[name] = zone(name, _BLOB[name])
    return _ZC[name]


# ---- comparison ----

def compare(query, exp, got):
    """Return a list of differing field paths, or []."""
    diffs = []

    def walk(e, g, path):
        if isinstance(e, dict):
            if not isinstance(g, dict):
                diffs.append((path, e, g))
                return
            for k, v in e.items():
                if k not in g:
                    diffs.append((f"{path}.{k}", v, "<missing>"))
                else:
                    walk(v, g[k], f"{path}.{k}")
        elif e != g:
            diffs.append((path, e, g))

    walk(exp, got, "")
    return diffs


def run_zone_group(args):
    names, grid_days, per_zone_limit = args
    global _BLOB
    _BLOB = load_blob(BLOB)
    proc = subprocess.Popen([str(ENGINE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1 << 20)
    stats = {"now": 0, "convert": 0, "unique": 0, "gap": 0, "overlap": 0, "transitions": 0}
    mismatches = []
    trans_cache: dict[bytes, list[int]] = {}
    for name in names:
        z = zone(name, _BLOB[name])
        data = _BLOB[name]
        if data not in trans_cache:
            trans_cache[data] = transitions(z)
        trans = trans_cache[data]
        stats["transitions"] += len(trans)
        cases = list(gen_cases(name, z, trans, grid_days, TO_ZONES))
        payload = "\n".join(json.dumps(q) for q, _ in cases) + "\n"
        # Feed from a thread so a full stdout pipe cannot deadlock the engine.
        writer = threading.Thread(target=lambda p=payload: (proc.stdin.write(p), proc.stdin.flush()))
        writer.start()
        for q, exp in cases:
            got = json.loads(proc.stdout.readline())
            stats[q["op"]] += 1
            if q["op"] == "convert":
                if "error" in exp:
                    stats["gap" if exp["error"]["code"].startswith("nonexistent") else "overlap"] += 1
                elif exp["resolution"] == "unique":
                    stats["unique"] += 1
            parts = exp.pop("_summary_parts", None)
            d = compare(q, exp, got)
            if parts is not None:
                summary = got.get("error", {}).get("summary")
                if not isinstance(summary, str):
                    d.append((".error.summary", "<string>", summary))
                else:
                    for part in parts:
                        if part not in summary:
                            d.append((".error.summary", f"contains {part!r}", summary))
            if d:
                mismatches.append({"query": q, "diffs": d[:4]})
        writer.join()
    proc.stdin.close()
    proc.wait()
    return stats, mismatches


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--zones", help="regex of zone names to test")
    ap.add_argument("--grid-days", type=int, help="spacing of the regular grid (default 30, quick 90)")
    ap.add_argument("--jobs", type=int, default=mp.cpu_count())
    ap.add_argument("--show", type=int, default=15, help="mismatches to print")
    a = ap.parse_args()
    if not ENGINE.exists():
        sys.exit(f"build the engine first: cargo build --release -p trm-core --bin engine_eval ({ENGINE})")

    blob = load_blob(BLOB)
    names = sorted(blob)
    if a.quick:
        names = [n for n in QUICK_ZONES if n in blob]
    if a.zones:
        names = [n for n in names if re.search(a.zones, n)]
    grid = a.grid_days or (90 if a.quick else 30)

    t0 = time.time()
    chunks = [names[i::a.jobs * 4] for i in range(a.jobs * 4)]
    chunks = [c for c in chunks if c]
    with mp.Pool(a.jobs) as pool:
        results = pool.map(run_zone_group, [(c, grid, None) for c in chunks])
    total = {}
    bad = []
    for s, m in results:
        for k, v in s.items():
            total[k] = total.get(k, 0) + v
        bad += m
    version = (ROOT / "core" / "data" / "TZDATA_VERSION").read_text().strip()
    print(f"tzdata {version}, {len(names)} zone names, window 1970-2100, grid {grid} days, {time.time() - t0:.0f}s")
    print(f"  now queries:       {total['now']:>9}")
    print(f"  convert queries:   {total['convert']:>9}  (unique {total['unique']}, gap {total['gap']}, overlap {total['overlap']} rejections)")
    print(f"  transitions found: {total['transitions']:>9}")
    print(f"  mismatches:        {len(bad):>9}")
    for m in bad[: a.show]:
        print(json.dumps(m))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
