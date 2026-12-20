"""Shared Android race guards exercised without a device, network or player config."""
import time
from types import SimpleNamespace
from unittest.mock import patch
import shutil

import numpy as np

from test_mp_runtime import ROOT, IsolatedMPTest, _FakeContext, _FakeController
from test_mp_event_runtime import intro, details, word
from ma9_agent.device_port import ReceiptOverlay, StoragePaths
from ma9_agent.gauntlet_guard import Halt, Sample
from ma9_agent.mp_event_pool import Event
from ma9_agent.mp_event_runtime import EventSession, verify_anchors
from ma9_agent.mp_event_screen import read_event_lobby, _intro_button
from ma9_agent.mp_event_selection import Listing, detail_car
from ma9_agent.mp_result_screen import ResultObservation, _finish_identity
from ma9_agent.mp_runtime import run_mp_repeatable_loop, _enter_car_list_from_intro
from ma9_agent.mp_workflows import _series_catalog


class MobileRacingTests(IsolatedMPTest):
    def test_split_storage_no_profile_no_writes_to_bundle(self):
        base = self.outputs["stats_path"].parent
        bundle, data = base / "bundle", base / "data"
        ctx = _FakeContext(_FakeController())
        ctx.storage = StoragePaths.android(bundle_root=bundle, data_root=data)
        ctx.tasker.stopping = True
        data.mkdir()
        for rel in ("generated/vehicle_catalog.json", "generated/all_261_strategies_v2.json",
                    "sources/国服_a9mmgj_top.csv", "sources/multiplayer_tracks.json"):
            target = bundle / "data" / rel.replace("国服_a9mmgj_top", "cn_max_rank_catalog")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / "data" / rel, target)
        original = {p: p.stat().st_mtime_ns for p in bundle.rglob("*")}
        catalog = _series_catalog(ctx, data)
        for mode in (None, Event.TRIAL, Event.WEEKEND):
            series = EventSession(mode, bundle) if mode else None
            if series:
                self.assertGreater(len(series.catalog), 100)
            report = run_mp_repeatable_loop(ctx, bundle, catalog, series=series, emit_gui_log=False)
            self.assertEqual(report["status"], "stopped")
            self.assertFalse(report["starts_race"])
        self.assertEqual(len(list((data / "debug").rglob("summary.json"))), 3)
        for invalid in (dict(max_rounds=2), dict(upload_race_tape_enabled=True),
                        dict(stats_path=bundle / "debug/forbidden.json"), dict(idle_recovery=True)):
            with self.assertRaises(ValueError):
                run_mp_repeatable_loop(ctx, data, catalog, **invalid)
        self.assertEqual(original, {p: p.stat().st_mtime_ns for p in bundle.rglob("*")})
        self.assertEqual(ctx.tasker.controller.actions, [])

    def test_host_requires_one_confirmed_result_and_no_spend(self):
        from ma9_agent.android_host import AndroidHostSession, PHASE2_LOCKED_TASK_IDS
        data = self.outputs["stats_path"].parent
        host = AndroidHostSession(ROOT, data, supports_multitouch=True)
        no_touch = AndroidHostSession(ROOT, data)
        def run(owner, **opts):
            return owner._run_multiplayer(opts, time.monotonic())
        if "multiplayer" in PHASE2_LOCKED_TASK_IDS:
            self.assertEqual(host.run_task("multiplayer", {"mode": "race"}).status, "phase2_locked")
        for invalid in ({"mode": "continuous"}, {"refill": True}, {"allow_weak": True}, {"event": "event"},
                        {"rounds": True}, {"rounds": 2}, {"upload_race_tape_enabled": True}):
            with self.assertRaises(ValueError):
                run(host, **invalid)
        self.assertEqual(run(no_touch, mode="race").status, "shizuku_required")
        preview = dict(status="dry_run_ready", stats=dict(start_operations=0),
                       rounds=[dict(detail_check=dict(fuel_cur=2))])
        stats = dict(start_operations=1, matches_completed=1, balance_confidence="sampled",
                     blue_tokens_spent=0, rating_delta=-3, milestone_score_latest=121)
        row = dict(status="completed", start_attempted=True, start_sent=True, entered=True,
                   race_finished=True, result_confirmed=True, settled=True, returned=True,
                   result_evidence=["result_screen"])
        report = dict(status="completed", completed_rounds=1, rounds=[row], stats=stats)
        with patch("ma9_agent.navigation.recover_navigation", return_value=True) as nav, \
             patch("ma9_agent.mp_workflows._series_catalog", return_value=object()), \
             patch("ma9_agent.mp_workflows.run_batches") as classic, \
             patch("ma9_agent.mp_workflows.run_series") as series:
            for event in ("classic", "trial", "weekend"):
                runner = classic if event == "classic" else series
                runner.return_value = preview
                self.assertEqual(run(host, event=event).status, "completed")
                self.assertTrue(nav.call_args.kwargs["menu_only"])
                if event == "classic":
                    self.assertFalse(runner.call_args.kwargs["allow_start_race"])
                    self.assertFalse(runner.call_args.kwargs["allow_rank_fallback"])
                else:
                    self.assertFalse(runner.call_args.args[2].live)
                runner.return_value = report
                result = run(host, event=event, mode="race")
                self.assertEqual(result.status, "completed")
                self.assertIn("评级 -3", result.summary)
                self.assertIn("里程碑 121", result.summary)
                if event == "classic":
                    self.assertEqual(runner.call_args.kwargs["stop_rule"], "series_full")
                    self.assertEqual(runner.call_args.kwargs["max_rounds"], 1)
                else:
                    self.assertTrue(runner.call_args.args[2].live)
                    self.assertFalse(runner.call_args.args[2].allow_weak)
                    self.assertFalse(runner.call_args.args[2].repeat)
                for invalid in (dict(stats=dict(stats, blue_tokens_spent=5)), dict(rounds=[row, row]),
                                dict(rounds=[dict(row, returned=False)]), dict(rounds=[dict(row, result_evidence=[])]),
                                dict(stats=dict(stats, balance_confidence="unknown"))):
                    runner.return_value = dict(report, **invalid)
                    self.assertFalse(run(host, event=event, mode="race").ok)

    def test_ranked_duel_spend_and_start_boundaries(self):
        from ma9_agent.gauntlet_daily_fsm import (
            GauntletActionKind as Action, GauntletDailyPolicy, GauntletObservation,
            GauntletScreenState as Screen, GauntletStepDecision, ranked_attack_boundary,
        )
        from dataclasses import replace
        opts = dict(mode="sandbag_daily", ranked_attack_only=True, confirmed_only=True,
                    inspect_only=False, allow_start_race=True, one_race=True)
        live = GauntletDailyPolicy(**opts)
        self.assertFalse(live.prefer_revenge)
        for key in ("allow_coin_refresh", "allow_ticket_fill", "daily_blue_tickets",
                    "allow_submit_qualification", "snipe_submit_now", "defense_only",
                    "refresh_per_attack", "control_score_after_3_wins"):
            with self.assertRaises(ValueError):
                GauntletDailyPolicy(**opts, **{key: True})
        board = GauntletObservation(Screen.CHALLENGE_OPPONENTS, "board", gloves_cur=0, gloves_max=22,
                                    tickets_cur=5, tickets_max=5, refresh_button_text="免费刷新")
        decision = GauntletStepDecision(Action.CHALLENGE_OPPONENT, "challenge", board.screen,
                                         metadata={"chosen_opponent": {"confirmed_sandbagger": True}})
        def verify(obs=board, action=decision, *, live=True, debit=None, count=5):
            ranked_attack_boundary(obs, action, live=live, debit=debit, owned_count=count)
        verify()
        for change in (dict(gloves_cur=22), dict(tickets_cur=None), dict(tickets_cur=0),
                       dict(tickets_max=6), dict(screen=Screen.QUALIFICATION_SETUP)):
            with self.assertRaises(Halt):
                verify(replace(board, **change))
        for change in (dict(live=False), dict(debit=[5, 4]), dict(count=4)):
            with self.assertRaises(Halt):
                verify(**change)
        for action in (Action.REFRESH_OPPONENTS, Action.SUBMIT_QUALIFICATION, Action.TRIGGER_REVENGE,
                       Action.ADVANCE_BO5_NEXT_RACE, Action.SUBMIT_DEFENSE_TIME, Action.CLAIM_DAILY_CHEST):
            with self.assertRaises(Halt):
                verify(action=replace(decision, action=action))
        squad = replace(board, screen=Screen.ATTACK_SQUAD, tickets_cur=4)
        first = replace(decision, screen=squad.screen, action=Action.START_ATTACK_RACE,
                        metadata=dict(series_kind="attack", race_slot=1, strategies=[{}]*5))
        verify(squad, first, debit=[5, 4])
        for debit in (None, [5, 3], [4, 3], [5, 5]):
            with self.assertRaises(Halt):
                verify(squad, first, debit=debit)
        with self.assertRaises(Halt):
            verify(squad, replace(first, metadata=dict(first.metadata, race_slot=2)), debit=[5, 4])

    def test_duel_stops_before_qualification_or_existing_match(self):
        from ma9_agent.gauntlet_daily_fsm import (
            GauntletDailyPolicy, GauntletObservation, GauntletScreenState, run_gauntlet_daily_loop)
        from ma9_agent.android_host import AndroidHostSession
        base = self.outputs["stats_path"].parent
        ctx = _FakeContext(_FakeController())
        ctx.storage = StoragePaths.android(bundle_root=ROOT, data_root=base)
        frame = np.full((802,1280,3), 30, np.uint8)
        policy = GauntletDailyPolicy(mode="sandbag_daily", ranked_attack_only=True, confirmed_only=True,
                                    inspect_only=True)
        for name in ("QUALIFICATION_INTRO", "QUALIFICATION_RESULTS", "REVENGE_LOG", "ATTACK_SQUAD"):
            page = GauntletObservation(getattr(GauntletScreenState, name), "blocked")
            with patch("ma9_agent.gauntlet_daily_fsm.observe_gauntlet_screen", return_value=page):
                summary = run_gauntlet_daily_loop(ctx, policy, capture_fn=lambda _: frame,
                            ocr_fn=lambda *_: [], budget_root=base/"config", evidence_dir=base/"guards")
                self.assertEqual(summary.status, "stop_safety_blocked", summary)
                self.assertFalse(summary.coin_refreshes_used)
                self.assertEqual(ctx.tasker.controller.actions, [])
        host = AndroidHostSession(ROOT, base, supports_multitouch=True)
        with patch("ma9_agent.navigation.recover_navigation") as nav:
            result = host._run_gauntlet({"mode":"race"}, time.monotonic())
            self.assertEqual(result.status, "skipped")
            for key in ("refill", "refresh", "allow_auto_select_fallback", "allow_submit_qualification"):
                with self.assertRaises(ValueError):
                    host._run_gauntlet({key:True}, time.monotonic())
            nav.assert_not_called()

    def test_overlay_cleans_gap_persists_for_receipt_and_restores_on_error(self):
        calls = []
        ctx = SimpleNamespace(set_overlay_stealth=lambda value: calls.append(value) or True)
        overlay = ReceiptOverlay(ctx, calls.append)
        self.assertIsNone(overlay.gap("old", lambda: "clean", lambda fresh: self.assertEqual(fresh, "clean")))
        self.assertEqual(calls, [True, .08, False])
        calls.clear()
        def lost():
            raise RuntimeError("stop")
        with self.assertRaisesRegex(RuntimeError, "stop"):
            overlay.gap("old", lost, lambda _: "receipt:rewards")
        self.assertEqual(calls, [True, .08, False])
        calls.clear()
        self.assertEqual(overlay.gap("old", lambda: "clean", lambda f: "receipt:" + f), "receipt:clean")
        self.assertTrue(overlay.hide())
        self.assertEqual(calls, [True, .08])
        overlay.restore()
        overlay.restore()
        self.assertEqual(calls, [True, .08, False])
        calls.clear()
        self.assertEqual(overlay.gap("old", lambda: "clean", lambda _: "bo5_receipt"), "bo5_receipt")
        self.assertTrue(overlay.hidden)
        overlay.restore()
        self.assertEqual(calls, [True, .08, False])
        desktop = ReceiptOverlay(object(), self.fail)
        self.assertEqual(desktop.gap("pc", self.fail, lambda f: f), "pc")

    def test_multiplayer_intro_and_first_run_follow_bottom(self):
        for width, height in ((1280, 720), (1280, 802), (1280, 853), (1280, 960), (1600, 720)):
            dx, dy = width - 1280, height - 720
            for event in Event:
                for ranked in (False, True):
                    with self.subTest(size=(width, height), event=event, ranked=ranked):
                        original, rows = intro(event, 40 if ranked else 0, ranked)
                        img = np.full((height, width, 3), 30, np.uint8)
                        img[:410, :1280] = original[:410]
                        img[510+dy:, :760] = original[510:, :760]
                        img[510+dy:, 960+dx:] = original[510:, 960:]
                        for row in rows:
                            if row["box"][1] > 500:
                                row["box"][1] += dy
                                if row["box"][0] >= 960:
                                    row["box"][0] += dx
                        parsed = read_event_lobby(rows, img, event)
                        self.assertTrue(_intro_button(img))
                        self.assertIsNotNone(parsed)
                        self.assertEqual(parsed.unranked, not ranked)
                        self.assertEqual(parsed.milestone_score, 40 if ranked else 0)
                        conflict = rows + [word("999", 342, 570+dy)]
                        self.assertIsNone(read_event_lobby(conflict, img, event).milestone_score)
                        series = EventSession(event, ROOT)
                        series.guard = SimpleNamespace(wait=lambda _: None, tap=self.fail)
                        series._entry_read = lambda _: Sample(img, conflict, 1234, 22345)
                        with self.assertRaisesRegex(Halt, "event_intro_unverified"):
                            series._intro()
                        img[625+dy:675+dy, 1000+dx:1220+dx] = 0
                        self.assertFalse(_intro_button(img))
            ctx = _FakeContext(_FakeController())
            with patch("ma9_agent.mp_runtime.selected_league", return_value=1):
                _enter_car_list_from_intro(ctx, intro_frame=img, capture_fn=lambda _: img, sleep=lambda _: None)
            self.assertEqual(ctx.tasker.controller.actions, [("click", 1110+dx, 650+dy)])

    def test_event_fuel_and_price_and_touchdrive_use_current_frame(self):
        listing = Listing("agil", "Zenvo Aurora Agil", "A", 4393, 4393, 4, 4, (100, 195, 454, 227), True)
        for width, height in ((1280, 720), (1280, 802), (1280, 960), (1600, 720)):
            dx, dy = width-1280, height-720
            img = np.full((height, width, 3), 30, np.uint8)
            original, rows = details()
            img[:200, :500] = original[:200, :500]
            img[:200, 780+dx:] = original[:200, 780:]
            img[500+dy:, 760+dx:] = original[500:, 760:]
            for row in rows:
                x, y, _, _ = row["box"]
                if y > 450:
                    row["box"][1] += dy
                if x > 760:
                    row["box"][0] += dx
                elif row["text"] == "4/4":
                    row["box"][0] += dx//2
            def verify(words):
                return detail_car(Sample(img, words, None, None), listing, lambda _: None)
            with self.subTest(size=(width, height)):
                self.assertEqual(verify(rows).fuel, 4)
                for token in ("解锁", "购买", "补充燃油", "开始25", "升星"):
                    try:
                        self.assertIsNone(verify(rows+[word(token, 1090+dx, 650+dy)]))
                    except Halt:
                        pass
                with self.assertRaises(Halt):
                    verify(rows+[word("0/4", 541+dx//2, 666+dy)])
                self.assertIsNone(verify([r for r in rows if r["text"] != "TOUCHDRIVE"]))

    def test_result_uses_player_row_and_fresh_stable_panel(self):
        for width, height in ((1280, 720), (1280, 802), (1280, 960), (1600, 720)):
            dy = height - 720
            frame = np.full((height, width, 3), 20, np.uint8)
            words = [word("获胜者", 215, 340), word("00:50.001", 320, 364),
                     word("你的排名", 57, 575+dy), word("你的用时", 280, 615+dy),
                     word("第3", 55, 625+dy), word("01:02.789", 285, 650+dy)]
            self.assertEqual(_finish_identity(words, frame=frame), ("第3", "01:02.789"))
            result = ResultObservation.read(words, frame=frame)
            self.assertTrue(result.standings and result.confirmed)
            self.assertEqual(result.values, {"finish_rank": 3, "race_time": "01:02.789"})
            reward = ResultObservation.read([word("比赛奖励", 200, 70), word("4,200", 180, 565+dy)], frame=frame)
            self.assertEqual(reward.values["coins_earned"], 4200)
            verify_anchors(frame.copy(), frame, [], "standings")
            fresh = frame.copy()
            fresh[615+dy:685+dy, 75:461] = 180
            with self.assertRaises(Halt):
                verify_anchors(fresh, frame, [], "standings")
            with self.assertRaises(Halt):
                verify_anchors(frame[:-1], frame, [])
