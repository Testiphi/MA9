"""Offline garage rounds and Android journal-to-banner contracts."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from engine_kit import VirtualClock, spec
from test_engine_loot_and_picker import _cand
from ma9_agent.android_host import AndroidHostSession, _EngineProgressReporter
from ma9_agent.engine.car_picker import CarPicker, LootCarPolicy, PickerResult, PickerStatus, PolicyAction, ScanSummary
from ma9_agent.engine.evidence import Observation, Sighting
from ma9_agent.engine.host import Journal
from ma9_agent.engine.loot_host import LootHost


class LootRoundTests(unittest.TestCase):
    def setUp(self):
        self.ds = _cand("ds", stars=2, max_stars=3, score=1476)
        self.dry = _cand("dry", fuel=0, playable=False, score=1800)
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.seen = Sighting(Observation(1, 0., frame, (), complete=True), "loot_garage", spec=spec("loot_garage"))
        gate = Mock()
        gate.look.return_value = self.seen
        gate.observer.glance.return_value = self.seen.obs
        host = NS(clock=VirtualClock(), gateway=gate, tap=Mock(return_value=True), journal=Mock())
        with patch.object(LootHost, "__post_init__", return_value=None):
            self.port = LootHost(host, None, options={"cars": ("ktm", "leaf", "ds", "zl1")})
        self.run_ctx = NS(log=host.journal, memo=NS(garage_arrival=self.seen))

    def choose(self, *pages):
        moves, pos = [], 0

        def step(direction, **_):
            nonlocal pos
            moves.append(direction)
            pos += 1 if direction == "next" else -1
            self.assertIn(pos, range(len(pages)), moves)
            return True, pos == 0, False

        def confirm(car, summary):
            return PickerResult(PickerStatus.READY, "selected_ready", car, summary=summary,
                                facts={"vehicle_id": car.vehicle_id})

        self.port._card_reader = NS(read_visible=lambda *a, **kw: pages[pos])
        with patch("ma9_agent.engine.loot_host.GarageScrollDriver") as driver, \
                patch.object(CarPicker, "_confirm_detail_landing", side_effect=confirm):
            scroll = driver.return_value
            scroll.garage_pages = {"loot_garage"}
            scroll.step.side_effect = step
            scroll.ensure_origin.return_value = (self.seen, True)
            scroll.at_origin.side_effect = lambda seen: pos == 0
            scroll.last_settled = self.seen
            result = self.port.choose(self.run_ctx)
        self.assertIs(result.status, PickerStatus.READY, result)
        self.assertEqual(result.summary.swipes, moves.count("next"))
        self.port.on_settled({"detail": {"fuel": result.candidate.fuel}})
        return result.candidate.vehicle_id, moves

    def test_three_ds_rounds_then_dry_rotate_and_refuel(self):
        self.assertFalse(LootCarPolicy().preferred(self.ds))
        self.assertEqual(self.choose((replace(self.ds, fuel=3),), (self.dry,), (self.dry,)), ("ds", []))
        self.assertFalse(self.port._absent_priority)
        for fuel in (2, 1):
            self.assertEqual(self.choose((replace(self.ds, fuel=fuel),)), ("ds", []))
        self.assertIn("ds", self.port._drained)
        self.assertEqual(self.choose((replace(self.ds, fuel=0), _cand("zl1", stars=2, x=700))), ("zl1", []))
        self.port.host.clock.sleep(60 * 60)
        self.assertEqual(self.choose((self.ds, _cand("ktm", score=1560, x=700))), ("ktm", []))
        self.assertNotIn("ktm", self.port._absent_priority)
        self.assertNotIn("ds", self.port._drained)

    def test_ktm_on_second_screen_only_needs_a_swipe_when_first_is_dry(self):
        second = (_cand("ktm", score=1560),)
        self.assertEqual(self.choose((self.ds,), second), ("ds", []))
        self.assertEqual(self.choose((self.dry,), second), ("ktm", ["next"]))
        self.assertEqual(self.port._absent_priority, set())

    def test_lancer_fallback_needs_no_rewind(self):
        lancer = _cand("lancer", stars=1, score=481)
        self.assertEqual(self.choose((lancer,), (replace(self.dry, score=2200),)), ("lancer", []))
        self.assertEqual(self.choose((lancer,)), ("lancer", []))

    def test_uncertain_scan_does_not_teach_absence(self):
        unknown = replace(self.dry, vehicle_id="unknown", title=None, uncertain=True)
        self.assertEqual(self.choose((unknown,), (self.ds,)), ("ds", ["next"]))
        self.assertFalse(self.port._absent_priority)

    def test_rank_only_tail_stops_search_but_never_authorizes_a_tap(self):
        high = replace(_cand("dry", fuel=0, playable=False, x=700), vehicle_id=None, title=None,
                       score=2200, max_score=None, uncertain=True, reason="identity_unknown")
        self.assertEqual(self.choose((high, self.ds)), ("ds", []))
        self.assertEqual(self.port._absent_priority, {"ktm", "leaf", "zl1"})
        self.assertEqual(self.choose((self.ds,)), ("ds", []))

    def test_explicit_first_choice_wins_over_full_stars_on_later_pages(self):
        first = (_cand("lancer", score=1300), _cand("ktm", stars=2, x=700))
        self.assertEqual(self.choose(first, (self.dry,), (_cand("leaf"),)), ("ktm", []))

    def test_fresh_eligibility_aliases_and_same_screen_preference(self):
        scan = ScanSummary(0, True, False, False, 0)
        policy = LootCarPolicy(absent_ids=frozenset({"KTM X-Bow GTX", "rc"}))
        self.assertEqual(policy.decide((self.ds,), scan), (PolicyAction.PICK, self.ds, "priority:ds"))
        self.assertEqual(policy.decide((self.ds, _cand("zl1")), scan)[1].vehicle_id, "zl1")
        self.assertEqual(policy.decide((self.ds, _cand("leaf")), scan)[1].vehicle_id, "leaf")
        dry = tuple(replace(self.dry, vehicle_id=k, title=k) for k in ("ktm", "leaf"))
        self.assertEqual(LootCarPolicy().decide((*dry, self.ds), scan)[1], self.ds)
        self.assertIsNone(policy.decide((replace(self.ds, uncertain=True),), scan)[1])


class ProgressTests(unittest.TestCase):
    def test_safe_concise_round_events(self):
        lines, clock = [], VirtualClock()
        log = _EngineProgressReporter(lines.append, 5, clock=clock.monotonic)
        log("job_start", name="daily.loot")
        log("gallery_swipe", sent=True)
        log("gallery_swipe", sent=True)
        clock.sleep(2.1)
        log("gallery_swipe", sent=True)
        for control, label in (("预览赛事卡1", "秘密"), ("战利品卡片", "秘密"), ("战利品入口", "领取"),
                               ("战利品入口", "进入"), ("秘密", "秘密")):
            log("press", page="daily_gallery", control=control, label=label)
        log("press", page="loot_hub", control="选车")
        for i in range(3):
            log("picker_step", action="scroll_next", swipes=i)
        log("picker_step", action="scroll_prev")
        for _ in range(2):
            log("choice", choice="ready", model="ds", fuel=5, capacity=6, score=1476, swipes=2)
        log("press", control="发车", effect="start_race")
        log("dispatch", control="发车", verdict="hold")
        self.assertNotIn("正式发车", "".join(lines))
        log("dispatch", control="发车", verdict="sent")
        log("state", name="drive")
        log("drive", outcome="finished")
        log("press", page="solo_result", control="继续")
        log("loot_booked", race_coins=4200)
        log("loot_progress", rounds_settled=1, coins_earned=4200)
        log("end", kind="finished", result="round")
        log("job_end", kind="finished", result="round")
        log("job", name="daily.loot")
        log("choice", choice="ready", model="秘密", fuel="秘密", capacity=6, score="秘密", swipes="秘密")
        log("choice", choice="unsure", reason="秘密")
        log("job_end", kind="failed", result="秘密")
        self.assertTrue(all(s.startswith("[车辆战利品] ") and len(s) <= 38 for s in lines), lines)
        text = "\n".join(lines)
        self.assertNotIn("秘密", text)
        for part in ("定位战利品", "领取未结", "确认入口", "进入车库", "向右", "向左", "第 3 页", "DS",
                     "油 5/6", "评分 1476", "滑动2次", "正式发车", "接管", "冲线", "结算完成", "+4,200",
                     "第 2/5 局", "待复核"):
            self.assertEqual(text.count(part), 1, text)
        self.assertEqual(text.count("横滑搜索"), 2)

    def test_real_journal_bridge_and_mirror_deduplication(self):
        with TemporaryDirectory() as tmp:
            lines = []
            session = AndroidHostSession(Path(__file__).resolve().parents[2], Path(tmp), log_fn=lines.append,
                                         supports_multitouch=True,
                                         capture_fn=lambda: np.zeros((720, 1280, 3), np.uint8))
            log = Journal(session.storage.debug_dir / "engine" / "journal.jsonl")
            log("job", name="classic")

            def run(*args):
                log("job", name="daily.loot")
                log("press", page="loot_hub", control="选车")
                session.port.capture()
                self.assertIn("进入车库", lines[-1])
                log("choice", choice="ready", model="ds", fuel=4, capacity=6)
                session._emit_log("[车辆战利品] 已选 DS，油量 4/6，正在核对发车条件")
                log("loot_progress", rounds_settled=1, coins_earned=8400)
                log("end", kind="finished", result="round")
                session._emit_log("[车辆战利品] 第 1 局已结算，金币 +8400")
                log("job_end", kind="finished", result="goal")
                return "completed"

            with patch("ma9_agent.engine.bridge.run_android_bridged_task", side_effect=run), \
                    patch("ma9_agent.engine.bridge.gray_engine_enabled", return_value=True):
                self.assertEqual(session._run_daily_loot(dict(mode="race", rounds=5), 0), "completed")
            self.assertIsNone(session._progress)
            self.assertEqual(len(lines), 4, lines)
            self.assertTrue(all(s.startswith("[车辆战利品]") for s in lines))
            self.assertIn("累计金币 +8,400", lines[-1])

    def test_other_modes_preview_and_unknown_income(self):
        for job, label in (("classic", "多人上"), ("series.trial", "多人中"), ("daily.condition", "每日赛事"),
                           ("daily.hunt", "每日赛事"), ("daily.cups", "每日赛事")):
            lines = []
            log = _EngineProgressReporter(lines.append, None, preview=True)
            log("job", name=job)
            log("press", control="选车")
            log("dispatch", control="发车", verdict="sent")
            log("job_end", kind="finished", result="preview")
            self.assertEqual(len(lines), 2)
            self.assertTrue(all(s.startswith(f"[{label}]") and "发车" not in s for s in lines))
        lines = []
        log = _EngineProgressReporter(lines.append, -1)
        log("job", name="daily.loot")
        log("loot_progress", coins_earned=1234, unknown_coin_rounds=1)
        log("job_end", kind="finished", result="round")
        self.assertEqual(lines[-1], "[车辆战利品] 第 1 局结算完成")
