#!/usr/bin/env python3
"""Prove the oracle scripts cannot pass on a stale engine binary.

    .venv/bin/python -m unittest tests/oracle/test_engine_freshness.py

Both tests change a file under core/data and restore it afterwards.
  * test_changed_data_is_caught_without_manual_rebuild: corrupts the XLON calendar,
    then runs official_lse.py with no manual build. The script must rebuild the
    engine itself and report the difference (exit code 1).
  * test_stale_binary_is_refused_when_rebuild_is_off: with TRM_NO_REBUILD=1 a data
    file newer than the binary must stop the script with a clear error.
"""
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import engine_bin  # noqa: E402

ROOT = engine_bin.ROOT
DATA = ROOT / "core" / "data" / "calendars" / "exchanges" / "XLON.json"
SCRIPT = HERE / "official_lse.py"


def run_script(extra_env=None):
    env = dict(os.environ, **(extra_env or {}))
    return subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, env=env, cwd=ROOT)


class Freshness(unittest.TestCase):
    def setUp(self):
        self.orig = DATA.read_bytes()
        self.addCleanup(self.restore)
        engine_bin.ensure_engine()  # start from a fresh binary

    def restore(self):
        DATA.write_bytes(self.orig)
        engine_bin.ensure_engine()  # leave a fresh binary built from the restored data

    def test_changed_data_is_caught_without_manual_rebuild(self):
        base = run_script()
        self.assertEqual(base.returncode, 0, base.stdout + base.stderr)
        d = json.loads(self.orig)
        d["closed"] = [c for c in d["closed"] if c[0] != 20260831]  # drop the 2026 summer bank holiday
        DATA.write_text(json.dumps(d, separators=(",", ":"), ensure_ascii=False, sort_keys=True) + "\n")
        # No manual cargo build here: the script has to rebuild before it compares.
        r = run_script()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("2026-08-31", r.stdout)

    def test_stale_binary_is_refused_when_rebuild_is_off(self):
        future = time.time() + 5
        os.utime(DATA, (future, future))  # data now newer than the binary, content unchanged
        r = run_script({"TRM_NO_REBUILD": "1"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("stale engine binary", r.stdout + r.stderr)
        self.assertIn("XLON.json", r.stdout + r.stderr)

    def test_fresh_binary_is_accepted_when_rebuild_is_off(self):
        self.assertEqual(run_script({"TRM_NO_REBUILD": "1"}).returncode, 0)


if __name__ == "__main__":
    unittest.main()
