"""Default-off pass-only refills. Synthetic clean panels and unmodified ONNX veto captures."""
from dataclasses import replace
import os
from pathlib import Path
import site
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent.engine.daily_event_refill import RefillRequest, _pass_refill, perform_refill
from ma9_agent.engine.evidence import Observation, Risk, RiskReport
from ma9_agent.engine.fuel_fast_forward import handle_fuel_fast_forward
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.purse import Purse
from ma9_agent.engine.recovery import Fault, FaultError
from ma9_agent.event_refill import EventRefiller, TicketBudget, TicketHome
from ma9_agent.viewport import bind_capture, layout_of_frame, to_height_720p
from test_fuel_fast_forward_flow import _Fixture, WALLET
from tools.replay_android_ocr import AndroidReplayOcr
from test_fuel_fast_forward import fuel_panel
from test_event_ticket_panel import panel, row
from ma9_agent.fuel_fast_forward import read_fuel_fast_forward
from ma9_agent.event_ticket_panel import read_ticket_panel
from ma9_agent.engine import pass_free_refill as policy


def fuel(width=1280, height=802):
    frame, rows, reader = fuel_panel(width=width, height=height)
    x, y = width//2, height//2
    frame[y+94:y+168, x-327:x+19] = (100, 54, 25)
    rows.remove(next(r for r in rows if r["text"].startswith("跳过")))
    next(r for r in rows if r["text"] == "购买1燃油")["text"] = "燃油"
    return frame, rows, reader


def ticket(width=1280, height=720):
    frame, rows, reader = panel(width, height, left="免费", right=None, tickets="0/10")
    x, y = width//2-177, height//2+142
    frame[y-20:y+20, x-80:x+80] = (20, 248, 194)
    for offset in (-21, 3):
        frame[y-10:y+11, x+offset:x+offset+18] = (49, 30, 14)
    rows.remove(next(r for r in rows if r["text"] == "免费"))
    rows.append(row("免费", x, y, 55, 34))
    rows[0]["text"] = "每日免费补充"

    def line(roi):
        if roi[1] < height//2:
            return [dict(text=rows[0]["text"], box=roi, confidence=.99)]
        return reader(roi)
    return frame, rows, line


ROOT = Path(__file__).resolve().parents[2]
DEBUG = ROOT.parents[1]
CATALOG = DEFAULT_REGISTRY.catalog_for(("daily.loot", "daily.cups"), root=ROOT)
ON = dict(allow_pass_free_refill=True)
BALANCE = dict(blue_tokens=WALLET[0], coins=WALLET[1])


def offered(fn, sample):
    frame, rows, reader = sample
    result = fn(frame, rows, reader, **ON)
    return result and (result.left_point if fn is read_ticket_panel else result.right_point)


