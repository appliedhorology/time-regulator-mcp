"""Locate engine_eval and make sure it is built from the current data and source.

The engine embeds core/data at build time, so a test run against an old binary can
pass on stale data. Every oracle script calls ensure_engine() before it uses the
binary:

  * by default it runs `cargo build --release -p trm-core --bin engine_eval`
    (a no-op when nothing changed) and stops if the build fails;
  * with TRM_NO_REBUILD=1 it does not build, and stops with a clear error if the
    binary is older than any file in core/data, core/src, core/build.rs or the
    Cargo manifests.
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
ENGINE = ROOT / "target" / "release" / "engine_eval"
BUILD = ["cargo", "build", "--release", "-q", "-p", "trm-core", "--bin", "engine_eval"]
WATCHED = ["core/data", "core/src", "core/build.rs", "core/Cargo.toml", "Cargo.toml", "Cargo.lock"]


def newest_input():
    """(mtime, path) of the newest file the binary is built from."""
    best = (0.0, None)
    for rel in WATCHED:
        p = ROOT / rel
        files = [p] if p.is_file() else [f for f in p.rglob("*") if f.is_file()]
        for f in files:
            m = f.stat().st_mtime
            if m > best[0]:
                best = (m, f)
    return best


def stale_reason():
    """None when the binary is at least as new as every input, else a message."""
    if not ENGINE.exists():
        return f"{ENGINE} does not exist"
    m, f = newest_input()
    if f is not None and ENGINE.stat().st_mtime < m:
        return f"{ENGINE.relative_to(ROOT)} is older than {f.relative_to(ROOT)}"
    return None


def ensure_engine():
    if os.environ.get("TRM_NO_REBUILD") == "1":
        why = stale_reason()
        if why:
            sys.exit(f"stale engine binary: {why}. Rebuild with: {' '.join(BUILD)} (or unset TRM_NO_REBUILD).")
        return ENGINE
    r = subprocess.run(BUILD, cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"engine build failed, refusing to test an old binary:\n{r.stderr[-2000:]}")
    why = stale_reason()
    if why:
        sys.exit(f"engine binary is stale after a successful build: {why}.")
    return ENGINE
