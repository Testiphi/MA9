"""MuMu replay with the same overlapping OCR atlas as the Android host."""
from dataclasses import replace
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock

import cv2
import numpy as np

from ma9_agent import daily_event_screen as screen
from ma9_agent.engine import hunt_sweep as sweep
from ma9_agent.engine.chart import Fail, Finish
from ma9_agent.engine.cups_rotation import CupsRotation, cup_preview
from ma9_agent.engine.daily_event_flow import CupsRound, at_cups_hub
from ma9_agent.engine.daily_event_pages import match_gallery_daily_entry
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gateway import Effect, Verdict
from ma9_agent.engine.hunt_efficiency import HuntEfficiency
from ma9_agent.engine.hunt_objectives import _description
from ma9_agent.engine.hunt_objectives_geometry import Panel
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.observer import Observer
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, read_roi_batch
from ma9_agent.viewport import action_layout, bind_capture, capture_canvas
from test_v026_track2_risk_overlay import review, word
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
QA = ROOT.parents[1] / "v026_dual_qa_20261229"
SAMPLES = QA / "v5_v029_117_1c97276a/mumu/repro_samples"


class LiveEvents(TestCase):
    @classmethod
    def setUpClass(cls):
        ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr")))
        cls.host = NS(read_line=lambda f, r, *, model="": ocr(f, r, only_rec=True, model=model),
                      read_part=ocr, gateway=Mock(), clock=Mock())
        cls.port = NS(host=cls.host, _vehicles=screen.catalog(ROOT))
        cls.hunt, cls.cups = [DEFAULT_REGISTRY.catalog_for((mode,), root=ROOT, read_line=cls.host.read_line,
                             read_part=ocr) for mode in ("daily.hunt", "daily.cups")]
        cls.hubs = [cls.read(next(SAMPLES.glob("*/tail1600_%03d.png" % i))) for i in (19, 23)]

    @classmethod
    def read(cls, path, seq=1, page=None):
        raw = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        frame, _ = capture_canvas(raw)
        ocr = cls.host.read_part
        rows = read_roi_batch(ocr, frame, DEFAULT_ROI_PROVIDER.rois_for(page, frame)) if page else ocr(frame)
        return Observation(seq, float(seq), frame, tuple(rows))

    def test_hunt_atlas_forward_and_return(self):
        log = SAMPLES / "tail1570_event/journal.jsonl"
        events = [json.loads(line) for line in log.read_text(encoding="utf-8-sig").splitlines()]
        self.assertTrue(any(e.get("reason") == "uncertain_overlap" and e["drags"] == 5 for e in events))
        frames = [self.hunt.read(self.read(next(SAMPLES.glob("*/tail1570_%03d.png" % i)), i, "daily_hunt_hub"))
                  for i in range(39, 47)]
        title = frames[0].facts["car_title"]
        self.host.gateway.look.side_effect = frames
        scan = sweep._Sweep(self.port, title)
        windows = [scan.settled()[1] for _ in range(4)]
        self.assertTrue(sweep._stable(windows[2], windows.pop()))
        self.assertTrue(windows[-1].right_edge)
        self.assertTrue(any(c.repeat for c in windows[-1].cards))
        self.assertTrue(all(c.amount is None for c in windows[-1].cards))
        # These tail captures start two cards into the strip. Use the previous real
        # left edge and project the unsampled intermediate window by one card pitch.
        left = self.hunt.read(self.read(QA / "v4_mumu_9064a738/repro_samples/hunt_unstable_strip/hunt_end.png"))
        start = sweep._strip_edges(left, sweep._read_view(self.port, title, left.obs), scan.layout)
        self.assertTrue(start.left_edge)
        mid = tuple(replace(c, box=slot.box, cx=slot.cx)
                    for c, slot in zip((*start.cards[1:], windows[0].cards[2]), windows[0].cards))
        windows = [start, replace(start, cards=mid, left_edge=False), *windows]
        # Without the retired prose amounts the four green packs all have
        # the same identity. Both a 191px and a 482px scroll fit the middle
        # view. Reject that ambiguity in both directions, then compare the
        # outer views directly (only the 381px shift fits the travel bound).
        middle = windows.pop(-2)
        for before, after, direction in ((windows[-2], middle, 1), (middle, windows[-2], -1)):
            with self.assertRaisesRegex(sweep._Incomplete, "uncertain_overlap"):
                sweep._overlap(before, after, direction, scan.layout)

        def traverse(direction):
            prior, *rest = windows[::direction]
            cards = list(prior.cards[::direction])
            for current in rest:
                count = sweep._overlap(prior, current, direction, scan.layout)
                cards.extend(current.cards[::direction][count:])
                prior = current
            return cards[::direction]
        board = traverse(1)
        self.assertEqual(sweep._keys(board), sweep._keys(traverse(-1)))
        self.assertEqual(len(board), 8)
        self.assertFalse(HuntEfficiency().plan(board, complete=True).stop)

    def test_real_repeated_suffix_is_not_truncated(self):
        panel = Panel(0, 0, 270, 315)
        for amount in (4, 44, 144):
            label = f"累计旋转360度：{amount}"
            line = word(label, 130, 268, 126, 19)
            rows = [line, word("4", 192, 268, 18, 12)]
            card = _description(None, rows, panel, (), lambda f, roi: [line])
            self.assertIsNone(card.amount)
            self.assertIsNone(card.total)

    def test_gallery_does_not_follow_a_neighbour_or_a_false_timer(self):
        directory = screen.image_folder(ROOT) / "daily_events"
        for i in (*range(26, 32), 66):
            obs = self.read(next(SAMPLES.glob("*/q1600_%03d.png" % i)))
            seen = self.cups.read(obs)
            self.assertIsNone(match_gallery_daily_entry(obs, cup_grade="C"))
            if seen.page == "daily_gallery":
                self.assertIsNone(cup_preview(obs.frame, directory, "C", [], True, obs.rows))
            if i == 66:
                entry = match_gallery_daily_entry(obs, cup_grade="D")
                self.assertEqual(entry.label, "进入")
                self.assertIsNone(match_gallery_daily_entry(obs, cup_grade="cups", exclude_grades={"D"}))
            else:
                self.assertIsNone(match_gallery_daily_entry(obs, cup_grade="cups"))
                if seen.page == "daily_gallery":
                    self.assertIsNone(CupsRotation().preview_tile(obs.frame, directory, [], allow_slots=True, rows=obs.rows))

    def check_cup(self, seen):
        self.assertEqual((seen.page, seen.risk.level), ("daily_cups_hub", Risk.CLEAR))
        self.assertEqual((seen.facts["grade"], seen.facts["ticket_cost"]), ("C", 1))
        self.assertEqual([(g.done, g.total, g.tokens) for g in seen.facts["goals"]],
                         [(0, 1, 155), (0, 2, 75), (0, 2, 60)])
        run = NS(memo=CupsRound(self.port, preview=True, target_grade="C"), purse=Mock(), inputs=0)
        action = at_cups_hub(run, seen)
        self.assertEqual((action.control, action.effect), ("选车", Effect.OPEN))
        self.assertEqual(review(seen, action.control, action.effect), Verdict.SENT)
        self.assertEqual(len(set(run.memo.pending_cars)), 3)
        for price in (2, 3, "35蓝币"):
            changed = replace(seen.read, facts=dict(seen.facts, ticket_cost=price))
            self.assertIsInstance(at_cups_hub(run, replace(seen, read=changed)), Fail)
        empty = replace(seen.read, facts=dict(seen.facts, tickets=0))
        self.assertIsInstance(at_cups_hub(run, replace(seen, read=empty)), Finish)

    def test_cups_full_and_android_roi(self):
        for obs in self.hubs:
            self.check_cup(self.cups.read(obs))
            # The atlas can truncate the passive pass note at "购买". Require
            # the observer's normal full-frame safety check before allowing Open.
            observer = Observer(lambda: obs.frame, self.host.read_part, self.cups, time, lambda: False,
                                batch_roi=lambda f, areas: read_roi_batch(self.host.read_part, f, areas),
                                roi_provider=DEFAULT_ROI_PROVIDER)
            observer.hint_page("daily_cups_hub")
            self.check_cup(observer.look())
            self.assertGreater(observer.full_ocr_calls + observer.roi_ocr_calls, 0)

    def test_wrapped_rules_wallet_overlay_toast_and_purchases(self):
        obs = self.hubs[0]
        layout = action_layout(obs.frame)
        h, w = obs.frame.shape[:2]
        for pos, number, cut in ((.13, "12345", 6), (.51, "123,456", 10), (.86, "12,345,678", 17)):
            with self.subTest(pos=pos):
                parts = [r for r in obs.rows if any(t in r["text"] for t in ("PORSCHE", "PANAMERA"))]
                caption = "".join(r["text"] for r in parts)
                rows = [dict(r, text=number+"+") if r["text"].count(",") > 1 else r for r in obs.rows if r not in parts]
                y = round(h*pos)
                frame = bind_capture(obs.frame.copy(), layout=layout, overlay=(w-62, y-31, w, y+31))
                rows += [dict(parts[0], text=caption[:cut]), dict(parts[1], text=caption[cut:]),
                         word("M9", w-31, y), word("任务已完成", w//2, h-30)]
                self.check_cup(self.cups.read(replace(obs, frame=frame, rows=tuple(rows))))
        for text in ("购买", "充值", "35蓝币", "￥6"):
            x, y = self.cups.read(obs).read.controls["选车"].point
            bad = self.cups.read(replace(obs, rows=obs.rows+(word(text, x, y),)))
            self.assertNotEqual(review(bad, "选车", Effect.OPEN), Verdict.SENT)