def add_wallet(frame, rows):
    from ma9_agent.mp_stats import top_bar_currency_rois

    areas = top_bar_currency_rois(frame)
    x, y, w, h = areas["blue_token_icon"]
    frame[y:y+h, x:x+w] = (210, 120, 40)
    for name, amount in zip(("blue_token_text", "coin_text"), WALLET):
        x, y, w, h = areas[name]
        rows.append(row(f"{amount:,}+", x+w//2, y+h//2, w-4))


class PassTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.purse = Purse()
        self.purse.check(WALLET)

    def test_default_off_and_no_upgrade_from_legacy(self):
        self.assertFalse(policy.PassFreeRefill().available())
        for flag in (None, 1, "true", False):
            self.assertFalse(policy.enabled(NS(options=dict(allow_pass_free_refill=flag))))
            self.assertFalse(policy.PassFreeRefill(flag).available("car"))
        for fn, build in ((read_fuel_fast_forward, fuel), (read_ticket_panel, ticket)):
            self.assertIsNone(fn(*build()))
        legacy = fuel_panel()
        self.assertEqual(read_fuel_fast_forward(*legacy).right, "free")
        self.assertFalse(offered(read_fuel_fast_forward, legacy))
        legacy = panel(left="免费补充1", right="ad")
        self.assertEqual(read_ticket_panel(*legacy).left, "free_full")
        self.assertFalse(offered(read_ticket_panel, legacy))

    def test_variant_matrices(self):
        for fn, build in ((read_fuel_fast_forward, fuel), (read_ticket_panel, ticket)):
            for w, h in ((1280, 720), (1280, 802), (1570, 720), (1600, 720)):
                for y in (h//9, h//2, h*8//9):
                    frame, rows, read = build(w, h)
                    frame = bind_capture(frame, layout=layout_of_frame(frame), overlay=(4, y-16, 36, y+16))
                    cv2.circle(frame, (20, y), 16, (172, 90, 210), -1)
                    rows += [row("M9", 20, y, 28), row("设置已保存", w//2, h-32)]
                    point = offered(fn, (frame, rows, read))
                    self.assertTrue(point, (fn, w, h, y))
                    seen = CATALOG.read(Observation(1, 0., frame, tuple(rows)))
                    self.assertTrue(policy.pure_button(frame, rows, point, seen=seen, **ON))
                    blocked = replace(seen, risk=RiskReport(Risk.ASK))
                    self.assertFalse(policy.pure_button(frame, rows, point, seen=blocked, **ON))
                    with patch.object(policy, "navigation_risk", return_value=RiskReport(Risk.DIALOG)):
                        self.assertFalse(policy.pure_button(frame, rows, point, seen=seen, **ON))

    def test_all_price_and_ad_splits_even_weak_or_on_adjacent_card(self):
        for fn, build in ((read_fuel_fast_forward, fuel), (read_ticket_panel, ticket)):
            frame, rows, read = build()
            x, y = offered(fn, (frame, rows, read))
            other = frame.shape[1]-x
            for text in ("广告", "看广告免费", "观看", "视频", "AD", "WATCH AD", "38蓝币", "1,280", "128888",
                         "购买", "￥6.00", "代币", "充值", "付费", "播放", "USD", "▶"):
                for cut in range(1, len(text)+1):
                    bad = rows+[row(text[:cut], other, y, score=.1)]
                    if cut < len(text):
                        bad.append(row(text[cut:], other, y+22, score=.1))
                    self.assertFalse(offered(fn, (frame, bad, read)), (text, cut))
            self.assertFalse(offered(fn, (frame, rows+[dict(text="1,280", confidence=.1)], read)))
            for token in ("免", "费", "免费38", "看视频免费", "免费"):
                bad = [dict(r, text=token, confidence=.85) if r["text"] == "免费" else r for r in rows]
                self.assertFalse(offered(fn, (frame, bad, read)))
            for pos in (x-58, x+63, other):
                for color in ((250, 122, 10), (45, 30, 10)):
                    painted = frame.copy()
                    cv2.circle(painted, (pos, y), 13, color, -1)
                    cv2.fillConvexPoly(painted, np.array([[pos-4, y-6], [pos-4, y+6], [pos+5, y]]), (255,)*3)
                    self.assertFalse(offered(fn, (painted, rows, read)))
            self.assertFalse(offered(fn, (frame, rows, lambda _: [])))
            with patch.object(policy, "assess_risk", return_value=RiskReport(Risk.DIALOG)):
                self.assertFalse(offered(fn, (frame, rows, read)))
        for kind in ("ad", "ad_disabled"):
            self.assertFalse(offered(read_fuel_fast_forward, fuel_panel(kind=kind)))
            self.assertFalse(offered(read_ticket_panel, panel(left="35", right=kind)))

    def test_per_car_task_and_uncertain_delivery_limits(self):
        limit = policy.PassFreeRefill(**ON)
        for _ in range(policy.MAX_FREE_FUEL_PER_CAR):
            limit.reserve(self.purse, WALLET, car="Car A")
            self.assertFalse(limit.available("B"))
            limit.finish(self.purse, WALLET, WALLET)
        self.assertFalse(limit.available("CAR A"))
        self.assertTrue(limit.available("B"))
        with self.assertRaises(FaultError):
            limit.reserve(self.purse, WALLET, car="car a")
        limit.reserve(self.purse, WALLET)
        limit.finish(self.purse, WALLET, WALLET)
        self.purse.interrupt()
        self.assertFalse(limit.available())

    def test_blue_loss_latched_even_without_opt_in_purse_fuse(self):
        limit = policy.PassFreeRefill(**ON)
        limit.reserve(self.purse, WALLET)
        with self.assertRaisesRegex(FaultError, "blue_tokens_dropped"):
            limit.finish(self.purse, WALLET, (WALLET[0]-1, WALLET[1]))
        self.assertTrue(self.purse.blue_dropped)
        self.assertTrue(limit.pending)
        with self.assertRaises(FaultError):
            policy.verify_balance(self.purse, WALLET, WALLET)

    def test_real_fuel_dispatch_and_first_frame_fuse(self):
        for loss in (False, True):
            fixture = _Fixture(self.root)
            fixture.port.options = ON
            for _ in range(2):
                frame, rows, read = fuel()
                add_wallet(frame, rows)
                fixture.observations.append(("notice", rows+fixture.plate(), {}, frame, Risk.CLEAR))
            fixture.read_line = lambda frame, roi: read(roi)
            fixture.detail(blue_tokens=WALLET[0]-int(loss))
            first = fixture.look()
            if loss:
                with self.assertRaisesRegex(FaultError, "blue_tokens_dropped"):
                    handle_fuel_fast_forward(fixture, fixture.run, fixture.candidate, first)
                self.assertTrue(fixture.run.purse.blue_dropped)
            else:
                self.assertEqual(handle_fuel_fast_forward(fixture, fixture.run, fixture.candidate, first), "refueled")
            self.assertEqual(fixture.touches, [offered(read_fuel_fast_forward, fuel())])
            self.assertIsNone(fixture.ledger.current)

    def test_missing_balance_revocation_and_navigation_veto_never_send(self):
        for problem in ("revoked", "missing", "navigation"):
            fixture = _Fixture(self.root)
            fixture.port.options = dict(ON)
            for _ in range(2):
                frame, rows, read = fuel()
                if problem != "missing":
                    add_wallet(frame, rows)
                fixture.observations.append(("notice", rows+fixture.plate(), {}, frame, Risk.CLEAR))
            fixture.read_line = lambda frame, roi: read(roi)
            first = fixture.look()
            if problem == "navigation":
                with patch.object(policy, "navigation_risk", return_value=RiskReport(Risk.OFFER)):
                    self.assertIsNone(handle_fuel_fast_forward(fixture, fixture.run, fixture.candidate, first))
            else:
                if problem == "revoked":
                    fixture.after_look = lambda seq, seen: fixture.port.options.clear() or seen
                with self.assertRaises(FaultError):
                    handle_fuel_fast_forward(fixture, fixture.run, fixture.candidate, first)
            self.assertEqual(fixture.touches, [])

    def test_free_ticket_budget_and_delivery(self):
        budget = TicketBudget(self.root, "daily_events", "D", "free", 0)
        service = EventRefiller(budget, ("daily_events", "D", None, "free"))
        before = TicketHome("track", 1, 0, WALLET)
        after = replace(before, tickets=10)
        req = RefillRequest("D", "track", 1, 0, WALLET, self.purse.session, service, True)
        run = NS(purse=self.purse, memo=NS(port=NS(options=ON)), clock=NS(monotonic=lambda: 1.))
        observer = NS(seq=0)
        host = NS(observer=observer)
        tap = Mock(return_value=True)

        def capture():
            observer.seq += 1
            if observer.seq > 3:
                return np.zeros_like(frame), []
            return frame.copy(), rows

        host.catalog = CATALOG
        frame, rows, read = ticket()
        add_wallet(frame, rows)
        callbacks = dict(check=Mock(), capture=capture, read_line=lambda f, roi: read(roi), tap=tap,
                         identify=lambda f, rs: after, sleep=Mock(), images=ROOT/"assets/resource/image")
        self.assertEqual(_pass_refill(host, run, req, before, **callbacks), after)
        self.assertIsNone(_pass_refill(host, run, req, before, **callbacks))
        tap.assert_called_once_with(*offered(read_ticket_panel, ticket()))
        self.assertEqual((budget.report()["free_used"], budget.report()["blue_spent"]), (1, 0))

    def test_no_paid_receipt_fallback(self):
        service = Mock()
        before = TicketHome("track", 1, 0, WALLET)
        req = RefillRequest("D", "track", 1, 0, WALLET, self.purse.session, service, True)
        memo = NS(refill_request=req, refill_home=before, refill_attempted=False, port=NS(host=Mock()))
        run = NS(memo=memo, purse=self.purse, race=None, permit=None, launched=False, log=Mock())
        with patch("ma9_agent.engine.daily_event_refill._invoke",
                   return_value=replace(before, tickets=10, balance=(WALLET[0]-1, WALLET[1]))):
            self.assertEqual(perform_refill(run).fault, Fault.WALLET)
        self.assertTrue(self.purse.blue_dropped)
        service.consume_transition.assert_not_called()

    def test_nine_purchase_replays(self):
        base = DEBUG / "review/y700-a/dual-0526"
        paths = [ROOT / "captures/BXR氮气特效广告.png", ROOT / "captures/每日超能礼包广告.png",
                 DEBUG / "mumu-v02-20261227/sprint1600/gallery/nissan-packs.png",
                 DEBUG / "v026_dual_qa_20261229/v5_v029_117_1c97276a/mumu/store_001.png",
                 *(base / name for name in ("pc-ad-daily.png", "pc-canvas-ad.png", "pc-ad-after-check.png",
                                            "pc-league-offer-b-0550.png", "pad-ad-stop-0530.png"))]
        with patch.object(sys, "path", [*sys.path, site.getusersitepackages()]):
            ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS") or DEBUG.parent/"assets/resource/model/ocr"))
        for path in paths:
            with self.subTest(name=path.name):
                frame, _ = to_height_720p(cv2.imdecode(np.fromfile(path, np.uint8), 1))
                rows = tuple(ocr(frame))
                seen = CATALOG.read(Observation(1, 0., frame, rows))
                self.assertGreaterEqual(seen.risk.level, Risk.OFFER)
                self.assertFalse(policy.pure_button(frame, rows, (frame.shape[1]//2, frame.shape[0]//2), seen=seen, **ON))
                for fn in (read_ticket_panel, read_fuel_fast_forward):
                    self.assertFalse(offered(fn, (frame, rows, lambda roi: ocr(frame, roi))))
