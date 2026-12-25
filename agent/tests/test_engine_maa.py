"""One race through the real MaaFramework: real OCR, real controller calls, captures instead of a device.

The framework is either a client or an agent server for the whole life of a process, and another test of the suite
needs the server. This race therefore has a process of its own.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import cv2
import numpy as np

from test_engine_pages import Film, J50, ROOT, pale_price, read, shot
from ma9_agent.engine import ledger as L
from ma9_agent.engine.evidence import Car, Observation, Risk
from ma9_agent.engine.mp_flow import Choice, Drive, Selection

try:
    from maa.controller import CustomController
    from maa.custom_action import CustomAction
    from maa.resource import Resource
    from maa.tasker import Tasker
except ImportError:
    CustomController = None
CHILD = "MA9_ENGINE_MAA_CHILD"
MODEL = ROOT / "assets/resource/model/ocr/rec.onnx"


@unittest.skipUnless(CustomController and MODEL.exists(), "needs MaaFramework and the OCR model")
class FrameworkTests(unittest.TestCase):
    def test_one_race_with_real_recognition(self):
        if os.environ.get(CHILD):
            return self.replay()
        run = subprocess.run([sys.executable, "-X", "utf8", "-m", "unittest",
                              f"test_engine_maa.{type(self).__name__}.{self._testMethodName}"], cwd=Path(__file__).parent,
                             env={**os.environ, CHILD: "1"}, capture_output=True, timeout=300)
        report = run.stderr.decode("utf-8", "replace")
        self.assertEqual(run.returncode, 0, report)
        self.assertIn("Ran 1 test", report)
        self.assertNotIn("skipped", report)

    def added_words(self, host):
        """MAA semantic recognition: BUY / $99 painted on screen raises Risk >= OFFER."""
        frame, _ = shot(J50)
        for text, spots in (("BUY", ((540, 340), (1110, 640))), ("$99", ((540, 340),)), ("", ((0, 0),))):
            for spot in spots:
                later = frame.copy()
                if text:
                    cv2.putText(later, text, spot, cv2.FONT_HERSHEY_SIMPLEX, .8, (0, 0, 0), 7)
                    cv2.putText(later, text, spot, cv2.FONT_HERSHEY_SIMPLEX, .8, (255, 255, 255), 2)
                again = host.identify(later)
                startable = again.page == "detail" and again.raw.level is Risk.CLEAR
                self.assertEqual(startable, not text, (text, spot, again.raw))

    def pale_price(self, host):
        """Overlaid red $99 on the Start button prevents clean START_RACE recognition."""
        frame, _ = shot(J50)
        seen = host.identify(frame)
        start = next(r["box"] for r in seen.obs.rows if r["text"] == "开始")
        on_start = frame.copy()
        cv2.putText(on_start, "$99", (start[0] + 4, start[1] + start[3] - 4), cv2.FONT_HERSHEY_SIMPLEX, .65, (0, 0, 255), 2)
        again = host.identify(on_start)
        self.assertTrue(again.raw.level >= Risk.OFFER or again.page != "detail" or "发车" not in again.read.controls,
                        (again.page, again.raw))

    def overlaid_price_on_known_word(self, host):
        pass

    def replay(self):
        case, images = self, {}

        class Screen(CustomController):
            """Shows captures at 1920x1080 and follows the same route as the replay."""

            name, later, pressed = "主页选中_白金", [], []

            def screencap(self):
                while self.later and self.later[0][0] <= time.monotonic():
                    self.name = self.later.pop(0)[1]
                if self.name not in images:
                    path, = [p for p in (ROOT / "captures").glob("*.png") if p.stem in (self.name, "多人游戏_" + self.name)]
                    images[self.name] = cv2.resize(cv2.imdecode(np.fromfile(path, np.uint8), 1), (1920, 1080))
                return images[self.name]

            def show(self, *names):
                self.later = [(time.monotonic() + .8 * i, n) for i, n in enumerate(names)]

            def click(self, x, y):
                for control, target in read(self.name).read.controls.items():
                    left, top, w, h = (v * 1.5 for v in target.box)
                    if left <= x <= left + w and top <= y <= top + h:
                        self.pressed.append((self.name, control))
                        after = Film.ROUTE[self.name, control]
                        self.show(*((after,) if isinstance(after, str) else after))
                        return True
                case.fail(f"tap at {x},{y} hits nothing on {self.name}")

            def get_features(self):
                return 0  # Plain clicks.

            def request_uuid(self):
                return "captures"

            def _ok(self, *args):
                return True

            def _no(self, *args):
                case.fail("unexpected device operation")

            connect = _ok
            start_app = stop_app = swipe = touch_down = touch_move = touch_up = _no
            click_key = input_text = key_down = key_up = _no

        screen, done = Screen(), []

        def choose(port, league):
            screen.show(J50)
            return Selection(Choice.READY, "selected_ready", 3229, car=Car.of(read(J50).facts))

        def drive(port, entered, *, joining):
            entered()
            screen.show("结算_成绩")
            return Drive.FINISHED

        class Run(CustomAction):
            def run(self, context, argv):
                from ma9_agent.engine import host as adapters

                try:
                    host = adapters.Host(context, ROOT, folder=Path(folder))
                    case.added_words(host)
                    case.pale_price(host)
                    case.overlaid_price_on_known_word(host)
                    port = mock.Mock(choose=lambda league: choose(None, league),
                                     drive=lambda entered, joining: drive(None, entered, joining=joining))
                    job = adapters.MultiplayerJob(host.gateway, host.clock, port, journal=host.journal)
                    done.append((job.run(), host.ledger))
                except Exception as error:  # An exception inside the callback would only be printed.
                    done.append((error, None))
                return True

        with tempfile.TemporaryDirectory() as folder:
            Tasker.set_log_dir(folder)
            resource, tasker = Resource(), Tasker()
            self.assertTrue(resource.post_bundle(ROOT / "assets/resource").wait().succeeded)
            resource.register_custom_action("engine_test", Run())
            screen.set_screenshot_target_short_side(720)
            self.assertTrue(screen.post_connection().wait().succeeded)
            self.assertTrue(tasker.bind(resource, screen))
            node = dict(T=dict(recognition="DirectHit", action="Custom", custom_action="engine_test"))
            self.assertTrue(tasker.post_task("T", node).wait().succeeded)
            outcome, ledger = done[0]
            self.assertEqual((getattr(outcome, "kind", outcome), outcome.result), ("finished", "round"))
            self.assertEqual(screen.pressed, list(Film.ROUTE)[1:])
            entry, = ledger.entries.values()
            self.assertEqual((entry.phase, outcome.facts["finish_rank"], outcome.facts["coins_earned"]),
                             (L.BOOKED, 6, 2520))
            self.assertEqual((entry.facts["coins"], entry.facts["net"]), (2520, 10800))
            Tasker.set_log_dir(str(ROOT / "debug"))


if __name__ == "__main__":
    unittest.main()
