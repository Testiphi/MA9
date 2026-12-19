"""Offline two-ended garage traversal with actual card parsing and gesture logging."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))
from tools.audit_duel_position import model
from attack_replay import AttackReplay, Job
from test_duel_slot_selection import title_row
from test_gauntlet_runtime_hooks import _challenge_5map_ocr
from ma9_agent import duel_vehicle_runtime as garage
from ma9_agent.duel_attack_lineup import AttackSlotRunner, LineupBlocked
from ma9_agent.duel_position import CarRank, DuelPositionIndex, ReverseProbe, load_position_index
from ma9_agent.gauntlet_daily_fsm import GauntletDailyMode, GauntletDailyPolicy, run_gauntlet_daily_loop
from ma9_agent.gauntlet_runtime_hooks import AttackLineupHookState, make_attack_lineup_hook


def vehicle(i):
    return {"id": str(i), "class": "A" if i < 32 else "B", "title": f"Atlas Meteor {i:03}"}


CATALOG = [vehicle(i) for i in range(36)]
INDEX = DuelPositionIndex({
    r["id"]: CarRank(r["class"], 4500, 4400 - 20 * i) for i, r in enumerate(CATALOG)
})


class IndexTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.scan = "b" * 32
        self.folder = self.root / "output/user-garage" / self.scan
        self.folder.mkdir(parents=True)
        self.args = dict(account_label="fixture", scan_id=self.scan)
        csv = self.root / "data/sources/国服_a9mmgj_top.csv"
        csv.parent.mkdir(parents=True)
        csv.write_text("title,score,class,stars_symbol\nAtlas Meteor 000,4500,A,★★★★★\n", "utf8")
        self.write("effective-catalog.json", dict(schema_version=1, vehicles=CATALOG))
        sha = hashlib.sha256((self.folder / "effective-catalog.json").read_bytes()).hexdigest()
        self.write("scan-session.json", dict(**self.args, export_written=True, catalog_sha256=sha))
        self.refs = [dict(source=dict(scan_id=self.scan, native_job_id=i, card=[100, 225, 399, 199]))
                     for i in [1, 2]]
        self.profile = dict(schema_version=1, coverage={}, **self.args, vehicles={
            "0": dict(owned=True, name=vehicle(0)["title"], observations=self.refs, scan_id=self.scan)})
        self.write("garage.json", self.profile)
        self.rows = [dict(**ref, resolution="two_independent_frame_name_support",
                          vehicle_id="0", raw=dict(performance=[3900, 4111])) for ref in self.refs]
        self.write("observation-ledger.json", self.rows)

    def write(self, name, data):
        (self.folder / name).write_text(json.dumps(data), "utf8")

    def test_use_current_not_tier_cap_never_infer_missing_measurement(self):
        def read():
            return load_position_index(self.root, CATALOG, **self.args).cars["0"]
        self.assertEqual(read(), CarRank("A", 4500, 3900))
        for values in ([3900, 3800], [4510, 4510], [3900], [None, None]):
            with self.subTest(values=values):
                self.write("observation-ledger.json",
                           [dict(row, raw=dict(performance=[v, 4111])) for row, v in zip(self.rows, values)])
                self.assertIsNone(read().current)
        self.rows[1]["source"]["scan_id"] = "d" * 32
        self.write("observation-ledger.json", self.rows)
        self.assertIsNone(read().current)

    def test_wrong_account_source_or_catalog_never_silently_uses_default(self):
        self.assertFalse(load_position_index(self.root, CATALOG).cars)
        for args in [dict(account_label="other", scan_id=self.scan), dict(scan_id=self.scan),
                     dict(account_label="fixture"), dict(garage_path=self.folder / "garage.json", **self.args)]:
            with self.assertRaises(ValueError):
                load_position_index(self.root, CATALOG, **args)
        with self.assertRaises(InterruptedError):
            load_position_index(self.root, CATALOG, stopping=lambda: True, **self.args)
        with self.assertRaises(ValueError):
            load_position_index(self.root, [dict(vehicle(0), title="another")], **self.args)
        self.write("effective-catalog.json", {})
        with self.assertRaises(ValueError):
            load_position_index(self.root, CATALOG, **self.args)

    def test_ownership_only_config_does_not_import_an_unrelated_scan(self):
        config = self.root / "config/garage.json"
        config.parent.mkdir()
        config.write_text(json.dumps(dict(schema_version=1, coverage={}, vehicles={
            "1": dict(name=vehicle(1)["title"], owned=True)})), "utf8")
        self.assertEqual(set(load_position_index(self.root, CATALOG).cars), {"1"})
        self.assertEqual(set(load_position_index(self.root, CATALOG, **self.args).cars), {"0"})

    def test_scan_cannot_import_legacy_stars_or_another_vehicle_scan_id(self):
        self.profile["vehicles"]["0"]["stars"] = 5
        self.write("garage.json", self.profile)
        self.assertEqual(load_position_index(self.root, CATALOG, **self.args).star_maps(), ({}, {}))
        self.profile["vehicles"]["0"]["scan_id"] = "c" * 32
        self.write("garage.json", self.profile)
        with self.assertRaises(ValueError):
            load_position_index(self.root, CATALOG, **self.args)
        self.profile["vehicles"]["0"]["scan_id"] = self.scan
        self.write("garage.json", self.profile)
        session = json.loads((self.folder / "scan-session.json").read_bytes())
        self.write("scan-session.json", dict(session, export_written="false"))
        with self.assertRaises(ValueError):
            load_position_index(self.root, CATALOG, **self.args)

    def test_scan_star_evidence_is_bound_to_ledger_and_never_promotes_a_tier(self):
        csv = self.root / "data/sources/国服_a9mmgj_top.csv"
        csv.write_text("title,score,class,stars_symbol,max_stars,star_1_rank,star_2_rank,"
                       "star_3_rank,star_4_rank,star_5_rank\n"
                       "Atlas Meteor 000,4500,A,★★★★★,5,2000,3000,3500,4111,4500\n", "utf8")

        def read(rows):
            self.write("observation-ledger.json", rows)
            digest = hashlib.sha256((self.folder / "observation-ledger.json").read_bytes()).hexdigest()
            self.write("garage.json", dict(self.profile, observation_ledger_sha256=digest))
            return load_position_index(self.root, CATALOG, **self.args)

        index = read(self.rows)
        self.assertEqual(index.cars["0"], CarRank("A", 4500, 3900))
        self.assertEqual(index.star_maps(), ({}, {}))
        covered = [dict(r, star_occlusion="countdown",
                        raw=dict(r["raw"], card=r["source"]["card"], owned="owned",
                                 explicit_state="normal", explicit_flags=[]))
                   for r in self.rows]
        index = read(covered)
        self.assertEqual(index.cars["0"], CarRank("A", 4500, 3900, tier_hint=4))
        self.assertEqual(index.star_maps(), ({}, {"0": 4}))
        rows = [dict(r, star_band=[4, 5]) for r in self.rows]
        index = read(rows)
        self.assertEqual(index.cars["0"], CarRank("A", 4500, 3900, band_stars=4))
        self.assertEqual(index.star_maps({"0": 3}), ({"0": 3}, {}))
        self.assertEqual(index.star_maps({"0": True, "1": 3}), ({}, {"0": 4}))
        self.assertEqual(index.checked_stars("0", 3, 5), 3)
        for args in [("0", 4, 6), ("0", True, 5), ("0", 6, 5), ("1", 4, 5)]:
            self.assertIsNone(index.checked_stars(*args))
        for problem in ([rows[0], rows[0]], [rows[0], self.rows[1]], [rows[0], covered[1]],
                        [covered[0], self.rows[1]], [covered[0], covered[0]],
                        [rows[0], dict(rows[1], star_band=[3, 5])],
                        [dict(r, star_band=[3, 5]) for r in rows],
                        [dict(r, star_band=[4, 6]) for r in rows],
                        [dict(r, raw=dict(performance=[3900, 4111], conflicts=["badge"])) for r in rows]):
            with self.subTest(rows=problem):
                self.assertEqual(read(problem).star_maps(), ({}, {}))
        self.write("observation-ledger.json", rows)
        with self.assertRaises(ValueError):
            load_position_index(self.root, CATALOG, **self.args)

    def test_sparse_non_contiguous_or_missing_detail_stars_are_not_reusable(self):
        frame = np.zeros((720, 1280, 3), np.uint8)
        for i in range(5):
            frame[95, 180+24*i] = (5, 220, 235)
        self.assertEqual(garage._detail_stars(frame), (5, 5))
        self.assertFalse(garage._confirmed_star_row(frame, 5, 5))
        for i in range(5):
            x = 180+24*i
            frame[90:103, x-6:x+7] = (5, 220, 235) if i < 2 else (123, 124, 122)
        self.assertEqual(garage._detail_stars(frame), (2, 5))
        self.assertTrue(garage._confirmed_star_row(frame, 2, 5))
        self.assertFalse(garage._confirmed_star_row(frame, 3, 5))
        for value in [(0, 0, 0), (5, 220, 235)]:
            frame[95, 180+24*3] = value
            self.assertEqual(garage._detail_stars(frame), (None, None))


class PositionUI(AttackReplay):
    """Eight A pages followed by B. Tab B lands on the first four B cars."""

    def __init__(self, target="29", mode="ok"):
        super().__init__(CATALOG)
        self.target = target
        self.mode = mode
        self.page = "garage"
        self.offset = 0
        self.touch = []
        self.releases = 0
        self.opened = []
        self.tabs = []
        self.reads = 0
        self.card_points = {}

    def post_click(self, x, y):
        if self.page in ("lineup", "detail"):
            return super().post_click(x, y)
        self.clicks.append((x, y))
        if y == 103:
            self.tabs.append(x)
            self.page = "list"
            self.offset = 32 if x == garage.CLASS_X["B"] else 0
            self.reads = 0
        elif self.page == "list" and (x, y) in self.card_points:
            # Only the tapped coordinate determines the detail and return car.
            self.target = self.card_points[x, y]
            self.opened.append(self.target)
            self.page = "detail"
        else:
            self.unexpected.append((x, y))
        return Job()

    def post_touch_down(self, x, y, contact=0):
        self.touch = [(x, y)]
        return Job()

    def post_touch_move(self, x, y, contact=0):
        self.touch.append((x, y))
        if self.mode == "stop":
            self.tasker.stopping = True
        return Job(self.mode != "touch_failed")

    def post_touch_up(self, contact=0):
        self.releases += 1
        direction = -1 if self.touch[0][0] < self.touch[-1][0] else 1
        self.swipes.append(direction)
        if self.mode != "stalled" or direction > 0:
            stride = 2 if self.mode == "overlap" else 4
            self.offset = max(0, min(32, self.offset + stride * direction))
        self.reads = 0
        return Job()

    def capture(self, ctx):
        if self.page != "list":
            frame = super().capture(ctx)
            if self.page == "detail":
                self.rows[1]["text"] = str(INDEX.cars[self.target].current)
            return frame
        self.frames += 1
        self.reads += 1
        self.frame = np.zeros((720, 1280, 3), np.uint8)
        self.frame[:55] = (165, 145, 108)
        self.rows = [title_row("车辆选择", box=(62, 73, 140, 28))]
        ids = list(range(self.offset, self.offset + 4))
        if self.offset == 0 and self.mode == "forward_changed" and self.reads == 3:
            ids[-1] = 4
        if self.offset == 32:
            if self.mode == "order":
                ids.reverse()
            if self.mode == "recheck" and self.reads == 3:
                ids[3] = 30
            if self.mode == "popup" and self.reads == 3:
                self.rows.append(title_row("补充门票"))
            if self.mode == "lost":
                self.rows[0]["text"] = "挑战"
        self.card_points = {}
        for j, i in enumerate(ids):
            left, top = 100 + j // 2 * 431, 168 + (j % 2) * 227
            score = INDEX.cars[str(i)].current
            if self.mode == "upgraded" and i == 32:
                score += 14
            if self.mode == "move" and str(i) == self.target and self.reads == 3:
                left += 42
            self.rows.extend([
                title_row("Atlas", box=(left + 4, top + 156, 78, 22)),
                title_row(f"Meteor {i:03}", box=(left + 4, top + 182, 140, 22)),
                title_row(str(score), box=(left + 20, top + 33, 94, 20)),
            ])
            self.card_points[left + 185, top + 105] = str(i)
        return self.frame

    def run(self, *, index=INDEX, max_pages=25, hint=None):
        runner = AttackSlotRunner(
            self, catalog=CATALOG, owned=set(self.catalog), scan_fn=garage.scan,
            capture_fn=self.capture, ocr_fn=self.ocr, sleep=lambda _: None, max_pages=max_pages,
            evidence_dir=None, position_index=index)
        runner.trace.append({})
        with patch.object(garage, "wait_or_stop", return_value=None), patch(
                "ma9_agent.mp_control.cancellable_sleep", return_value=lambda _: None):
            return runner.scan(self, "A", CATALOG, target_id=self.target, choose=False,
                               max_pages=max_pages, page_hint=hint)


class PositionTest(unittest.TestCase):
    def test_stop_during_daily_screen_ocr_never_enters_lineup_hook(self):
        ui = PositionUI()
        ui.page = "lineup"
        def read(*_args):
            ui.tasker.stopping = True
            return _challenge_5map_ocr(ready=False)
        result = run_gauntlet_daily_loop(
            ui, GauntletDailyPolicy(mode=GauntletDailyMode.SANDBAG_DAILY, max_steps=1),
            strategy_data=json.loads((ROOT / "data/generated/duel_mea_strategy.json").read_bytes()),
            capture_fn=ui.capture, ocr_fn=read, sleep=lambda _: self.fail("unexpected wait"),
            attack_lineup_hook=lambda *_args: self.fail("unexpected selection after Stop"))
        self.assertEqual((result.status, result.stop_reason), ("stopped", "tasker_stopping"))
        self.assertEqual(ui.frames, 1)
        self.assertEqual(ui.clicks, [])

    def test_daily_loop_both_directions_to_verified_lineup_without_play(self):
        strategy = json.loads((ROOT / "data/generated/duel_mea_strategy.json").read_bytes())
        targets = ["29", "5", "24", "2", "28"]
        def choose(tracks, *_args, **_kw):
            slots = [dict(slot=i, vehicle_id=vid, outcome="pending", track=dict(big=big, small=small))
                     for i, (vid, (big, small)) in enumerate(zip(targets, tracks), 1)]
            return dict(plans=[dict(slots=slots)])

        for mode in ("ok", "upgraded", "popup", "stop", "blue_drop"):
            with self.subTest(mode=mode), TemporaryDirectory() as folder:
                ui = PositionUI(target=None, mode=mode)
                ui.page = "lineup"
                state = AttackLineupHookState()

                def capture(ctx):
                    frame = ui.capture(ctx)
                    if mode == "blue_drop":
                        frame[15:46, 645:676] = (232, 124, 18)
                        frame[9, 11] = (ui.frames, 123, 187)
                    return frame

                def outer_ocr(*_args):
                    rows = _challenge_5map_ocr(ready=len(ui.assigned) == 5)
                    if mode == "blue_drop":
                        rows.append(title_row("32,919+", box=(695, 14, 92, 30)))
                    return rows

                def inner_ocr(ctx, frame, roi):
                    rows = ui.ocr(ctx, frame, roi)
                    if mode == "blue_drop" and roi == (0, 0, 1280, 720):
                        rows.append(title_row("32,918+", box=(695, 14, 92, 30)))
                    return rows

                hook = make_attack_lineup_hook(
                    planner=SimpleNamespace(plan_td_auto_first=choose), vehicle_catalog=CATALOG,
                    owned_ids=INDEX.cars.keys(), position_index=INDEX, state=state,
                    capture_fn=capture, ocr_fn=inner_ocr, sleep=lambda _: None, evidence_dir=folder)
                with patch.object(garage, "wait_or_stop", return_value=None), patch(
                        "ma9_agent.mp_control.cancellable_sleep", return_value=lambda _: None):
                    result = run_gauntlet_daily_loop(
                        ui, GauntletDailyPolicy(mode=GauntletDailyMode.SANDBAG_DAILY, max_steps=3,
                                                allow_start_race=False, allow_coin_refresh=False),
                        strategy_data=strategy, attack_lineup_hook=hook,
                        capture_fn=capture, sleep=lambda _: None, ocr_fn=outer_ocr, evidence_dir=folder)
                self.assertFalse(ui.unexpected)
                self.assertEqual(result.coin_refreshes_used, 0)
                self.assertFalse(any(step.get("starts_race") for step in result.history))
                if mode in ("popup", "blue_drop"):
                    self.assertEqual(result.status, "stop_safety_blocked")
                    self.assertTrue(result.guard["stage"].startswith("attack_"))
                    saved, = Path(folder).glob("*/frame.png")
                    np.testing.assert_array_equal(cv2.imdecode(np.frombuffer(saved.read_bytes(), np.uint8), 1),
                                                  ui.frame)
                    if mode == "blue_drop":
                        self.assertEqual(result.guard["blue_tokens_decrease"], [32919, 32918])
                        self.assertEqual((ui.frames, ui.clicks), (2, []))
                        continue
                    self.assertEqual(result.stop_reason, "spend_or_refill_prompt")
                if mode in ("popup", "stop"):
                    self.assertEqual(result.status, "stopped" if mode == "stop" else "stop_safety_blocked")
                    if mode == "stop":
                        self.assertEqual(result.stop_reason, "tasker_stopping")
                        self.assertEqual(state.failed_reason, "stopped")
                    self.assertEqual(result.steps, 1)
                    self.assertFalse(ui.opened)
                    self.assertEqual(len(ui.clicks), 2)
                    self.assertEqual(ui.releases, int(mode == "stop"))
                    continue
                self.assertEqual(result.status, "stop_dry_run_ready", state.to_dict())
                self.assertEqual(result.steps, 2)
                self.assertEqual(ui.opened, targets)
                self.assertEqual(ui.assigned, dict(enumerate(targets, 1)))
                self.assertEqual(ui.clicks.count((1139, 658)), 5)
                self.assertEqual(len(state.assigned_slots), 5)
                for report in state.slot_reports:
                    self.assertEqual(report["after"]["expanded_slot"], report["slot"])
                    self.assertEqual(report["after"]["vehicle_id"], report["vehicle_id"])
                if mode == "upgraded":
                    self.assertEqual(state.slot_reports[0]["positioning"]["fallback"], "score_changed")
                    self.assertNotIn(-1, ui.swipes)
                else:
                    self.assertIn(-1, ui.swipes)
                    self.assertIn(1, ui.swipes)

    def test_same_target_fewer_swipes_with_observed_boundary(self):
        regular, guided = PositionUI(), PositionUI()
        old = regular.run(index=None)
        new = guided.run()
        for ui, report in [(regular, old), (guided, new)]:
            self.assertEqual(report["status"], "detail_verified", report)
            self.assertEqual(ui.opened, ["29"])
            self.assertEqual(ui.unexpected, [])
            self.assertNotIn((1139, 658), ui.clicks)
        self.assertEqual(regular.swipes, [1] * 7)
        self.assertEqual(guided.swipes, [-1])
        self.assertLess(guided.frames, regular.frames)
        self.assertEqual(new["positioning"]["hit_page"], 2)
        self.assertEqual(new["positioning"]["estimated_ordinal"], 30)

    def test_walk_back_two_pages_only_while_scores_support_direction(self):
        ui = PositionUI("24")
        report = ui.run()
        self.assertEqual(report["status"], "detail_verified")
        self.assertEqual(ui.swipes, [-1, -1])
        self.assertEqual(ui.opened, ["24"])

    def test_overlap_keeps_global_limit_and_does_not_skip_a_column(self):
        ui = PositionUI("24", mode="overlap")
        report = ui.run()
        self.assertEqual(report["status"], "detail_verified")
        self.assertEqual(ui.swipes, [-1] * 4)
        self.assertEqual(ui.opened, ["24"])
        for stride in (2, 4):
            counts = model(INDEX, stride=stride)
            self.assertEqual(counts["guided_hits"], 36)
            self.assertEqual(counts["regular_hits"], 36)
            self.assertLess(counts["guided_swipes"], counts["regular_swipes"])

    def test_stale_forward_fingerprint_also_blocks_swipe(self):
        ui = PositionUI("9", mode="forward_changed")
        self.assertEqual(ui.run()["status"], "fingerprint_changed")
        self.assertEqual(ui.swipes, [])
        self.assertEqual(ui.opened, [])

    def test_legacy_hint_does_not_authorize_gestures(self):
        ui = PositionUI("2")
        report = ui.run(hint=20)
        self.assertEqual(report["status"], "detail_verified")
        self.assertEqual(ui.swipes, [])
        self.assertEqual(ui.tabs, [garage.CLASS_X["A"]])
        self.assertEqual(report["fast_forward_swipes"], 0)

    def test_changed_order_stalled_swipe_and_stale_index_fall_back_once(self):
        for mode, reason in [("order", "order_changed"), ("upgraded", "score_changed"),
                             ("stalled", "repeated_fingerprint"), ("recheck", "fingerprint_changed")]:
            with self.subTest(mode=mode):
                ui = PositionUI(mode=mode)
                report = ui.run()
                self.assertEqual(report["status"], "detail_verified", report)
                self.assertEqual(report["positioning"]["fallback"], reason)
                self.assertEqual(ui.tabs, [garage.CLASS_X["B"], garage.CLASS_X["A"]])
                self.assertEqual(ui.swipes.count(-1), int(mode == "stalled"))
                self.assertEqual(ui.opened, ["29"])
                self.assertEqual(ui.unexpected, [])

    def test_fallback_never_resets_global_budget(self):
        ui = PositionUI(mode="upgraded")
        report = ui.run(max_pages=4)
        self.assertEqual(report["status"], "page_limit")
        self.assertEqual(report["pages"], 4)
        self.assertFalse(report["scan_complete"])
        self.assertEqual(ui.opened, [])
        self.assertEqual(len(ui.swipes), 2)

    def test_bad_landing_and_card_drift_never_click(self):
        for mode, status in [("lost", "selection_lost"), ("move", "card_changed"),
                             ("touch_failed", "swipe_failed")]:
            with self.subTest(mode=mode):
                ui = PositionUI(mode=mode)
                self.assertEqual(ui.run()["status"], status)
                self.assertEqual(ui.opened, [])
                self.assertEqual(ui.tabs, [garage.CLASS_X["B"]])
                self.assertEqual(ui.unexpected, [])

    def test_popup_and_stop_even_in_middle_of_drag(self):
        ui = PositionUI(mode="popup")
        with self.assertRaises(LineupBlocked):
            ui.run()
        self.assertEqual(ui.swipes, [])
        self.assertEqual(ui.opened, [])
        ui = PositionUI(mode="stop")
        with self.assertRaisesRegex(LineupBlocked, "stopped"):
            ui.run()
        self.assertEqual(ui.releases, 1)
        self.assertEqual(len(ui.touch), 2)
        self.assertEqual(len(ui.clicks), 1)
        self.assertEqual(ui.opened, [])

    def test_no_reverse_without_rank_support_or_adjacent_grade(self):
        nominal = DuelPositionIndex({vid: CarRank(r.grade, r.top, None) for vid, r in INDEX.cars.items()})
        self.assertEqual(nominal.estimate("29", "A", 25)["direction"], "forward")
        only_a = DuelPositionIndex({vid: r for vid, r in INDEX.cars.items() if r.grade == "A"})
        self.assertEqual(only_a.estimate("29", "A", 25)["direction"], "forward")
        for target, grade, pages in [("1", "A", 25), ("29", "A", 3), ("29", "S", 25),
                                     ("absent", "A", 25)]:
            self.assertEqual(INDEX.estimate(target, grade, pages)["direction"], "forward")
        with self.assertRaisesRegex(ValueError, "different garage"):
            make_attack_lineup_hook(planner=None, vehicle_catalog=CATALOG, owned_ids={"29"},
                                    position_index=INDEX)

    def test_reverse_probe_rejects_ambiguous_or_overshot_page(self):
        info = INDEX.estimate("29", "A", 25)
        def cards(*ids):
            return [dict(vehicle=dict(id=str(i)), performance=[INDEX.cars[str(i)].current],
                         **{"class": INDEX.cars[str(i)].grade}) for i in ids]
        for rows, clipped, reason in [
            (cards(32), [], "insufficient_anchors"),
            (cards(32, 32), [], "repeated_fingerprint"),
            (cards(32, 33), cards(29), "target_clipped"),
            (cards(24, 25), [], "target_range_crossed"),
            (cards(33, 32), [], "order_changed"),
            ([dict(r, clipped=True) for r in cards(32, 33)], [], "unexpected_card"),
        ]:
            probe = ReverseProbe(INDEX, "A", "29", info)
            self.assertEqual(probe.inspect(rows, clipped), reason)
        probe = ReverseProbe(INDEX, "A", "29", info)
        self.assertEqual(probe.inspect(cards(32, 33), []), "reverse")
        self.assertEqual(probe.inspect(cards(33, 34), []), "no_reverse_progress")
