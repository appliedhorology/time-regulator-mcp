#!/usr/bin/env python3
"""Compile IANA tzdata into core/data/tzdb.bin.

Downloads the tzdata and tzcode release tarballs from data.iana.org, builds
zic from the IANA sources, compiles every zone to TZif (slim), and packs the
result into one blob. Identical zones (links) share one copy.

    tools/build_tzdata.py              # latest release
    tools/build_tzdata.py --version 2026e
    tools/build_tzdata.py --verify     # rebuild the locked version and compare

Outputs (committed): core/data/tzdb.bin, core/data/TZDATA_VERSION,
tools/tzdata.lock (version and sha256 of the source tarballs).

Blob layout (little endian):
    magic "TRMTZ1\\0\\0", u32 zone_count,
    zone_count * [u8 name_len, name, u32 offset, u32 len]   (sorted by name)
    TZif data (offsets are relative to the start of the data section)
"""
import argparse
import hashlib
import json
import struct
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "core" / "data"
LOCK = ROOT / "tools" / "tzdata.lock"
BASE = "https://data.iana.org/time-zones"
SOURCES = ["africa", "antarctica", "asia", "australasia", "europe",
           "northamerica", "southamerica", "etcetera", "backward"]
SKIP = {"posixrules", "localtime"}


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as r:
        return r.read()


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def extract(blob: bytes, dest: Path) -> None:
    tmp = dest / "_t.tar.gz"
    tmp.write_bytes(blob)
    with tarfile.open(tmp) as t:
        t.extractall(dest, filter="data")
    tmp.unlink()


def build(version: str, tzdata: bytes, tzcode: bytes, work: Path) -> tuple[bytes, int]:
    src = work / "src"
    src.mkdir()
    extract(tzdata, src)
    extract(tzcode, src)
    found = (src / "version").read_text().strip()
    if found != version:
        sys.exit(f"tarball version file says {found}, expected {version}")
    subprocess.run(["make", "-s", "zic"], cwd=src, check=True, stdout=subprocess.DEVNULL)
    out = work / "zoneinfo"
    subprocess.run([str(src / "zic"), "-b", "slim", "-d", str(out)] + SOURCES,
                   cwd=src, check=True)
    zones = {}
    for p in sorted(out.rglob("*")):
        if not p.is_file():
            continue
        name = p.relative_to(out).as_posix()
        if name in SKIP or name.startswith(("posix/", "right/")):
            continue
        zones[name] = p.read_bytes()
    data = bytearray()
    where = {}
    for name in sorted(zones):
        b = zones[name]
        if b not in where:
            where[b] = (len(data), len(b))
            data += b
    index = bytearray()
    for name in sorted(zones):
        off, ln = where[zones[name]]
        n = name.encode()
        index += struct.pack("<B", len(n)) + n + struct.pack("<II", off, ln)
    blob = b"TRMTZ1\0\0" + struct.pack("<I", len(zones)) + bytes(index) + bytes(data)
    return blob, len(zones)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args()

    lock = json.loads(LOCK.read_text()) if LOCK.exists() else None
    if a.verify:
        if not lock:
            sys.exit("no lock file")
        version = lock["version"]
    else:
        version = a.version or fetch(f"{BASE}/tzdb/version").decode().strip()

    tzdata = fetch(f"{BASE}/releases/tzdata{version}.tar.gz")
    tzcode = fetch(f"{BASE}/releases/tzcode{version}.tar.gz")
    new_lock = {"version": version,
                "tzdata_sha256": sha256(tzdata),
                "tzcode_sha256": sha256(tzcode)}
    if a.verify and new_lock != lock:
        sys.exit("source tarball hashes differ from tools/tzdata.lock")

    with tempfile.TemporaryDirectory() as td:
        blob, n = build(version, tzdata, tzcode, Path(td))

    target = DATA / "tzdb.bin"
    if a.verify:
        if target.read_bytes() != blob:
            sys.exit("rebuilt tzdb.bin differs from the committed one")
        print(f"verified: tzdata {version}, {n} names, {len(blob)} bytes")
        return
    DATA.mkdir(parents=True, exist_ok=True)
    target.write_bytes(blob)
    (DATA / "TZDATA_VERSION").write_text(version + "\n")
    LOCK.write_text(json.dumps(new_lock, indent=2) + "\n")
    print(f"tzdata {version}: {n} names, {len(blob)} bytes")


if __name__ == "__main__":
    main()
