"""The picker may use one confirmed free fuel unit and no other fast-forward purchase."""
from dataclasses import dataclass, replace
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent.engine.car_picker import CarCandidate
from ma9_agent.engine.chart import Run
from ma9_agent.engine.evidence import Observation, PageRead, PageSpec, Risk, RiskReport, Sighting
from ma9_agent.engine.fuel_fast_forward import handle_fuel_fast_forward
from ma9_agent.engine.gateway import Gateway, Stopped
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.recovery import Fault, FaultError
from ma9_agent.mp_classic_screen import _fuel_box
from ma9_agent.settlement_watch import before_delivery
from ma9_agent.viewport import action_layout, bind_capture, snapshot_canvas


ROOT = Path(__file__).resolve().parents[2]
TITLE = "LEGO Technic Bugatti Chiron Pur Sport"
WALLET = (15698, 12615259)


@dataclass(frozen=True)
class _Offer:
    right: str
    close_point: tuple[int, int]
    right_point: tuple[int, int] | None
    remaining: int | None = None


def _word(text, x, y, w=70, h=18):
    return dict(text=text, confidence=.98, box=[int(x-w/2), int(y-h/2), w, h])


class _Fixture:
    """Only the optical panel decoder and the input/capture devices are substituted."""
    def __init__(self, path, size=(1280, 802)):
        width, height = size
        self.now, self.seq, self.touches = 20., 0, []
        self.clock = NS(monotonic=lambda: self.now, sleep=self.sleep, wall=lambda: 1788000000.)
        self.frame = np.zeros((height, width, 3), dtype=np.uint8)
        self.layout = action_layout(self.frame)
        self.right = (width//2+190, height//2+130)
        self.close = (width//2+400, height//2-175)
        self.free = _Offer("free", self.close, self.right, remaining=41)
        self.ad = _Offer("ad", self.close, None)
        self.candidate = CarCandidate("id", TITLE, 4595, 4764, 1, 4, 6, 6, (120, 230),
                                      (52, 110, 222, 232), True, False, "ready")
        self.ledger = StartLedger(path / "ledger.jsonl", self.clock.wall)
        self.gateway = Gateway(self, self.tap, self.ledger)
        self.gateway.purse.check(WALLET)
        self.port = NS(host=self, preview=False)
        self.run = Run(NS(clock=self.clock, gateway=self.gateway, ledger=self.ledger, journal=Mock()),
                       "daily.loot", NS(port=self.port, preview=False))
        self.host = self
        self.observer = self
        self.input_guard = NS(is_ready=Mock(return_value=True))
        self.root = ROOT
        self.read_line = Mock(return_value=[])
        self.read_part = Mock(return_value=[_word("1/4", 98, 38)])
        self.check = Mock()
        self.invalidate_cache = Mock()
        self.offers = []
        self.observations = []
        self.delivery = True
        self.attempts = []
        self.after_look = None

    def sleep(self, seconds):
        self.now += seconds

    def tap(self, x, y):
        self.attempts.append((x, y))
        if self.delivery:
            self.touches.append((x, y))
        return self.delivery

    def plate(self, fuel=1, *, make="LEGO TECHNIC", model="ugatti Chiron Pur S", score=4595):
        x, y, w, h = _fuel_box(self.layout)
        out = [_word(make, self.layout.x_to_canvas(235, "left"), 119),
               _word(model, self.layout.x_to_canvas(289, "left"), 147),
               _word(f"{score:,}/4,764", self.layout.x_to_canvas(948, "right"), 144)]
        if fuel is not None:
            out.append(_word(f"{fuel}/4", x+w/2, y+h/2))
        return out

    def modal(self, offer=None, *, more=(), page="purchase", frame=None, **plate):
        offer = self.free if offer is None else offer
        label = "免费" if offer.right == "free" else "观看广告"
        rows = [*self.plate(**plate), _word("快进!", 638, 225), _word("购买1燃油", 809, 450),
                _word(label, *self.right), *more]
        self.offers.append(offer)
        self.observations.append((page, rows, {}, frame, Risk.DIALOG))

    def detail(self, fuel=2, n=3, *, make="LEGO TECHNIC", risk=Risk.CLEAR, **overrides):
        facts = dict(fuel=fuel, tank=4, score=4595, figures=("445.1", "78.2", "54.5", "39.7"),
                     touchdrive=True, blocked=None, blue_tokens=WALLET[0], coins=WALLET[1])
        facts.update(overrides)
        self.observations.extend([("detail", self.plate(fuel, make=make), facts, None, risk)]*n)

    def look(self, *, force_ocr=True, force_full=True):
        assert force_ocr and force_full
        index = min(self.seq, len(self.observations)-1)
        page, rows, facts, frame, risk = self.observations[index]
        self.seq += 1
        obs = Observation(self.seq, self.now, snapshot_canvas(self.frame) if frame is None else frame,
                          tuple(rows), done=self.now, ocr_done=self.now)
        spec = PageSpec(page, lambda _: None, modal=page == "purchase", hazard=page == "purchase")
        sight = Sighting(obs, page, PageRead((page,), dict(facts)), spec, RiskReport(risk), RiskReport(risk))
        if self.after_look:
            return self.after_look(self.seq, sight)
        return sight

    def handle(self, *, allow_free_refill=False, refill_counts=None, exhausted_cars=None):
        def read(frame, rows, read_line, *, images):
            assert images == ROOT / "assets/resource/image"
            assert callable(read_line)
            return self.offers[min(self.seq-1, len(self.offers)-1)]

        module = NS(FuelFastForward=_Offer, read_fuel_fast_forward=read)
        with patch.dict(sys.modules, {"ma9_agent.fuel_fast_forward": module}):
            seen = self.gateway.look(force_ocr=True, force_full=True)
            return handle_fuel_fast_forward(
                self.host, self.run, self.candidate, seen,
                allow_free_refill=allow_free_refill,
                refill_counts=refill_counts,
                exhausted_cars=exhausted_cars,
            )


class FuelFastForwardFlowTests(TestCase):
    def fixture(self, *args):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return _Fixture(Path(folder.name), *args)

    def test_even_a_free_offer_only_closes_and_returns_to_selection(self):
        for size in ((1280, 720), (1600, 720), (1280, 802), (1280, 880)):
            with self.subTest(size=size):
                f = self.fixture(size)
                f.modal()
                f.modal()
                f.detail(1, n=1)
                f.detail()
                self.assertEqual(f.handle(), "skip")
                self.assertEqual(f.touches, [f.close])
                self.assertGreaterEqual(f.seq, 4)
                self.assertEqual(f.run.purse.known, WALLET)
                self.assertEqual(f.ledger.used(), 0)
                self.assertEqual(f.gateway.tracker.last.page, "detail")
                f.invalidate_cache.assert_called_once()

    def test_ad_white_or_dim_and_exhausted_quota_only_close_then_skip(self):
        for right in ("ad", "ad_disabled", "exhausted"):
            with self.subTest(right=right):
                f = self.fixture()
                for _ in range(2):
                    f.modal(replace(f.ad, right=right), fuel=None)
                f.detail(1)
                self.assertEqual(f.handle(), "skip")
                self.assertEqual(f.touches, [f.close])
                self.assertEqual(f.read_part.call_count, 2)
                self.assertTrue(all(call.args[0].size < f.frame.size/5 for call in f.read_part.call_args_list))
                self.assertEqual(f.ledger.used(), 0)

    def test_cutout_geometry_and_close_do_not_depend_on_which_edge_is_inset(self):
        for left, right in ((78, 0), (0, 78)):
            with self.subTest(insets=(left, right)):
                f = self.fixture((1600, 720))
                f.layout = replace(f.layout, safe_inset_left=left, safe_inset_right=right)
                f.frame = bind_capture(f.frame, layout=f.layout)
                f.modal()
                f.modal()
                f.detail()
                self.assertEqual(f.handle(), "skip")
                self.assertEqual(f.touches, [f.close])

    def test_only_a_unique_edition_and_the_actual_meter_can_bind_a_template_card(self):
        f = self.fixture()
        f.candidate = replace(f.candidate, score=4764, capacity=None, reason="template_ready")
        for _ in range(2):
            f.modal(f.ad, page=None)
        f.detail(1)
        self.assertEqual(f.handle(), "skip")
        self.assertEqual(f.touches, [f.close])

    def test_missing_or_changed_counter_cannot_switch_to_a_refill(self):
        for case in ("missing", "changed"):
            with self.subTest(case=case):
                f = self.fixture()
                f.modal()
                f.modal()
                if case == "missing":
                    f.run.purse.reconnect()
                else:
                    f.observations[1][2].update(blue_tokens=WALLET[0]-1, coins=WALLET[1])
                f.detail()
                self.assertEqual(f.handle(), "skip")
                self.assertEqual(f.touches, [f.close])
                self.assertNotIn(f.right, f.touches)

    def test_misread_ticket_object_is_not_a_fuel_receipt(self):
        f = self.fixture()
        f.modal()
        f.offers[0] = NS(right="free", right_point=f.right, close_point=f.close, remaining=1)
        self.assertIsNone(f.handle())
        self.assertEqual(f.touches, [])

    def test_preview_another_dialog_or_a_ticket_panel_cannot_authorize_a_fuel_button(self):
        for case in ("preview", "host_preview", "tickets", "pass", "connection", "new_page"):
            with self.subTest(case=case):
                f = self.fixture()
                f.run.memo.preview = case == "preview"
                f.port.preview = case == "host_preview"
                hint = {"tickets": "补充票券", "pass": "购买传奇通行证", "connection": "其他设备登录"}
                f.modal(more=[_word(hint.get(case, ""), 640, 204)],
                        page="server_error" if case == "new_page" else "purchase")
                self.assertIsNone(f.handle())
                self.assertEqual(f.touches, [])

    def test_unsafe_close_rejected_and_invalid_refill_only_closes(self):
        for case in ("changed", "left", "below_panel", "cross", "shift", "ad_as_free", "ad_point", "exhausted",
                     "quota", "unknown", "occluded", "right_covered", "ad_flip", "stale", "reused", "partial", "scale"):
            with self.subTest(case=case):
                f = self.fixture()
                panel = {
                    "left": replace(f.free, right_point=(450, 530)),
                    "below_panel": replace(f.free, right_point=(870, 730)),
                    "cross": replace(f.free, close_point=(420, 210)),
                    "ad_point": replace(f.ad, right_point=f.right),
                    "exhausted": replace(f.free, remaining=0),
                    "unknown": replace(f.ad, right="unknown"),
                }.get(case, f.free)
                second = {"ad_flip": f.ad, "shift": replace(f.free, right_point=(842, 540)),
                          "quota": replace(f.free, remaining=40)}.get(case, panel)
                f.modal(panel)
                frame = None
                if case == "occluded":
                    frame = bind_capture(f.frame.copy(), layout=f.layout, overlay=(1020, 205, 1060, 245))
                if case == "right_covered":
                    frame = bind_capture(f.frame.copy(), layout=f.layout, overlay=(815, 525, 850, 555))
                if case == "scale":
                    frame = np.zeros((720, 1600, 3), np.uint8)
                f.modal(second, more=[_word("观看广告", *f.right)] if case == "ad_as_free" else [], frame=frame)
                if case == "changed":
                    f.offers[-1] = None
                if case in ("stale", "reused", "partial"):
                    changes = {"stale": dict(seq=1), "reused": dict(ocr_reused=True), "partial": dict(complete=False)}
                    f.after_look = lambda n, s: replace(s, obs=replace(s.obs, **changes[case])) if n == 2 else s
                f.detail()
                if case in ("changed", "cross", "occluded", "stale", "reused", "partial", "scale"):
                    with self.assertRaises(FaultError):
                        f.handle(allow_free_refill=True)
                    self.assertEqual(f.touches, [])
                else:
                    self.assertEqual(f.handle(allow_free_refill=True), "skip")
                    self.assertEqual(f.touches, [f.close])

    def test_dimmed_or_mismatched_vehicle_can_only_close(self):
        for override in (dict(make="Bugatti"), dict(model="Chiron Super Sport"), dict(score=4594),
                         dict(fuel=0), dict(fuel=4), dict(fuel=None), dict(more=[_word("3/4", 610, 752)])):
            for first in (False, True):
                with self.subTest(override=override, first=first):
                    f = self.fixture()
                    f.read_part.return_value = []
                    f.modal(**(override if first else {}))
                    f.modal(**({} if first else override))
                    f.detail()
                    self.assertEqual(f.handle(allow_free_refill=True), "skip")
                    self.assertEqual(f.touches, [f.close])

    def test_a_late_start_stop_channel_or_session_change_cancels_even_the_close(self):
        for case in ("start", "veto", "session", "stop", "preview", "channel", "timeout"):
            with self.subTest(case=case):
                f = self.fixture()
                f.modal(f.ad)
                f.modal(f.ad)

                def changed(n, seen):
                    if n == 2:
                        if case == "start":
                            f.ledger.reserve("another.job")
                        elif case == "veto":
                            f.ledger.veto = lambda: "day_changed"
                        elif case == "session":
                            f.run.purse.reconnect()
                        elif case == "stop":
                            f.check.side_effect = Stopped
                        elif case == "preview":
                            f.run.memo.preview = True
                        elif case == "channel":
                            f.input_guard.is_ready.return_value = False
                        elif case == "timeout":
                            f.sleep(31)
                    return seen

                f.after_look = changed
                with self.assertRaises((Stopped, FaultError)):
                    f.handle()
                self.assertEqual(f.touches, [])

    def test_unreadable_counters_and_figures_do_not_block_a_safe_close(self):
        for override in (dict(blue_tokens=15467), dict(coins=None), dict(figures=None), dict(fuel=1),
                         dict(score=4596), dict(tank=6), dict(fuel=3), dict(make="Bugatti"), dict(touchdrive=None)):
            with self.subTest(override=override):
                f = self.fixture()
                f.modal()
                f.modal()
                f.detail(**override)
                self.assertEqual(f.handle(), "skip")
                self.assertEqual(f.touches, [f.close])
                self.assertEqual(f.ledger.used(), 0)

    def test_blocked_detail_never_authorizes_a_start(self):
        for override in (dict(blocked="spend_prompt"), dict(risk=Risk.OFFER)):
            with self.subTest(override=override):
                f = self.fixture()
                f.modal()
                f.modal()
                f.detail(**override)
                with self.assertRaises(FaultError):
                    f.handle()
                self.assertEqual(f.touches, [f.close])
                self.assertEqual(f.ledger.used(), 0)

    def test_uncertain_delivery_cannot_be_replayed_in_the_same_selection(self):
        f = self.fixture()
        for _ in range(4):
            f.modal()
        f.delivery = False
        for _ in range(2):
            with self.assertRaises(FaultError) as caught:
                f.handle()
            self.assertEqual(caught.exception.fault, Fault.HOST)
        self.assertEqual(f.attempts, [f.close])
        self.assertEqual(f.touches, [])
        self.assertEqual(f.ledger.used(), 0)

    def test_delivery_after_pause_must_still_match_the_original_proof(self):
        for case in ("pause", "during_read", "capture", "start", "channel", "session", "normal"):
            with self.subTest(case=case):
                f = self.fixture()
                f.modal()
                f.modal()
                f.detail()
                real_time = [1.]
                record = f.tap

                def clock_after_read(seq, seen):
                    if seq == 2 and case == "during_read":
                        real_time[0] += 5.
                    return seen

                def pause():
                    if case == "pause":
                        real_time[0] += 5.  # The run clock excludes suspended time.
                    elif case == "capture":
                        f.seq += 1
                    elif case == "start":
                        f.ledger.reserve("interrupted")
                    elif case == "channel":
                        f.input_guard.is_ready.return_value = False
                    elif case == "session":
                        f.run.purse.reconnect()
                    return False

                f.after_look = clock_after_read
                f.tap = lambda x, y: before_delivery("tap", wait=pause) and record(x, y)
                with patch("time.monotonic", new=lambda: real_time[0]):
                    if case == "normal":
                        self.assertEqual(f.handle(), "skip")
                        self.assertEqual(f.touches, [f.close])
                    else:
                        with self.assertRaises(FaultError):
                            f.handle()
                        self.assertEqual(f.touches, [])

    def test_authorized_pure_free_refill_adds_one_barrel_and_enforces_12_per_car_cap(self):
        counts = {TITLE: 11}
        exhausted = set()
        f = self.fixture()
        f.modal()
        f.modal()
        f.detail(2, n=3)
        self.assertEqual(f.handle(allow_free_refill=True, refill_counts=counts, exhausted_cars=exhausted), "refueled")
        self.assertEqual(f.touches, [f.right])
        self.assertEqual(counts[TITLE], 12)
        self.assertEqual(exhausted, set())

        # At 12 refills for this car, even an authorized pure-free offer closes and skips to switch car.
        f2 = self.fixture()
        f2.modal()
        f2.modal()
        f2.detail(1, n=3)
        self.assertEqual(f2.handle(allow_free_refill=True, refill_counts=counts, exhausted_cars=exhausted), "skip")
        self.assertEqual(f2.touches, [f2.close])
        self.assertEqual(counts[TITLE], 12)

    def test_authorized_free_refill_no_change_closes_and_skips_car(self):
        # Case A: dialog dismissed back to detail, but fuel stayed unchanged (1 -> 1).
        counts, exhausted = {}, set()
        f = self.fixture()
        f.modal()
        f.modal()
        f.detail(1, n=3)
        self.assertEqual(f.handle(allow_free_refill=True, refill_counts=counts, exhausted_cars=exhausted), "skip")
        self.assertEqual(f.touches, [f.right])
        self.assertIn(TITLE, exhausted)

        # Case B: dialog stays open after tapping free -> closes dialog once and skips car.
        counts2, exhausted2 = {}, set()
        f2 = self.fixture()
        f2.modal()
        f2.modal()
        f2.modal()
        f2.modal()
        f2.detail(1, n=3)
        self.assertEqual(f2.handle(allow_free_refill=True, refill_counts=counts2, exhausted_cars=exhausted2), "skip")
        self.assertEqual(f2.touches, [f2.right, f2.close])
        self.assertIn(TITLE, exhausted2)

    def test_real_money_or_shifted_close_never_authorizes_input(self):
        for text in ("¥", "￥", "$", "€", "6元", "充值", "支付", ""):
            with self.subTest(text=text):
                f = self.fixture()
                f.modal()
                if text:
                    f.modal(more=[_word(text, *f.right)])
                else:
                    f.modal(replace(f.free, close_point=(f.close[0] - 30, f.close[1])))
                with self.assertRaises(FaultError):
                    f.handle(allow_free_refill=True)
                self.assertEqual(f.attempts, [])

    def test_timeout_exhausts_car_and_only_closes_a_remaining_panel(self):
        for open_at_end in (False, True):
            f = self.fixture()
            exhausted = set()
            f.modal()
            f.modal()
            f.detail(2, n=9 if open_at_end else 10, score=None)
            if open_at_end:
                f.modal()
                f.detail(1)
            self.assertEqual(f.handle(allow_free_refill=True, exhausted_cars=exhausted), "skip")
            self.assertEqual(f.touches, [f.right, f.close] if open_at_end else [f.right])
            self.assertIn(TITLE, exhausted)
            f.run.log.assert_called_with("fuel_fast_forward", result="unverified_skip", car_count=1)

    def test_authorized_free_refill_rejects_video_digits_blue_tokens_and_ads(self):
        # Blue token pixels disqualify the right slot.
        f_blue = self.fixture()
        bad_frame = f_blue.frame.copy()
        rx, ry = f_blue.right
        bad_frame[ry-15:ry+15, rx-40:rx+40] = (230, 150, 10)  # Saturated cyan-blue token BGR
        f_blue.modal(frame=bad_frame)
        f_blue.modal(frame=bad_frame)
        f_blue.detail()
        self.assertEqual(f_blue.handle(allow_free_refill=True), "skip")
        self.assertEqual(f_blue.touches, [f_blue.close])

        for extra in ("视频", "50", "观看广告"):
            with self.subTest(extra=extra):
                f = self.fixture()
                f.modal(more=[_word(extra, f.right[0] + 35, f.right[1])])
                f.modal(more=[_word(extra, f.right[0] + 35, f.right[1])])
                f.detail()
                self.assertEqual(f.handle(allow_free_refill=True), "skip")
                self.assertEqual(f.touches, [f.close])

        # Ad offer even with allow_free_refill=True only closes and skips.
        f_ad = self.fixture()
        f_ad.modal(f_ad.ad)
        f_ad.modal(f_ad.ad)
        f_ad.detail(1, n=3)
        self.assertEqual(f_ad.handle(allow_free_refill=True), "skip")
        self.assertEqual(f_ad.touches, [f_ad.close])
