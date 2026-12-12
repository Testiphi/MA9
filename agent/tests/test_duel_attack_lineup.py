"""Replay the challenge route without an emulator, payment, ticket or race."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from attack_replay import AttackReplay
from test_duel_slot_selection import title_row
from ma9_agent import duel_vehicle_runtime as garage
from ma9_agent.duel_attack_lineup import FULL
from ma9_agent.gauntlet_daily_fsm import GauntletObservation, GauntletScreenState
from ma9_agent.gauntlet_runtime_hooks import AttackLineupHookState, make_attack_lineup_hook


CATALOG = [
    dict(id=str(i), title=title, **{"class": "S"}) for i, title in enumerate(
        ["Acura Meteor", "Ferrari Satellite", "Lamborghini Horizon",
         "Bugatti Sunset", "Ginetta Akula", "LEGO Technic Acura Meteor"], 1)
]


def plan_and_observation():
    tracks = [("city", f"map-{n}") for n in range(1, 6)]
    slots = [dict(slot=i, outcome="pending", vehicle_id=str(i), track=dict(big=t[0], small=t[1]))
             for i, t in enumerate(tracks, 1)]
    obs = GauntletObservation(GauntletScreenState.ATTACK_SQUAD, "fixture",
                              attack_snapshot=dict(tracks=tracks, slot_outcomes=["pending"] * 5))
    return dict(plans=[dict(slots=slots)]), obs


class AttackTest(unittest.TestCase):
    def run_replay(self, ui, *, real=False, observation=None, plan=None, **kwargs):
        default, obs = plan_and_observation()
        self.state = AttackLineupHookState()
        opts = ui.options()
        if real:
            def scan(ctx, cls, catalog, **options):
                ui.target = options["target_id"]
                ui.scans.append(options)
                return garage.scan(ctx, cls, catalog, **options)
            opts.update(scan_fn=scan)
        opts.update(kwargs)
        hook = make_attack_lineup_hook(
            planner=SimpleNamespace(plan_td_auto_first=lambda *a, **kw: plan or default),
            vehicle_catalog=CATALOG, owned_ids=ui.catalog.keys(), state=self.state, **opts)
        def wait(ctx, seconds):
            if ctx.tasker.stopping:
                raise RuntimeError("stopped")
            ui.hook("garage_wait")
            if ctx.tasker.stopping:
                raise RuntimeError("stopped")
        with patch.object(garage, "wait_or_stop", side_effect=wait):
            ok = hook(ui, observation or obs, None)
        self.assertEqual(ui.unexpected, [])
        self.assertFalse(self.state.to_dict()["starts_race"])
        json.dumps(self.state.to_dict())
        return ok

    def test_real_vehicle_scanner_and_same_slot_return_five_times(self):
        ui = AttackReplay(CATALOG, slot=5)
        self.assertTrue(self.run_replay(ui, real=True), self.state.to_dict())
        self.assertEqual(ui.assigned, {i: str(i) for i in range(1, 6)})
        self.assertEqual(len(self.state.assigned_slots), 5)
        self.assertEqual(ui.clicks.count((1139, 658)), 5)
        self.assertEqual(ui.swipes, [])
        self.assertEqual(len(ui.clicks), 25)
        self.assertLess(ui.clicks[0][0], 180)  # slot one was collapsed on the left
        for report in self.state.slot_reports:
            self.assertEqual(report["scan_status"], "assigned")
            self.assertEqual(report["before"]["page_title"], "挑战")
            self.assertEqual(report["after"]["vehicle_id"], report["vehicle_id"])
            self.assertEqual(report["after"]["expanded_slot"], report["slot"])

    def test_already_correct_car_does_not_reenter_and_partial_bo5_skips_results(self):
        ui = AttackReplay(CATALOG)
        ui.assigned[1] = "1"
        plan, obs = plan_and_observation()
        for i, value in [(1, "win"), (3, "loss")]:
            obs.attack_snapshot["slot_outcomes"][i] = value
            plan["plans"][0]["slots"][i]["outcome"] = value
        self.assertTrue(self.run_replay(ui, observation=obs, plan=plan), self.state.to_dict())
        self.assertEqual([s["target_id"] for s in ui.scans], ["3", "5"])
        self.assertEqual(self.state.slot_reports[0]["status"], "already_verified")
        self.assertEqual([s["slot"] for s in self.state.assigned_slots], [1, 3, 5])

    def test_next_input_requires_previous_receipt_to_still_match(self):
        for mode in ("changed_car", "emptied", "changed_slot", "before_expand"):
            with self.subTest(mode=mode):
                ui = AttackReplay(CATALOG)
                reads = []
                def change(event):
                    if event != "capture" or ui.page != "lineup" or len(ui.scans) != 1:
                        return
                    reads.append(ui.slot)
                    # 1-2 are the return receipt. 3-4 precede opening slot 2.
                    if len(reads) != (5 if mode == "before_expand" else 3):
                        return
                    if mode == "changed_car":
                        ui.assigned[1] = "3"
                    elif mode == "emptied":
                        ui.assigned.clear()
                    else:
                        ui.slot = 5
                ui.hook = change
                self.assertFalse(self.run_replay(ui))
                self.assertEqual(len(ui.clicks), 1)
                self.assertEqual(len(ui.scans), 1)
                self.assertEqual(len(self.state.assigned_slots), 1)
                self.assertIn(self.state.failed_reason, ("previous_slot_changed", "expand_changed"))

    def test_visible_vehicle_on_another_slot_is_reserved_until_replaced(self):
        ui = AttackReplay(CATALOG, slot=4)
        ui.assigned[4] = "1"
        self.assertFalse(self.run_replay(ui))
        self.assertEqual(ui.clicks, [])
        self.assertEqual(self.state.failed_reason, "occupied_elsewhere")
        # Changing the current slot really releases its old car, but only
        # after a verified return. It can now be selected in slot two.
        ui = AttackReplay(CATALOG)
        ui.assigned[1] = "2"
        self.assertTrue(self.run_replay(ui))
        self.assertEqual(ui.assigned, {i: str(i) for i in range(1, 6)})

    def test_ticket_change_and_prompt_veto_the_next_input(self):
        for stage, text in (("lineup", "0/5"), ("garage", "门票"), ("detail", "O／5")):
            with self.subTest(stage=stage):
                ui = AttackReplay(CATALOG)
                def change(event):
                    if event == "render" and ui.page == stage:
                        ui.rows.append(title_row(text, box=(910, 94, 75, 28)))
                ui.hook = change
                self.assertFalse(self.run_replay(ui, real=True))
                self.assertEqual(len(ui.clicks), {"lineup": 0, "garage": 1, "detail": 3}[stage])
                self.assertFalse(ui.assigned)
        ui = AttackReplay(CATALOG)
        def fuel(event):
            if event == "render" and ui.page == "list":
                ui.rows.append(title_row("0/5", box=(900, 480, 70, 28)))
        ui.hook = fuel
        self.assertTrue(self.run_replay(ui, real=True))

    def test_no_first_click_without_proof_or_on_changed_geometry(self):
        for failure in ("sibling", "title_low", "both", "empty", "stale", "bad_size",
                        "network", "ticket", "currency", "label", "movement", "unreadable"):
            with self.subTest(failure=failure):
                ui = AttackReplay(CATALOG)
                def change(event):
                    if event == "capture" and (failure == "movement" or failure == "stale" and ui.frames == 3):
                        ui.slot = 2 if ui.slot == 1 else 1
                    if event != "render":
                        return
                    if failure == "sibling":
                        ui.rows[0]["text"] = "资格赛"
                    elif failure == "title_low":
                        ui.rows[0]["confidence"] = .89
                    elif failure == "both":
                        ui.rows.append(dict(ui.rows[1], text="更换车辆"))
                    elif failure == "empty":
                        ui.frame.fill(0)
                    elif failure == "bad_size":
                        ui.frame = ui.frame[:600]
                    elif failure == "unreadable":
                        ui.rows.clear()
                    elif failure == "label":
                        ui.rows[1]["text"] = "开始"
                    elif failure in ("network", "ticket", "currency"):
                        ui.rows.append(title_row(dict(network="网络连接失败", ticket="门票不足",
                                                      currency="是否消耗蓝币")[failure]))
                ui.hook = change
                self.assertFalse(self.run_replay(ui, verify_slot_geometry=False))
                self.assertEqual(ui.clicks, [])
                self.assertEqual(ui.scans, [])

    def test_garage_title_needs_two_consecutive_frames_and_no_second_entry(self):
        for mode in ("missing", "alternating", "weak", "wrong_roi", "conflict"):
            with self.subTest(mode=mode):
                ui = AttackReplay(CATALOG)
                def change(event):
                    if event != "render" or ui.page != "garage":
                        return
                    if mode == "missing" or mode == "alternating" and ui.frames % 2:
                        ui.rows[0]["text"] = "车辆"
                    elif mode == "weak":
                        ui.rows[0]["confidence"] = .5
                    elif mode == "wrong_roi":
                        ui.rows[0]["box"][0] = 540
                    elif mode == "conflict":
                        ui.rows.append(title_row("取消"))
                ui.hook = change
                self.assertFalse(self.run_replay(ui))
                self.assertEqual(len(ui.clicks), 1)
                self.assertEqual(ui.scans, [])
                self.assertLessEqual(ui.frames, 11)

    def test_scanner_claim_alone_is_never_a_completed_slot(self):
        for failure in ("status", "none", "incomplete", "wrong_card", "wrong_detail", "wrong_lineup",
                        "no_recheck", "unverified", "exception"):
            with self.subTest(failure=failure):
                ui = AttackReplay(CATALOG)
                def scan(*args, **kw):
                    result = ui.scan(*args, **kw)
                    if failure == "status":
                        return dict(status="assigned")
                    if failure == "none":
                        return None
                    if failure == "exception":
                        raise ValueError("test")
                    if failure == "unverified":
                        return {"status": "assignment_unverified"}
                    if failure == "incomplete":
                        result["assignment_complete"] = False
                    if failure == "no_recheck":
                        result.pop("detail_rechecked")
                    if failure == "wrong_card":
                        result["selected_card"] = dict(vehicle=dict(id="6"))
                    if failure == "wrong_detail":
                        result["detail_vehicle"] = dict(id="6")
                    if failure == "wrong_lineup":
                        result["lineup_identity"] = dict(vehicle=dict(id="6"))
                    return result
                self.assertFalse(self.run_replay(ui, scan_fn=scan))
                self.assertEqual(len(ui.clicks), 1)
                self.assertEqual(self.state.assigned_slots, [])

    def test_return_must_prove_the_same_slot_and_vehicle_twice(self):
        for failure in ("slot", "title", "wrong", "missing", "unstable", "label", "popup"):
            with self.subTest(failure=failure):
                ui = AttackReplay(CATALOG)
                def corrupt(event):
                    if len(ui.scans) != 2:
                        return
                    if event == "scan" and failure == "slot":
                        ui.slot = 3
                        ui.assigned[3] = "2"
                    if event != "render":
                        return
                    if failure == "title":
                        ui.rows[0]["text"] = "资格赛"
                    elif failure == "wrong":
                        ui.rows[-1]["text"] = CATALOG[0]["title"]
                    elif failure == "missing" or failure == "unstable" and ui.frames % 2:
                        ui.rows.pop()
                    elif failure == "label":
                        ui.rows[1]["text"] = "选择车辆"
                    elif failure == "popup":
                        ui.rows.append(title_row("购买门票"))
                ui.hook = corrupt
                self.assertFalse(self.run_replay(ui))
                self.assertEqual(len(self.state.assigned_slots), 1)
                self.assertEqual(len(ui.scans), 2)
                self.assertEqual(len(ui.clicks), 3)

    def test_stop_cut_at_each_transition_never_leaks_an_input(self):
        for mode in ("start", "capture", "wait", "ocr", "entry", "class", "card",
                     "template", "garage_wait", "assign", "return", "next_slot"):
            with self.subTest(mode=mode):
                ui = AttackReplay(CATALOG)
                cutoff = []
                leaked = []
                def stop(event):
                    if event == "render":  # internal completion of the in-flight capture
                        return
                    if ui.tasker.stopping:
                        leaked.append(event)
                        return
                    clicks = {"entry": 1, "class": 2, "card": 3, "assign": 4, "next_slot": 5}
                    if (event == mode or event == "click" and clicks.get(mode) == len(ui.clicks)
                            or mode == "return" and event == "ocr" and ui.assigned):
                        ui.tasker.stopping = True
                        cutoff.append(len(ui.clicks))
                ui.hook = stop
                if mode == "start":
                    stop("start")
                self.assertFalse(self.run_replay(ui, real=True))
                self.assertEqual(self.state.failed_reason, "stopped")
                self.assertEqual([len(ui.clicks)], cutoff)
                self.assertEqual(ui.swipes, [])
                self.assertEqual(leaked, [])

    def test_consumed_or_invalid_slots_block_the_whole_plan(self):
        for mode in ("used", "played", "wrong_track", "duplicate_slot", "unknown_result",
                     "over", "missing", "wrong_screen", "empty_tickets"):
            with self.subTest(mode=mode):
                ui = AttackReplay(CATALOG)
                plan, obs = plan_and_observation()
                slots = plan["plans"][0]["slots"]
                snap = obs.attack_snapshot
                if mode == "used":
                    snap["round_used_cars"] = ["5"]
                elif mode == "played":
                    snap["slot_outcomes"][4] = slots[-1]["outcome"] = "loss"
                    slots[-1]["vehicle_id"] = "1"
                elif mode == "wrong_track":
                    slots[-1]["track"]["small"] = "another"
                elif mode == "duplicate_slot":
                    slots[-1]["slot"] = 4
                elif mode == "unknown_result":
                    snap["slot_outcomes"][4] = "unknown"
                elif mode == "over":
                    snap["slot_outcomes"][:3] = ["win"] * 3
                elif mode == "missing":
                    snap["tracks"][4] = None
                elif mode == "wrong_screen":
                    obs = GauntletObservation(GauntletScreenState.QUALIFICATION_SETUP, "other")
                else:
                    obs = GauntletObservation(GauntletScreenState.ATTACK_SQUAD, "empty",
                                              tickets_cur=0, attack_snapshot=snap)
                self.assertFalse(self.run_replay(ui, plan=plan, observation=obs))
                self.assertEqual(ui.frames, 0)
                self.assertEqual(ui.clicks, [])

    def test_card_motion_occupied_stars_scores_and_button_all_veto_selection(self):
        for mode in ("shift", "other_car", "purple", "occupied", "rating", "stars", "button",
                     "template", "wrong_vehicle", "second_score", "second_occupied", "dim"):
            with self.subTest(mode=mode):
                ui = AttackReplay(CATALOG)
                reads = dict(list=0, detail=0)
                def corrupt(event):
                    if event != "render" or ui.page not in reads:
                        return
                    reads[ui.page] += 1
                    if ui.page == "list" and reads["list"] == 3:
                        if mode == "shift":
                            for word in ui.rows[1:]:
                                word["box"][0] += 90
                        elif mode == "other_car":
                            ui.rows[1]["text"], ui.rows[2]["text"] = "Ferrari", "Satellite"
                        elif mode == "purple":
                            ui.frame[180, 100:520] = (155, 24, 132)
                    if ui.page != "detail":
                        return
                    second = reads["detail"] > 1
                    if mode == "occupied" or mode == "second_occupied" and second:
                        ui.rows.append(title_row("已被放置", box=(310, 604, 120, 35)))
                    elif mode == "rating" or mode == "second_score" and second:
                        ui.rows[1]["text"] = "3,891/4,000"
                    elif mode == "stars":
                        ui.frame[95, 180] = (120, 120, 120)
                    elif mode == "button":
                        ui.rows[2]["text"] = "开始"
                    elif mode == "template":
                        ui.template_hit = False
                    elif mode == "wrong_vehicle":
                        ui.rows[0]["text"] = CATALOG[-1]["title"]
                    elif mode == "dim":
                        ui.frame[625:690, 1045:1235] = 0
                ui.hook = corrupt
                self.assertFalse(self.run_replay(ui, real=True))
                self.assertNotIn((1139, 658), ui.clicks)
                self.assertEqual(len(ui.scans), 1)
                self.assertEqual(ui.swipes, [])
                self.assertEqual(ui.assigned, {})

    def test_guarded_detail_rejects_ambiguous_rating_or_invalid_select_label(self):
        for mode in ("rival_score", "weak_score", "lost_thousands", "bad_label_score", "outside"):
            with self.subTest(mode=mode):
                ui = AttackReplay(CATALOG)
                def corrupt(event):
                    if mode == "outside" and event == "ocr" and ui.roi == garage.SELECT_BUTTON_ROI:
                        ui.rows[2]["box"] = [1020, 610, 8, 10]  # outside the active control
                    if event != "render":
                        return
                    if ui.page == "list" and mode == "lost_thousands":
                        ui.rows[-1]["text"] = "900"
                    if ui.page != "detail":
                        return
                    if mode == "rival_score":
                        ui.rows.append(title_row("3,801", box=(923, 140, 90, 22)))
                    elif mode == "weak_score":
                        ui.rows[1]["confidence"] = .3
                    elif mode == "bad_label_score":
                        ui.rows[2]["confidence"] = 1.1
                ui.hook = corrupt
                self.assertFalse(self.run_replay(ui, real=True))
                self.assertNotIn((1139, 658), ui.clicks)
                self.assertEqual(ui.assigned, {})

    def test_evidence_write_failure_preserves_guard(self):
        with TemporaryDirectory() as folder:
            file = Path(folder) / "existing"
            file.write_text("preserve")
            ui = AttackReplay(CATALOG)
            ui.fail_click = 1
            self.assertFalse(self.run_replay(ui, evidence_dir=file))
            self.assertEqual(self.state.failed_reason, "click_failed")
            self.assertIn("write_error", self.state.guard)
            self.assertEqual(file.read_text(), "preserve")
            self.assertEqual(len(ui.clicks), 1)

    def test_input_failure_stops_at_the_failed_click(self):
        for i in range(1, 6):
            with self.subTest(i=i):
                ui = AttackReplay(CATALOG, slot=5)
                ui.fail_click = i
                self.assertFalse(self.run_replay(ui, real=True))
                self.assertEqual(len(ui.clicks), i)
                self.assertEqual(self.state.assigned_slots, [])

    def test_guard_keeps_trigger_pixels_and_does_not_recapture(self):
        for stage in ("lineup", "garage", "list", "detail", "after"):
            with self.subTest(stage=stage), TemporaryDirectory() as folder:
                ui = AttackReplay(CATALOG)
                blocked = []
                def overlay(event):
                    if event == "render" and (stage == ui.page or stage == "after" and ui.assigned):
                        ui.rows.append(title_row("蓝币购买门票"))
                        ui.frame[42, 11] = (12, 34, 56)
                        blocked.append((ui.frames, len(ui.clicks)))
                ui.hook = overlay
                self.assertFalse(self.run_replay(ui, real=True, evidence_dir=folder))
                self.assertEqual(blocked, [(ui.frames, len(ui.clicks))])
                record = self.state.guard
                path = Path(folder) / record["case"]
                self.assertEqual(json.loads((path / "report.json").read_bytes())["reason"],
                                 self.state.failed_reason)
                data = np.frombuffer((path / record["frame"]).read_bytes(), np.uint8)
                np.testing.assert_array_equal(cv2.imdecode(data, 1), ui.frame)
                self.assertEqual(self.state.assigned_slots, [])
