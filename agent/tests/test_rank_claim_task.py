"""Offline Android port replay for the zero-start daily ranking task."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from ma9_agent import daily_event_screen as screen
from ma9_agent.android_host import AndroidHostSession
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.rank_claim_gallery import read_rank_claim_gallery
from ma9_agent.engine.rank_claim_receipt import rank_claim_receipt
from ma9_agent.engine.rank_claim_rewards import RankPrize
from ma9_agent.mp_event_rewards import CREDIT_ART
from ma9_agent.viewport import capture_canvas
from ma9_agent.vision import load_template
from test_engine_rank_claim_hub import ROOT, ranking, row
from test_rank_claim_gallery import _gallery, _mark


IMAGES = screen.image_folder(ROOT)
CLAIM = {"event": "rank_rewards", "mode": "claim", "rounds": 0}


class Clock:
    now = 0.

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def receipt(width=1280, height=720, inset=0, *, coins=0, pack=None):
    frame, layout = capture_canvas(np.full((height, width, 3), 24, np.uint8), safe_inset_left=inset)
    def pos(x, y, anchor="center", v_anchor="center"):
        return layout.point_to_canvas((x, y), anchor, v_anchor=v_anchor)

    def stamp(art, x, y, anchor="center", v_anchor="center"):
        x, y = pos(x, y, anchor, v_anchor)
        h, w = art.shape[:2]
        frame[y:y+h, x:x+w] = art

    l, t = pos(1048, 620, "right", "bottom")
    r, b = pos(1268, 704, "right", "bottom")
    frame[t:b, l:r] = 242
    stamp(screen._template(IMAGES / "daily_loot", "prize"), 535, 23, v_anchor="top")
    stamp(screen._template(IMAGES / "daily_loot", "prize_next"), 1088, 635, "right", "bottom")
    tx = 258 if coins else 660 if pack else 640
    stamp(screen._template(IMAGES / "daily_events", "award_token"), tx-72, 304)
    rows = [row("恭喜！", *pos(628, 45, v_anchor="top")),
            row("你获得了这些奖励", *pos(641, 90, v_anchor="top"), 180),
            row("继续", *pos(1152, 661, "right", "bottom")),
            row("蓝币", *pos(tx+68, 243)), row("150", *pos(tx, 474))]
    if coins:
        art = load_template(IMAGES, *CREDIT_ART)
        stamp(art, 660-art.shape[1]//2, 304)
        rows.extend((row("金币", *pos(728, 243)), row(f"{coins:,}", *pos(660, 474), 91)))
    if pack:
        rows.extend((row(pack, *pos(326, 243), 78), row("×1", *pos(258, 474))))
    return Observation(1, 0., frame, tuple(rows))


def _funds(obs, *, paid=False):
    bank = ranking(empty=True)
    obs.frame[18:43, 648:673] = bank.frame[18:43, 648:673]
    rows = tuple(r for r in obs.rows if r["box"][1] > 45)
    return replace(obs, rows=(*rows, row("12,495+" if paid else "12,345+", 744, 29, 96, 24),
                              row("123,456+", 933, 31, 118, 24)))


class Replay:
    def __init__(self, unexpected=None):
        self.unexpected = unexpected
        self.start = _funds(_mark(_gallery(grade="A"), grade="A"))
        self.initial = _funds(_mark(_mark(_gallery(grade="B"), 285, selected=False, grade="A"), grade="B"))
        self.ready = ranking(empty=True, title="D级杯" if unexpected == "title" else "A级杯")
        self.prize = receipt()
        if unexpected == "ad":
            self.prize = replace(self.prize, rows=(*self.prize.rows, row("观看广告", 383, 655, score=.12)))
        self.paid = _funds(ranking(claimed=True, empty=True), paid=unexpected != "wallet")
        self.end = _funds(_gallery(grade="A"), paid=True)
        self.current = self.start
        self.actions = []

    def capture(self):
        return self.current.frame.copy()

    def ocr(self, _frame, roi, **_opts):
        x, y, w, h = roi
        return [r for r in self.current.rows if x <= r["box"][0]+r["box"][2]/2 < x+w
                and y <= r["box"][1]+r["box"][3]/2 < y+h]

    def tap(self, x, y, contact):
        self.actions.append((x, y, contact))
        if self.current is self.initial and (x, y) == (285, 572):
            self.current = self.start
        elif self.current is self.start and (x, y) == (640, 670):
            self.current = self.ready
        elif self.current is self.ready and (x, y) == (1096, 661):
            self.current = self.prize
            if self.unexpected == "uncertain_input":
                return False
        elif self.current is self.prize and (x, y) == (1152, 661):
            self.current = self.paid
        elif self.current is self.paid and (x, y) == (40, 30):
            self.current = self.end
        else:
            raise AssertionError("unexpected action")
        return True

    def swipe(self, x1, y1, x2, y2, ms, contact):
        self.actions.append(("swipe", x2 > x1, contact))
        return True

    def run(self, tmp, opts=None, task="daily_events"):
        with patch("ma9_agent.engine.rank_claim_task.make_host_clock", return_value=Clock()):
            session = AndroidHostSession(ROOT, tmp, capture_fn=self.capture, ocr_fn=self.ocr,
                                         tap_fn=self.tap, swipe_fn=self.swipe)
            return session.run_task(task, CLAIM if opts is None else opts)


class RankClaimTaskTests(unittest.TestCase):
    def test_real_recognizers_and_gateway_complete_only_verified_payout(self):
        with tempfile.TemporaryDirectory() as tmp:
            replay = Replay()
            result = replay.run(tmp)
            self.assertEqual((result.status, result.report.get("claimed")), ("completed", 1), result.to_dict())
            self.assertEqual([a[:2] for a in replay.actions if a[0] != "swipe"],
                             [(640, 670), (1096, 661), (1152, 661), (40, 30)])
            self.assertEqual(replay.actions[:2], [("swipe", True, 0)]*2)
            self.assertEqual((result.report["starts_sent"], result.report["rounds_settled"],
                              result.report["race_in_flight"]), (0, 0, False))
            self.assertFalse((Path(tmp) / "debug/engine/starts.jsonl").exists())

    def test_no_rank_claims_returns_zero_with_no_taps(self):
        with tempfile.TemporaryDirectory() as tmp:
            replay = Replay()
            replay.current = replay.end
            result = replay.run(tmp)
        self.assertEqual((result.status, result.report.get("claimed")), ("skipped", 0), result.to_dict())
        self.assertEqual(replay.actions, [("swipe", True, 0)]*2 + [("swipe", False, 0)]*2)

    def test_gold_without_ocr_is_not_reported_as_an_empty_gallery(self):
        with tempfile.TemporaryDirectory() as tmp:
            replay = Replay()
            replay.current = replace(replay.start, rows=tuple(r for r in replay.start.rows if r["text"] != "领取"))
            result = replay.run(tmp)
        self.assertEqual(result.status, "safety_stopped", result.to_dict())
        self.assertEqual(replay.actions, [("swipe", True, 0)]*2)

    def test_wrong_title_ad_and_wrong_deposit_never_dispatch_next_tap(self):
        for reason, taps in (("title", 1), ("ad", 2), ("wallet", 3), ("uncertain_input", 2)):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                replay = Replay(reason)
                result = replay.run(tmp)
                self.assertEqual((result.status, result.report.get("claimed")), ("safety_stopped", 0))
                self.assertEqual(len([a for a in replay.actions if a[0] != "swipe"]), taps, result.to_dict())

    def test_disallowed_requests_and_open_ledger_are_held_without_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            replay = Replay()
            for task, opts in (("daily_events", dict(CLAIM, rounds=False)),
                               ("daily_events", dict(CLAIM, ticket_refill={})),
                               ("daily_events", dict(CLAIM, max_conflict_reconnects="invalid")),
                               ("daily_events", dict(CLAIM, rounds=1)),
                               ("daily_loot", CLAIM), ("season_events", CLAIM)):
                result = replay.run(tmp, opts, task)
                self.assertEqual(result.status, "safety_stopped")
            ledger = Path(tmp) / "debug/engine/starts.jsonl"
            ledger.parent.mkdir(parents=True, exist_ok=True)
            raw = json.dumps(dict(id=1, job="daily.cup", phase="reserved", opened=0, updated=0))+"\n"
            ledger.write_bytes(raw.encode())
            self.assertEqual(replay.run(tmp).status, "safety_stopped")
            self.assertEqual(ledger.read_bytes(), raw.encode())
            self.assertEqual(replay.actions, [])

    def test_leftmost_gold_body_precedes_the_selected_gold_at_right(self):
        obs = _mark(_mark(_gallery(), 285, selected=False), 640)
        found = read_rank_claim_gallery(obs, root=ROOT, leftmost=True)
        self.assertIsNone(found.entry)
        self.assertEqual(found.preview.point, (285, 572))
        with tempfile.TemporaryDirectory() as tmp:
            replay = Replay()
            replay.current = replay.initial
            result = replay.run(tmp)
        self.assertEqual(result.status, "completed", result.to_dict())
        self.assertEqual(replay.actions[2:4], [(285, 572, 0), (640, 670, 0)])

    def test_receipt_exact_amount_and_single_visible_control(self):
        obs = receipt()
        prize = RankPrize(150, 0, None)
        self.assertIsNotNone(rank_claim_receipt(obs, images=IMAGES, prize=prize))
        self.assertIsNone(rank_claim_receipt(obs, images=IMAGES, prize=replace(prize, tokens=151)))
        other = replace(obs, rows=(*obs.rows, row("继续", 200, 651, score=.07)))
        self.assertIsNone(rank_claim_receipt(other, images=IMAGES, prize=prize))
        obs.frame[623:700, 160:338] = 242
        self.assertIsNone(rank_claim_receipt(obs, images=IMAGES, prize=prize))

    def test_token_and_coin_receipts_at_all_supported_proportions(self):
        for w, h, inset in ((1280, 720, 0), (1280, 800, 0), (1600, 720, 78)):
            for coins, pack in ((0, None), (132_000, None), (0, "寻车赛事包+")):
                with self.subTest(w=w, h=h, inset=inset, coins=coins, pack=pack):
                    obs = receipt(w, h, inset, coins=coins, pack=pack)
                    prize = RankPrize(150, coins, pack)
                    self.assertIsNotNone(rank_claim_receipt(obs, images=IMAGES, prize=prize))
                    self.assertIsNone(rank_claim_receipt(obs, images=IMAGES, prize=replace(prize, tokens=151)))


if __name__ == "__main__":
    cv2.setNumThreads(1)
    unittest.main()
