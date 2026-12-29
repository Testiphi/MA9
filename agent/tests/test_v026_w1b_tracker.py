"""Offline regressions for tracker history and Android task boundaries."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from ma9_agent.android_host import AndroidHostSession, _EngineProgressReporter
from ma9_agent.engine.evidence import Control, Observation, PageRead, Sighting, Tracker


ROOT = Path(__file__).resolve().parents[2]


class TrackerTests(unittest.TestCase):
    def history(self, *, reuse):
        tracker = Tracker()
        read = PageRead(controls={"open": Control("进入", (500, 300))})
        for seq in range(1, 61):
            reused = reuse and seq > 1
            obs = Observation(seq, (seq - 1) * .008, ocr_reused=reused, reused_from=1 if reused else None)
            tracker.push(Sighting(obs, "activity", read))
        self.assertEqual(tracker.streak, 60)
        return tracker.agreeing(lambda seen: seen.read.controls["open"])

    def test_60_frames_at_8ms_keep_real_ocr_anchor(self):
        frames = self.history(reuse=True)
        self.assertEqual([s.obs.seq for s in frames], [*range(60, 13, -1), 1])
        self.assertFalse(frames[-1].obs.ocr_reused)
        self.assertAlmostEqual(frames[0].obs.at - frames[-1].obs.at, 59 * .008)

    def test_fresh_ocr_rolls_forward_over_latest_48_frames(self):
        frames = self.history(reuse=False)
        self.assertEqual([s.obs.seq for s in frames], list(range(60, 12, -1)))


class AndroidTaskBoundaryTests(unittest.TestCase):
    def test_each_task_advances_action_epoch_before_execution(self):
        with TemporaryDirectory() as tmp:
            session = AndroidHostSession(ROOT, tmp)
            initial = session.port.action_epoch
            with patch.object(session, "_execute_task", side_effect=lambda *args: session.port.action_epoch):
                self.assertEqual(session.run_task("daily_events"), initial + 1)
                self.assertEqual(session.run_task("daily_loot"), initial + 2)

    def test_leftover_ticket_refill_dismissed_on_loot_entry_after_cup_skip(self):
        # Keep the same panel on screen after the cup task runs out of tickets.
        frame = np.zeros((720, 1280, 3), np.uint8)
        frame[155:206, 1043:1094] = (90, 20, 235)
        cv2.drawMarker(frame, (1068, 180), (255, 255, 255), cv2.MARKER_TILTED_CROSS, 24, 3)
        taps, epochs = [], []

        def recognize(image, roi, **options):
            epochs.append(session.port.action_epoch)
            return [{"text": "补充票券", "confidence": .99, "box": [420, 160, 160, 40]}]

        with TemporaryDirectory() as tmp:
            session = AndroidHostSession(
                ROOT, tmp, capture_fn=frame.copy, ocr_fn=recognize,
                tap_fn=lambda x, y, contact: taps.append((x, y)) or True,
                stop_fn=lambda: len(taps) >= 2 or len(epochs) > 8, sleep_fn=lambda dt: None,
            )
            prior = session.run_task("daily_events", {"event": "D", "mode": "preview", "use_state_engine": True})
            self.assertEqual(prior.status, "skipped", prior.summary)
            self.assertEqual(taps, [(1068, 180)])
            prior_epoch = session.port.action_epoch
            epochs.clear()
            loot = session.run_task("daily_loot", {"mode": "select", "use_state_engine": True})
            self.assertEqual(loot.status, "stopped", loot.summary)  # Stop immediately after the second X.
            self.assertEqual(taps, [(1068, 180), (1068, 180)])
            self.assertGreater(epochs[0], prior_epoch)
            journal = Path(tmp) / "debug/engine/journal.jsonl"
            events = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
        start = next(i for i, e in enumerate(events) if e["event"] == "job" and e["name"] == "daily.loot")
        loot_events = events[start:]
        self.assertEqual([(e["control"], e["effect"]) for e in loot_events if e["event"] == "press"],
                         [("X", "dismiss")])
        self.assertNotIn("tickets_empty", [e["name"] for e in loot_events if e["event"] == "state"])


class ProgressTests(unittest.TestCase):
    def test_hub_and_choose_progress_follow_state_entry(self):
        messages = []
        report = _EngineProgressReporter(messages.append)
        report("state", name="hub")
        report("state_enter", state="choose")
        self.assertEqual(messages, ["[每日赛事] 已进入活动主页，准备选车…", "[每日赛事] 进入车库选车…"])

    def test_press_and_state_share_choose_deduplication(self):
        messages = []
        report = _EngineProgressReporter(messages.append, clock=lambda: 0.)
        report("press", control="选车")
        report("state_enter", state="hub")
        report("state", name="choose")
        self.assertEqual(messages, ["[每日赛事] 进入车库选车…", "[每日赛事] 已进入活动主页，准备选车…"])
