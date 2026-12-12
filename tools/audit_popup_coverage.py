"""Run offline popup tests and report actual classifier returns, not device acceptance."""

from __future__ import annotations

from collections import defaultdict
from contextlib import ExitStack, chdir, redirect_stdout
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SUITES = ("test_common_popups", "test_mp_reliability", "test_mp_runtime",
          "test_gauntlet_daily_fsm", "test_gauntlet_runtime_hooks",
          "test_popup_tool", "test_td_race_adapter")


def main():
    hits = defaultdict(set)
    current = None

    class TraceResult(unittest.TextTestResult):
        def startTest(self, test):
            nonlocal current
            current = test.id()
            super().startTest(test)

        def stopTest(self, test):
            nonlocal current
            current = None
            super().stopTest(test)

    with TemporaryDirectory(prefix="ma9-popup-") as tmp, chdir(tmp), ExitStack() as stack:
        paths = [str(ROOT / "agent"), str(ROOT), str(ROOT / "agent/tests")]
        stack.enter_context(patch.object(sys, "path", paths + sys.path))
        from ma9_agent import common_popups

        classify = common_popups.classify_common_popup

        def trace(*args, **kwargs):
            result = classify(*args, **kwargs)
            if result and current:
                caller = sys._getframe(1).f_code.co_name
                hits[result.kind.value].add((current, caller, result.action.value, result.reason))
            return result

        # Some modules import the function directly during package initialization.
        for name, mod in list(sys.modules.items()):
            if name.startswith("ma9_agent") and getattr(mod, "classify_common_popup", None) is classify:
                stack.enter_context(patch.object(mod, "classify_common_popup", trace))
        with redirect_stdout(sys.stderr):
            suite = unittest.defaultTestLoader.loadTestsFromNames(SUITES)
            result = unittest.TextTestRunner(resultclass=TraceResult).run(suite)
        cases = {kind.value: sorted(hits[kind.value]) for kind in common_popups.CommonPopupKind}
        missing = [kind for kind, rows in cases.items() if not rows]
        report = dict(tests=result.testsRun, passed=result.wasSuccessful(), missing=missing,
                      columns=["test", "caller", "classifier_action", "reason"], cases=cases)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return int(bool(missing) or not result.wasSuccessful())


if __name__ == "__main__":
    raise SystemExit(main())
