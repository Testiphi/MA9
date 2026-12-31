"""Real Android OCR regression evidence for v7 solo runs."""
from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock

import cv2
import numpy as np

from ma9_agent import daily_event_screen as screen
from ma9_agent.engine import gallery_navigation as gallery, hunt_sweep as sweep, ledger
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gateway import Effect, Verdict
from ma9_agent.engine.loot_flow import LootRound
from ma9_agent.engine.loot_host import LootHost
from ma9_agent.engine.loot_wallet import reconcile_loot_coins
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, read_roi_batch
from ma9_agent.engine.purse import Purse
from ma9_agent.engine.recovery import FaultError
from ma9_agent.engine.solo_finish import SoloFinish, record_result
from ma9_agent.viewport import action_layout, bind_capture, capture_canvas, to_height_720p
from test_v026_track2_risk_overlay import CATALOG, review, word
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
DEBUG = ROOT.parents[1]
QA = DEBUG / "v026_dual_qa_20261229"
LIVE = QA / "v7_v029_117_75b70f10/mumu"


class SoloLive(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ocr = ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr")))
        cls.host = NS(read_part=ocr, read_line=lambda f, r, *, model="": ocr(f, r, only_rec=True, model=model),
                      gateway=Mock(), clock=Mock())
        cls.catalog = DEFAULT_REGISTRY.catalog_for(("daily.loot", "daily.hunt", "daily.cups"), root=ROOT,
                                                   read_part=ocr, read_line=cls.host.read_line)
        cls.port = NS(host=cls.host, _vehicles=screen.catalog(ROOT))

    def read(self, name, page=None, seq=1):
        frame, _ = capture_canvas(cv2.imdecode(np.fromfile(LIVE / (name+".png"), np.uint8), 1))
        rows = read_roi_batch(self.ocr, frame, DEFAULT_ROI_PROVIDER.rois_for(page, frame)) if page else self.ocr(frame)
        return self.catalog.read(Observation(seq, float(seq), frame, tuple(rows)))

    def check_continue(self, seen):
        self.assertEqual((seen.page, seen.risk.level), ("receipt", Risk.CLEAR))
        self.assertEqual(set(seen.read.controls), {"继续"})
        self.assertEqual(review(seen, "继续", Effect.CONTINUE), Verdict.SENT)

    def test_every_receipt_frame_independently(self):
        for i in range(110, 160):
            with self.subTest(frame=i):
                seen = self.read(f"real_{i}")
                if "£" in seen.obs.text:
                    self.assertNotEqual(seen.risk.level, Risk.CLEAR)
                    self.assertNotEqual(review(seen, "继续", Effect.CONTINUE), Verdict.SENT)
                else:
                    self.check_continue(seen)

    def test_parallel_cards_wrapping_toast_overlay_and_amounts(self):
        obs = self.read("real_114").obs
        obs = replace(obs, rows=tuple(dict(r, text=r["text"].replace("£", "T")) for r in obs.rows))
        self.assertGreaterEqual(obs.text.count("图纸"), 2)
        h, w = obs.frame.shape[:2]
        title = next(r for r in obs.rows if "获得了这些奖励" in r["text"])
        x, y, width, height = title["box"]
        for cut in range(1, len(title["text"])):
            amount = ("38", "1000", "1,250")[cut % 3]
            cy = round((.10, .5, .9)[cut % 3]*h)
            frame = bind_capture(obs.frame.copy(), layout=action_layout(obs.frame), overlay=(0, cy-28, 56, cy+28))
            rows = []
            for row in obs.rows:
                if row is title:
                    rows.extend((dict(row, text=title["text"][:cut]),
                                 dict(row, text=title["text"][cut:], box=(x, y+height, width, height))))
                else:
                    rows.append(dict(row, text="x"+amount) if row["text"].lower() == "x2" else row)
            rows.extend((word("M9", 28, cy), word("已恢复1个燃料槽", w//2, h-40)))
            self.check_continue(self.catalog.read(replace(obs, rows=tuple(rows), frame=frame)))

    def test_conflicting_ink_not_erased(self):
        obs = self.read("real_114").obs
        seen = self.catalog.read(replace(obs, rows=tuple(dict(r, text=r["text"].replace("£", "T")) for r in obs.rows)))
        self.check_continue(seen)
        x, y = seen.read.controls["继续"].point
        for label in ("1,250", "¥6", "£20", "蓝币", "支付", "充值", "购买", "广告", "元"):
            extra = dict(word(label, x, y), confidence=.4)
            bad = self.catalog.read(replace(seen.obs, rows=(*seen.obs.rows, extra)))
            self.assertNotEqual(review(bad, "继续", Effect.CONTINUE), Verdict.SENT)

    def test_nine_purchase_frames(self):
        base = DEBUG / "review/y700-a/dual-0526"
        paths = [ROOT / "captures/BXR氮气特效广告.png", ROOT / "captures/每日超能礼包广告.png",
                 DEBUG / "mumu-v02-20261227/sprint1600/gallery/nissan-packs.png",
                 QA / "v5_v029_117_1c97276a/mumu/store_001.png",
                 *(base / name for name in ("pc-ad-daily.png", "pc-canvas-ad.png", "pc-ad-after-check.png",
                                            "pc-league-offer-b-0550.png", "pad-ad-stop-0530.png"))]
        for path in paths:
            with self.subTest(path=path.name):
                frame, _ = to_height_720p(cv2.imdecode(np.fromfile(path, np.uint8), 1))
                obs = Observation(1, 0., frame, tuple(self.ocr(frame)))
                for catalog in (CATALOG, self.catalog):
                    seen = catalog.read(obs)
                    self.assertGreaterEqual(seen.risk.level, Risk.OFFER)
                    self.assertLessEqual(set(seen.read.controls), {"X", "返回", "主页"})
                    self.assertNotEqual(review(seen, "继续", Effect.CONTINUE), Verdict.SENT)

    def test_trade_notice_and_tabs_wallet(self):
        events = map(json.loads, (LIVE/"real_journal.jsonl").read_text(encoding="utf-8-sig").splitlines())
        self.assertTrue(any(e["event"] == "loot_return_wallet" and not e["samples"] for e in events))
        for seq in (160, 161):
            seen = self.read(f"real_{seq}", "loot_hub", seq)
            self.assertIn("红币", seen.obs.text)
            self.assertNotIn("单人奖励", seen.read.controls)
            self.assertNotIn("选车", seen.read.controls)
            self.assertEqual((seen.facts["blue_tokens"], seen.facts["coins"]), (42296, 29591118))
            rows = tuple(r for r in seen.obs.rows if r["box"][1] < .73*seen.obs.frame.shape[0])
            hub = self.catalog.read(replace(seen.obs, rows=(*rows, word("已恢复1个燃料槽", 450, 650))))
            self.assertTrue(hub.facts["reward_tabs"])
            self.assertEqual((hub.facts["blue_tokens"], hub.facts["coins"]), (42296, 29591118))

    def test_bounded_recheck_and_start_scoped_income(self):
        offer = self.read("real_105")
        self.assertEqual(offer.page, "triple_offer")
        self.assertEqual(offer.facts["triple_coins"], 12600)
        hub = self.read("real_161", "loot_hub", 3)
        before = (42296, 29586918)
        for reread, amount, expected in ((True, None, 4200), (False, None, 4200), (False, 42295, None)):
            folder = TemporaryDirectory()
            self.addCleanup(folder.cleanup)
            purse, book = Purse(), ledger.StartLedger(Path(folder.name)/"starts.jsonl", lambda: 1.)
            permit = book.reserve("daily.loot", session=purse.session, before=before, price=0,
                                  zero_ticket_verified=True, solo_start_sent=True)
            book.arm(permit)
            book.advance(ledger.PRESSED)
            book.advance(ledger.FINISHED)
            with self.assertRaises(ledger.StartBlocked):
                book.reserve("daily.loot")
            gate = NS(purse=purse, ledger=book, tracker=NS(last=replace(hub, obs=replace(hub.obs, seq=1))))
            port = object.__new__(LootHost)
            port.host = NS(gateway=gate)
            memo = LootRound(port)
            record_result(memo.result, "triple_offer")(offer.facts, True)
            def look(**kwargs):
                page = hub if reread else replace(hub, obs=replace(hub.obs, complete=False))
                purse.watch(page)
                return page
            gate.look = Mock(side_effect=look)
            after = amount, None
            coins = reconcile_loot_coins(memo, before, after, None)
            self.assertEqual(gate.look.call_count, 1 if reread else 2)
            finish = SoloFinish("rewards", "00:36.338", "loot_hub", True, True, None, None, False)
            receipt = ledger.Receipt("daily.loot", purse.session, permit.entry.id, coins, after,
                                     ("0036338",), solo=finish)
            if amount is not None and amount < before[0]:
                with self.assertRaisesRegex(FaultError, "blue_tokens_dropped"):
                    book.settle(receipt)
                self.assertTrue(book.in_flight)
                self.assertFalse(book.income())
                continue
            entry = book.settle(receipt)
            self.assertEqual(entry.phase, ledger.BOOKED)
            self.assertEqual((entry.facts["coins"], entry.facts["coins_known"]), (expected, expected is not None))
            self.assertEqual(entry.facts["net"], 4200 if reread else None)

    def test_return_recheck_preserves_blue_fuse(self):
        hub = self.read("real_161", "loot_hub", 1)
        purse = Purse(blue_fuse=True)
        before = hub.facts["blue_tokens"] + 1, hub.facts["coins"]
        purse.check(before)
        entry = NS(job="daily.loot", certain=True, facts=dict(before=before, session=purse.session))
        gate = NS(purse=purse, ledger=NS(current=entry), tracker=NS(last=hub))
        port = object.__new__(LootHost)
        port.host = NS(gateway=gate)
        def look(**kwargs):
            seq = gate.look.call_count + 1
            page = replace(hub, obs=replace(hub.obs, seq=seq, at=float(seq)))
            purse.watch(page)
            return page
        gate.look = Mock(side_effect=look)
        with self.assertRaises(FaultError):
            port.confirm_loot_return((None, None), 4200)
        self.assertTrue(purse.blue_dropped)
        self.assertEqual(gate.look.call_count, 2)

    def test_anchored_sweep_and_overlap(self):
        def frames(*names):
            return [self.read(name, "daily_hunt_hub", seq) for seq, name in enumerate(names, 1)]
        for group in (("hunt_018", "hunt_019", "hunt_020"), ("hunt2_015", "hunt2_016")):
            seen = frames(*group)
            title = seen[0].facts["car_title"]
            self.host.gateway.look.side_effect = seen
            scan = sweep._Sweep(self.port, title)
            _, view = scan.settled()
            self.assertTrue(sweep._stable(view, sweep._read_view(self.port, title, seen[-1].obs)))
            self.assertIn(("blueprint", 1, 8), [(c.reward, c.done, c.total) for c in view.cards])
        for group in (("hunt2_016", "hunt2_017"), ("hunt3_008", "hunt3_009")):
            prior, current = frames(*group)
            layout = action_layout(prior.obs.frame)
            a, b = (sweep._strip_edges(z, sweep._read_view(self.port, title, z.obs), layout)
                    for z in (prior, current))
            self.assertFalse(b.left_edge)
            self.assertEqual(max(len(a.cards), len(b.cards)), 5)
            self.assertEqual(sweep._overlap(a, b, -1, layout), 4)
            self.assertEqual(sweep._overlap(b, a, 1, layout), 4)

    def test_same_art_different_cup(self):
        first, second = (self.read(f"ranking_{i:03}") for i in (38, 39))
        self.assertIn("A级杯", first.obs.text)
        self.assertIn("B级杯", second.obs.text)
        for next_page, expected in ((first, False), (second, True)):
            scan = gallery.GallerySweep(pending_art=gallery._preview_art(first.obs.frame))
            self.assertEqual(scan.confirm_preview(next_page), expected)
            self.assertIsNone(scan.pending_art)
