"""The Android callback and the report are two observations of the same booked round."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort
from ma9_agent.engine.evidence import Observation, Risk, RiskReport
from ma9_agent.engine.gallery_navigation import can_scroll_gallery
from ma9_agent.engine.loot_cycle_bridge import (
    make_loot_progress_hook, make_loot_cycle_hooks, format_android_loot_result,
)
from ma9_agent.engine.loot_host import LootHost
from ma9_agent.engine.daily_event_host import DailyEventHost


class LootContractTests(unittest.TestCase):
    def test_zero_ticket_changes_to_optional_vehicle_numbers_never_navigate_back(self):
        from unittest.mock import Mock
        from ma9_agent.engine.evidence import Car
        from ma9_agent.engine.loot_flow import at_loot_detail
        from ma9_agent.engine.loot_flow import LootRound

        chosen = Car(("270.1", "76.07", "81.27", "72.30"), 1976, 6, 6)
        for field, new_value in (("figures", ("70.1", "76.07", "81.27", "72.30")),
                                 ("score", 1970), ("tank", 7), ("fuel", 5)):
            facts = dict(chosen._replace(**{field: new_value})._asdict(), playable=True,
                         zero_ticket_verified=True, touchdrive=True)
            picked = NS(car=chosen, facts={})
            run = NS(memo=LootRound(NS(), selection=picked), purse=Mock(), log=Mock())
            decision = at_loot_detail(run, NS(facts=facts))
            self.assertEqual((decision.control, decision.effect.value), ("发车", "start_race"))
            self.assertEqual(decision.facts["price"], 0)
            self.assertEqual(decision.facts["score"], facts["score"])

    def result(self, meta, n, coins, *, sent=None, status="finished", terminal=None):
        with tempfile.TemporaryDirectory() as tmp:
            session = NS(storage=NS(data_root=Path(tmp)))
            summary = NS(loot_meta=meta, booked_rounds=n, booked_coins=coins, engine_dir="debug/engine",
                         terminal=terminal or ("round_limit" if n else "empty"), status_code=status, facts={},
                         report=NS(status=status, reason=""), starts_sent=n if sent is None else sent)
            return format_android_loot_result(session, "车辆战利品", live=True, rounds=5,
                                              started=0, summary=summary, result_cls=lambda *args: args)

    def test_no_fuel_still_has_integer_rate(self):
        result = self.result({"session_id": "no-oil"}, 0, 0)
        self.assertEqual(result[2], "skipped")
        report = result[-1]
        self.assertEqual((report["sessions"], report["coins_per_hour"]), (["no-oil"], 0))
        self.assertIs(type(report["coins_per_hour"]), int)

    def test_zero_start_reasons_and_unreadable_car_list_are_distinct(self):
        from ma9_agent.engine.car_picker import LootCarPolicy, ScanSummary, PolicyAction
        for terminal, fragment in (("missing", "战利品卡片"), ("empty", "车库"), ("goal", "目标"),
                                   ("closed", "未开放"), ("cycle_withheld", "停止条件")):
            result = self.result({}, 0, 0, terminal=terminal)
            self.assertEqual(result[2], "skipped")
            self.assertIn(fragment, result[3])
            self.assertIn("未发车", result[3])
        end = ScanSummary(1, True, True, swept_to_end=True, uncertain_count=0)
        self.assertEqual(LootCarPolicy().decide((), end),
                         (PolicyAction.EMPTY, None, "no_car_with_fuel"))

    def test_gallery_risk_is_reported_separately_from_absent_events_and_fuel(self):
        from ma9_agent.engine.gallery_navigation import GallerySweep
        from unittest.mock import Mock

        row = dict(text="$19", confidence=.923, box=[354, 380, 80, 24])
        seen = NS(page="daily_gallery", facts={"nav_node": "daily.gallery"},
                  risk=RiskReport(Risk.OFFER, ("$",)), obs=Observation(
                      1, .1, np.full((720, 1280, 3), 166, np.uint8),
                      (row, dict(text="确认支付", confidence=.99, box=[535, 380, 114, 33]))))
        host = NS(journal=Mock())
        sweep = GallerySweep()
        self.assertFalse(sweep.scroll(host, seen, 480))
        self.assertEqual(sweep.blocked, "gallery_risk")
        self.assertNotIn("$19", str(host.journal.call_args))
        from ma9_agent.engine.gallery_navigation import _risk_band
        seen.obs = NS(frame=None, rows=[row])
        self.assertEqual(_risk_band(seen), "unlocated")
        for h, w in ((720, 1280), (720, 1600), (802, 1280)):
            seen.obs.frame = np.zeros((h, w, 3), np.uint8)
            row["box"][1] = h - 241
            self.assertEqual(_risk_band(seen), "tile_timer")
            row["box"][1] = 91
            self.assertEqual(_risk_band(seen), "header")
        with tempfile.TemporaryDirectory() as folder:
            session = NS(storage=NS(data_root=Path(folder)))
            summary = NS(loot_meta={}, booked_rounds=0, booked_coins=0, terminal="halted", status_code="halted",
                         report=NS(status="halted", reason="gallery_risk"), facts={}, starts_sent=0,
                         port_error={"phase": sweep.blocked})
            result = format_android_loot_result(session, "车辆战利品", live=True, rounds=2, started=0,
                                                summary=summary, result_cls=lambda *args: args)
        self.assertEqual((result[0], result[2], result[4]), (False, "safety_stopped", "gallery_risk"))
        self.assertIn("疑似价格", result[3])
        self.assertNotIn("无可用车辆", result[3])

    def test_callback_and_final_snapshot_match_even_after_a_pause(self):
        for cycle in (False, True):
            seen = []
            opts = dict(session_id="s1", on_progress=lambda *args: seen.append(args))
            with patch("ma9_agent.engine.loot_cycle_bridge.time.monotonic", side_effect=[100., 160., 280.]):
                if cycle:
                    _, notify, meta = make_loot_cycle_hooks(
                        NS(settled_loot=lambda *a, **kw: None), NS(ledger=NS(veto=lambda: None)), **opts)
                else:
                    notify, meta = make_loot_progress_hook(**opts)
                notify(dict(before=[42, 10], after=[42, 4210], coins=4200, vehicle_title="KTM"))
                notify(dict(before=[42, 4210], after=[42, 7210], coins=3000, vehicle_title="LEAF"))
            self.assertEqual(seen, [("s1", 1, 4200, 252000), ("s1", 2, 7200, 144000)])
            report = self.result(meta, 2, 7200)[-1]
            self.assertEqual((report["sessions"][0], report["rounds_settled"], report["coins_earned"],
                              report["coins_per_hour"]), seen[-1])
            self.assertTrue(self.result(meta, 2, 7200, sent=3)[0])
            self.assertTrue(self.result(meta, 2, 7201)[0])
            self.assertFalse(self.result(meta, 2, 7200, status="failed")[0])

    def test_single_swipe_is_mapped_once_and_rejection_propagates(self):
        for w, h in ((1600, 900), (1920, 1080), (2560, 1440), (3040, 1904), (2800, 1260)):
            for delivered in (False, True):
                calls = []
                port = CallableDevicePort(capture_fn=lambda: np.zeros((h, w, 3), np.uint8),
                                          ocr_fn=lambda *a: [], map_inputs_to_raw=True,
                                          supports_multitouch=False,
                                          swipe_fn=lambda *a: calls.append(a) or delivered)
                port.capture()
                shell = NS(host=NS(context=AndroidContextBridge(port)))
                layout = port.layout_of()
                points = [layout.point_to_canvas((x, 585), "center", v_anchor="bottom") for x in (280, 1000)]
                expected = (*layout.canvas_point_to_raw(points[0]), *layout.canvas_point_to_raw(points[1]), 480, 0)
                for cls in (LootHost, DailyEventHost):
                    calls.clear()
                    self.assertEqual(cls._swipe_canvas(shell, *points, 480), delivered)
                    self.assertEqual(calls, [expected])
                    self.assertTrue(0 < calls[0][0] < calls[0][2] < w and 0 < calls[0][1] < h)

    def test_gallery_drag_needs_no_timer_proof_but_stops_for_payment(self):
        frame = np.zeros((720, 1280, 3), np.uint8)
        clipped = dict(text="04元", confidence=.88, box=[1224, 482, 56, 29])
        seen = NS(page="daily_gallery", facts={"nav_node": "daily.gallery"},
                  risk=RiskReport(Risk.OFFER, ("4元",)), obs=Observation(1, 0., frame, (clipped,)))
        for label in ("04元", "30元", "¥19", "购买商品包", "支付方式", "确认购买"):
            seen.obs = Observation(2, .1, frame, (clipped, dict(text=label, box=[330, 380, 100, 32])))
            self.assertEqual(can_scroll_gallery(seen, self.fail), label not in ("支付方式", "确认购买"))
            self.assertEqual(seen.risk.level, Risk.OFFER)
        seen.obs = Observation(3, .2, frame, (clipped,))
        seen.page = "detail"
        self.assertFalse(can_scroll_gallery(seen, self.fail))

    def test_subscriber_needs_no_caption_or_extra_ocr(self):
        from ma9_agent.engine.loot_pages import _hub_footnote
        rows = [dict(text="比赛", box=[1050, 642, 90, 40])]
        image = np.zeros((720, 1280, 3), np.uint8)
        self.assertEqual(_hub_footnote(rows, image, lambda *a: self.fail("unneeded OCR")), rows)
