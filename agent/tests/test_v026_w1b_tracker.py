"""Offline regressions for static OCR evidence and Android task boundaries."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from ma9_agent.android_host import AndroidHostSession, _EngineProgressReporter
from ma9_agent.engine.evidence import Control, PageCatalog, PageRead, PageSpec, Risk, RiskReport
from ma9_agent.engine.gateway import Effect, Gateway, Observer, POLICIES, Verdict
from ma9_agent.engine.ledger import StartLedger


ROOT = Path(__file__).resolve().parents[2]


class Clock:
    now = 0.0

    def monotonic(self):
        return self.now


class StaticEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.frame = np.zeros((720, 1280, 3), np.uint8)
        read = PageRead(controls={"open": Control("进入", (500, 300)), "buy": Control("购买", (800, 300))})
        catalog = PageCatalog([PageSpec("activity", lambda obs: read)], visual=lambda frame: False)
        self.reads, self.taps, self.events = [], [], []
        self.observer = Observer(lambda: self.frame, self.recognize, catalog, self.clock, lambda: False)
        self.gateway = Gateway(
            self.observer, lambda x, y: self.taps.append((x, y)) or True, StartLedger(None, self.clock.monotonic),
            journal=lambda event, **fields: self.events.append((event, fields)),
        )

    def recognize(self, frame):
        self.reads.append(self.clock.now)
        return [{"text": "进入", "confidence": .99, "box": [475, 285, 50, 30]}]

    def test_60_static_frames_at_8ms_send_as_soon_as_span_is_met(self):
        policy = replace(POLICIES[Effect.OPEN], frames=2, span=.25)
        with patch.dict(POLICIES, {Effect.OPEN: policy}):
            for index in range(60):
                self.clock.now = index * .008
                obs = self.gateway.look().obs
                self.assertEqual(obs.ocr_reused, index != 0)
                self.assertEqual(obs.reused_from, 1 if index else None)
                result = self.gateway.review("open", Effect.OPEN)
                if self.clock.now < policy.span:
                    self.assertEqual((result.verdict, result.reason), (Verdict.HOLD, "unstable"))
                else:
                    self.assertEqual(result.verdict, Verdict.SENT, obs.seq)
            frames = self.gateway.tracker.agreeing(lambda s: s.read.controls["open"])
            self.assertEqual([s.obs.seq for s in frames], [*range(60, 13, -1), 1])
            self.assertEqual(self.gateway.press("open", Effect.OPEN).verdict, Verdict.SENT)
        self.assertEqual(self.taps, [(500, 300)])
        self.assertEqual(self.reads, [0])

    def test_reuse_expires_two_seconds_from_real_read(self):
        for at, seed in [(0, None), (1, 1), (1.999, 1), (2, None), (3.99, 4), (4.01, None)]:
            self.clock.now = at
            obs = self.observer.look().obs
            self.assertEqual((obs.ocr_reused, obs.reused_from), (seed is not None, seed))
        self.assertEqual(self.reads, [0, 2, 4.01])
        self.assertEqual(self.observer.ocr_skips, 3)

    def test_recycled_buffer_forced_reads_and_input_break_reuse(self):
        self.gateway.look()
        self.frame[100, 100] = 1
        self.assertFalse(self.gateway.look().obs.ocr_reused)
        self.assertFalse(self.gateway.look(force_ocr=True).obs.ocr_reused)
        self.assertFalse(self.gateway.look(force_full=True).obs.ocr_reused)
        self.gateway.foreign_input()
        self.assertFalse(self.gateway.look().obs.ocr_reused)
        self.assertEqual(len(self.reads), 5)

    def test_journal_reasons_are_normalized(self):
        self.gateway.look()
        self.assertEqual(self.gateway.review("missing", Effect.OPEN).reason, "no_control:missing")
        self.assertEqual(self.gateway.press("missing", Effect.OPEN).reason, "no_control")
        self.gateway.press("buy", Effect.OPEN)
        with patch("ma9_agent.engine.gateway.navigation_risk", return_value=RiskReport(Risk.OFFER, ("购买",))):
            self.gateway.press("open", Effect.OPEN)
        with patch.dict(POLICIES, {Effect.OPEN: replace(POLICIES[Effect.OPEN], span=.25)}):
            self.gateway.press("open", Effect.OPEN)
        self.clock.now = 6
        self.gateway.press("open", Effect.OPEN)
        reasons = [(event, fields["reason"]) for event, fields in self.events if event in ("hold", "veto")]
        self.assertEqual(reasons, [("hold", "no_control"), ("veto", "spending_label"), ("hold", "risk_veto"),
                                   ("hold", "unstable"), ("hold", "gap")])
        self.assertEqual(self.taps, [])


class AndroidTaskBoundaryTests(unittest.TestCase):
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

    def test_hub_and_choose_progress_follow_state_entry(self):
        messages = []
        report = _EngineProgressReporter(messages.append)
        report("state", name="hub")
        report("press", control="选车")
        self.assertEqual(messages, ["[每日赛事] 已进入活动主页，准备选车…"])
        report("state_enter", state="choose")
        self.assertEqual(messages[-1], "[每日赛事] 进入车库选车…")
