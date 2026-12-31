"""Isolate slow or broken pytest files in a serial, time-bounded diagnostic run.

The fast and full gates live in run_tier_gate.py. A timeout here identifies a
file for investigation, not proof of a hang. Use --timeout to rerun slow files.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SUITES = ("agent/tests", "tools/tests")


def inspect_file(path: Path, timeout: float) -> dict:
    with TemporaryDirectory(prefix="ma9-survey-") as work:
        env = dict(os.environ, PYTHONNOUSERSITE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                   OPENCV_FOR_THREADS_NUM="1", MA9_ACCOUNT_MEMO_PATH=str(Path(work) / "memo.json"),
                   PYTHONPATH=os.pathsep.join(str(ROOT / p) for p in (
                       ".", "agent", "agent/tests", "tools", "android/app/src/main/python")),
                   PYTHONIOENCODING="utf-8")
        cmd = [sys.executable, "-u", "-m", "pytest", "-p", "no:cacheprovider", "--tb=short",
               "--continue-on-collection-errors", "-v", str(path)]
        try:
            result = subprocess.run(cmd, env=env, cwd=ROOT, timeout=timeout,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except subprocess.TimeoutExpired as exc:
            output = (exc.stdout or b"").decode("utf8", errors="replace").splitlines()
            return dict(file=str(path), status="TIMEOUT_HANG", last=output[-1:] or ["collection"])
    output = result.stdout.decode("utf8", errors="replace").splitlines()
    cases = [line for line in output if line.startswith(("FAILED ", "SUBFAILED", "ERROR "))]
    if result.returncode == 0:
        return dict(file=str(path), status="PASS")
    failed = result.returncode == 1 and cases and not any(s.startswith("ERROR ") for s in cases)
    return dict(file=str(path), status="FAILED" if failed else "ERROR", cases=cases or output[-8:])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=20)
    parser.add_argument("files", nargs="*", type=Path)
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("timeout must be positive")
    files = args.files or [p.relative_to(ROOT) for d in SUITES for p in sorted((ROOT / d).glob("test_*.py"))]
    errors = 0
    for path in files:
        report = inspect_file(path, args.timeout)
        print(json.dumps(report, ensure_ascii=False), flush=True)
        errors += report["status"] != "PASS"
    return int(errors > 0 or not files)


if __name__ == "__main__":
    sys.exit(main())
