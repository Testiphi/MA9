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

    @staticmethod
    def hunt_records(source):
        name = "A Demo"
        core = dict(price=2, tickets=6, balance=[88, 123456])
        rows = [dict(event="hub", title=name, goals=[], **core),
                dict(event="hunt_resources", car=name, fuel=4, capacity=5, **core),
                dict(event="authorized_start", car=name, fuel=4, unlimited_fuel=False, **core),
                dict(event="tap", action=f"开赛 {name} · 2 票"),
                dict(event="loading_map", city="a", track="b", conflict=False),
                dict(event="drive", status="finished_race", track="a/b", reason="screen:result"),
                dict(event="time", seconds=41.283),
                *(dict(event="tap", action=k) for k in ("result", "reward", "decline")),
                dict(event="tape", settled=False, tape_id=f"hunt-{source}-1"),
                dict(event="stopped", reason="未确认图纸红币图标或奖励页有其他消费提示")]
        return [dict(row, elapsed=i + (42 if i >= 5 else 0)) for i, row in enumerate(rows)]

    def test_cup_joined_token_needs_live_card_and_two_digit_reads(self):
        from ma9_agent.daily_events import DailyEvents
        from ma9_agent import daily_event_screen
        s = object.__new__(DailyEvents)
        s.frame = np.zeros((802,1280,3), np.uint8)
        s.vehicles = {}
        s.ctx = None
        def row(t, box, score=.99):
            return dict(text=t, box=box, confidence=score)
        rows = [row("稀有卡牌", [596,219,88,29]), row("图纸", [690,253,58,26]),
                row("x1", [675,275,70,34]), row("交易价格：", [594,531,86,30])]
        def observe(card=(625,"20"), *, left=613, score=.76, extra=(), digits=("20","20")):
            s.rows = rows+[row("£20", [left,555,55,28], score), *extra]
            s.text = "".join(r["text"] for r in s.rows)
            answers = iter(digits)
            s.reader = SimpleNamespace(read=lambda ctx, frame, roi, **kw:[row(next(answers), roi)])
            return s._cup_prize_card(verified_card=card)
        with patch.object(daily_event_screen, "identify", return_value="Demo"), \
                patch("ma9_agent.currency_guard.red_trade_icon", return_value=625):
            self.assertEqual(observe(), ("Demo","稀有卡牌","1","20"))
            for args in (dict(card=None), dict(card=(625,"2")), dict(card=(621,"20")),
                         dict(score=.90), dict(left=608), dict(digits=("20","2")),
                         dict(extra=[row("£20",[613,555,55,28])]), dict(extra=[row("购买",[45,40,55,28])]),
                         dict(extra=[row("确认",[45,40,55,28])]), dict(extra=[row("£3",[45,40,55,28])])):
                with self.subTest(args=args), self.assertRaises(RuntimeError):
                    observe(**args)

    def test_pending_cup_binds_tape_map_three_goals_and_single_race(self):
        from ma9_agent.daily_events import pending_cup_reward, pending_hunt_reward
        from copy import deepcopy
        records = self.hunt_records("id")
        goals = [dict(car=name, done=0, total=n, tokens=t) for name,n,t in (
            ("Glickenhaus 004C",1,155), ("Ginetta G60",2,75), ("BMW i8 Roadster",2,60))]
        del records[1]
        records[0].update(title="D", price=1, goals=goals, schedule="酒店大道")
        records[1].update(price=1, car=goals[2]["car"])
        records[2].update(action="开赛 BMW i8 Roadster · 1 票")
        records[3].update(track="酒店大道",source="loading_ocr")
        records.insert(4,dict(event="cup_map", expected="酒店大道", actual="酒店大道",
                              matches=True, elapsed=records[3]["elapsed"]))
        records[5].update(track="a/酒店大道")
        records[-2].update(tape_id="cup-id-1")
        before, timer = pending_cup_reward(records, "id", "D")
        self.assertEqual((before.title,before.price,before.goals[2].tokens,timer), ("D",1,60,"00:41.283"))
        with self.assertRaises(RuntimeError):
            pending_hunt_reward(records,"id")
        with self.assertRaises(RuntimeError):
            pending_cup_reward(records,"id","C")
        for i,change in ((0,dict(goals=goals[:2])),(1,dict(car="other")),(1,dict(price=2)),
                         (3,dict(source="schedule")),(4,dict(matches=False)),(4,dict(expected="other")),
                         (5,dict(status="unknown")),(-2,dict(tape_id="cup-other-1")),
                         (-1,dict(reason="other"))):
            modified = deepcopy(records)
            modified[i].update(change)
            with self.assertRaises(RuntimeError):
                pending_cup_reward(modified,"id","D")
        for extra in ("authorized_start", "tap", "race_receipt", "refill", "reconnect"):
            with self.assertRaises(RuntimeError):
                pending_cup_reward(records+[dict(event=extra,elapsed=records[-1]["elapsed"])],"id","D")

    def test_pending_hunt_requires_single_authorization_and_original_stop(self):
        from ma9_agent.daily_events import pending_hunt_reward
        rows = self.hunt_records("id")
        self.assertEqual(pending_hunt_reward(rows, "id")[1], "00:41.283")
        for changed in (rows + [rows[2]], rows + [dict(event="race_receipt")],
                        rows + [dict(event="tap", action="prize")], rows[1:], rows[::-1],
                        [*rows[:2], dict(rows[2], tickets=7), *rows[3:]]):
            with self.assertRaises(RuntimeError):
                pending_hunt_reward(changed, "id")
        with self.assertRaises(RuntimeError):
            pending_hunt_reward(rows, "other")

    def test_hunt_rejects_nonfinite_time_wrong_taps_and_other_interventions(self):
        from ma9_agent.daily_events import pending_hunt_reward
        rows = self.hunt_records("id")
        broken = []
        for index, fields in ((1, {"fuel": True}), (1, {"capacity": 2}), (2, {"price": 0}),
                              (2, {"balance": [True, 123456]}), (3, {"elapsed": 0}),
                              (4, {"city": ""}), (5, {"elapsed": float("nan")}),
                              (6, {"seconds": float("inf")}), (-2, {"settled": True})):
            copy = list(rows)
            copy[index] = dict(copy[index], **fields)
            broken.append(copy)
        for event in ("refill_reserved", "tap", "swipe", "reconnect", "account_conflict"):
            broken.append([*rows[:4], dict(event=event, action="prize", elapsed=rows[3]["elapsed"]), *rows[4:]])
        for event in ("refill_read", "account_conflict", "tap"):
            broken.append([dict(event=event, action="开赛 A Demo · 2 票", elapsed=0), *rows])
        swapped = rows[:]
        swapped[3], swapped[4] = dict(rows[4], elapsed=3), dict(rows[3], elapsed=4)
        broken.append(swapped)
        updated = [*rows[:-1], dict(rows[-1], frame=43)]
        saved = dict(event="observation", elapsed=60, frame=43)
        broken.extend([updated + [dict(saved, frame=44)], updated + [saved, saved]])
        for i, case in enumerate(broken):
            with self.subTest(case=i), self.assertRaises(RuntimeError):
                pending_hunt_reward(case, "id")
        self.assertEqual(pending_hunt_reward(updated + [saved], "id")[1], "00:41.283")

    def test_resume_host_pairs_the_original_hunt_once_and_writes_only_data(self):
        from ma9_agent.daily_events import DailyEvents, Hub
        from ma9_agent.android_host import AndroidHostSession
        from datetime import datetime, timedelta
        import json

        directory = self.outputs["stats_path"].parent
        bundle, data = directory / "bundle", directory / "data"
        catalog = "data/generated/vehicle_catalog.json"
        (bundle / catalog).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / catalog, bundle / catalog)
        snapshot = {p: p.stat().st_mtime_ns for p in bundle.rglob("*")}
        now = datetime.now()
        source = (now-timedelta(seconds=125)).strftime("android-%Y%m%d-%H%M%S-%f")
        report = (now-timedelta(seconds=65)).strftime("%Y%m%d-%H%M%S-%f_daily_events.json")
        trace = self.hunt_records(source)
        taps, stealth = [], []
        image = np.full((802, 1280, 3), 25, np.uint8)
        host = AndroidHostSession(
            bundle, data, capture_fn=lambda: image, ocr_fn=lambda *args: [],
            tap_fn=lambda *pt: taps.append(pt) or True, sleep_fn=lambda _: None,
            overlay_stealth_fn=stealth.append)
        root = host.storage.debug_dir
        events = root / "daily_events" / source / "events.jsonl"
        events.parent.mkdir(parents=True)
        raw = "".join(json.dumps(r)+"\n" for r in trace)
        events.write_text(raw, "utf8")
        evidence = root / "android_runs" / report
        evidence.parent.mkdir(parents=True)
        receipt = dict(task_id="daily_events", ok=False, status="safety_stopped", elapsed_s=60.,
                       stop_reason=trace[-1]["reason"])
        evidence.write_text(json.dumps(receipt), "utf8")
        options = dict(event="hunt", mode="settle", rounds=0)

        def read(session, delay):
            session.n += 1
            session.frame = image
            session.rows = [dict(text="交易价格：", confidence=.99, box=[595, 532, 87, 27]),
                            dict(text="A Demo", confidence=.99, box=[544, 489, 160, 24])]
        after = Hub("A Demo", 2, 5, (88, 123956), ())
        with patch.object(DailyEvents, "read", read), \
                patch.object(DailyEvents, "trade_prize", return_value=(((625, "40"),), (1156, 740))), \
                patch.object(DailyEvents, "observe_hub", return_value=after):
            result = host.run_task("daily_events", options)
            self.assertTrue(result.ok, result.summary)
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.report["resumed_from"], source)
            self.assertEqual(result.report["settlement"],
                             dict(tickets_used=2, tickets_left=5, coins=500, time="00:41.283"))
            self.assertFalse(host.run_task("daily_events", options).ok)
        self.assertEqual(stealth, [True, False])
        self.assertEqual(len(taps), 1)
        self.assertEqual(events.read_text("utf8"), raw)
        self.assertEqual(json.loads(evidence.read_text("utf8")), receipt)
        self.assertEqual(snapshot, {p: p.stat().st_mtime_ns for p in bundle.rglob("*")})
        path, = (root/"daily_events_recovery").glob("*/events.jsonl")
        records = [json.loads(l) for l in path.read_text("utf8").splitlines()]
        self.assertEqual([r["action"] for r in records if r["event"] == "tap"], ["prize"])
        self.assertEqual([r["event"] for r in records if "receipt" in r["event"]], ["race_receipt"])
        self.assertNotIn("authorized_start", [r["event"] for r in records])

    def test_hunt_crash_recovery_cross_checks_both_sides_of_the_marker(self):
        from ma9_agent.android_host import _checked_hunt_marker
        from datetime import datetime
        import json

        root = self.outputs["stats_path"].parent
        source = "android-20260104-110000-000000"
        stamp = "20260104-110215-000000"
        now = datetime(2026, 1, 4, 11, 5)
        key = "android-20260104-110300-000000"
        marker = _checked_hunt_marker(root, source, stamp, now)
        marker.write_text(key, "utf8")
        with self.assertRaises(RuntimeError):
            _checked_hunt_marker(root, source, stamp, now)
        path = root / "daily_events_recovery" / key / "events.jsonl"
        path.parent.mkdir(parents=True)
        head = dict(event="resume_hunt", source=source, already_continued=False)
        action = dict(event="tap", action="prize")

        def save(*rows):
            path.write_text("".join(json.dumps(r)+"\n" for r in rows), "utf8")
        for records in ([head], [head, action, action], [head, dict(action, action="reward")],
                        [head, action, dict(event="stopped", reason="tap failed")],
                        [head, action, dict(event="race_receipt")], [dict(head, source="other"), action]):
            save(*records)
            with self.assertRaises(RuntimeError):
                _checked_hunt_marker(root, source, stamp, now)
        save(head, action)
        self.assertEqual(_checked_hunt_marker(root, source, stamp, now), marker)
        marker.unlink()
        with self.assertRaises(RuntimeError):
            _checked_hunt_marker(root, source, stamp, now)

    def test_hunt_continue_never_replays_and_preserves_overlay(self):
        from ma9_agent.daily_events import DailyEvents, Hub
        from unittest.mock import Mock
        s = object.__new__(DailyEvents)
        s.log = self.outputs["stats_path"].parent
        mark = s.log / "hunt.continued"
        before = Hub("A Demo", 2, 6, (88, 123456), ())
        s.record, s.save, s.check, s.tap = Mock(), Mock(), Mock(), Mock()
        s.frame = np.zeros((802, 1280, 3), np.uint8)
        s.rows = [dict(text="交易价格：", confidence=.99, box=[595, 532, 87, 27]),
                  dict(text="A Demo", confidence=.99, box=[544, 489, 160, 24])]
        toggles = []
        s.ctx = SimpleNamespace(set_overlay_stealth=lambda flag: toggles.append(flag) or True)
        s.trade_prize = Mock(return_value=(((625, "40"),), (1156, 740)))
        s.observe_hub = Mock(return_value=before)
        def move(delay):
            s.frame[:] = 255-s.frame
        s.read = move
        with self.assertRaises(RuntimeError):
            s.resume_hunt_reward(before, "source", mark)
        s.tap.assert_not_called()
        self.assertFalse(mark.exists())
        s.read = Mock()
        for _ in range(2):
            self.assertEqual(s.resume_hunt_reward(before, "source", mark), before)
        s.tap.assert_called_once_with(1156, 740, "prize")
        self.assertEqual(toggles, [True, False]*3)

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

    def test_mobile_series_never_retries_or_falls_back_to_low_rank(self):
        from ma9_agent.mp_workflows import SeriesSettings, run_series
        data = self.outputs["stats_path"].parent
        ctx = _FakeContext(_FakeController())
        ctx.storage = StoragePaths.android(ROOT, data)
        with patch("ma9_agent.mp_workflows.run_batches") as run:
            for goal in (Event.TRIAL, Event.WEEKEND):
                for mode in ("preview", "single"):
                    run_series(ctx, ROOT, SeriesSettings(goal, mode, False))
                    options = run.call_args.kwargs
                    self.assertEqual(options["max_rounds"], 1)
                    self.assertEqual(options["max_consecutive_errors"], 0)
                    self.assertEqual(options["allow_start_race"], mode == "single")
                    self.assertEqual(options["auto_enable_td"], mode == "single")
                    self.assertFalse(options["series"].allow_weak)
                    self.assertEqual(options["series"].limit, 6000 if goal is Event.TRIAL else 3000)
                    self.assertEqual(options["series"].slot_root, data)
                    for key in ("repeat", "rotate_on_empty", "idle_recovery", "allow_rank_fallback",
                                "allow_lower_league_fallback", "upload_race_tape_enabled"):
                        self.assertFalse(options[key])
                for mode, weak in (("idle", False), ("single", True), ("continuous", False)):
                    with self.assertRaises(ValueError):
                        run_series(ctx, ROOT, SeriesSettings(goal, mode, weak))
        self.assertEqual(ctx.tasker.controller.actions, [])

    def test_full_score_inspection_cannot_grant_a_later_start(self):
        from ma9_agent.android_host import _FullScorePreview
        with self.assertRaises(ValueError):
            _FullScorePreview("weekend")
        for event, score in (("classic", 34000), ("trial", 6000)):
            preview = _FullScorePreview(event)
            self.assertEqual(preview.limit, score)
            self.assertFalse(hasattr(preview, "consume"))
            for sent, starts in ((True, 0), (False, 1), (False, 0)):
                with self.assertRaises(RuntimeError):
                    preview.verify({"start_sent": sent}, {"start_operations": starts})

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
        stats = dict(session_id="verified", coins_earned=1250, start_operations=1,
                     matches_completed=1, balance_confidence="sampled",
                     blue_tokens_spent=0, rating_delta=-3, milestone_score_latest=121)
        row = dict(status="completed", start_attempted=True, start_sent=True, entered=True,
                   race_finished=True, result_confirmed=True, settled=True, returned=True,
                   result_evidence=["result_screen"])
        report = dict(status="completed", completed_rounds=1, rounds=[row], stats=stats)
        with patch("ma9_agent.navigation.recover_navigation", return_value=True) as nav, \
             patch("ma9_agent.mp_workflows._series_catalog", return_value=object()), \
             patch("ma9_agent.mp_workflows.run_batches") as classic, \
             patch("ma9_agent.mp_workflows.run_series") as series:
            for reason in ("event_absent", "event_ended"):
                def missing(*args, **kwargs):
                    kwargs["report"]["destination"] = reason
                    return True
                nav.side_effect = missing
                stopped = run(host, mode="race", event="weekend")
                self.assertEqual(stopped.status, "skipped")
                self.assertEqual(stopped.report["phase"], reason)
                classic.assert_not_called()
                series.assert_not_called()
            nav.side_effect = None
            for was_sent, attempted, count in ((False, False, 0), (True, False, 0),
                                               (False, True, 0), (False, False, 1)):
                host.context.event_start_attempted = attempted
                series.return_value = dict(status="event_screen_changed", stats=dict(start_operations=count),
                                           rounds=[dict(pre_input_blocked=True, start_attempted=True,
                                                        start_sent=was_sent)])
                declined = run(host, event="trial", mode="race")
                self.assertEqual(declined.status, "safety_stopped")
                self.assertEqual(declined.report["start_sent"], was_sent)
                self.assertEqual("未点开始" in declined.summary, not (was_sent or attempted or count))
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
                                dict(stats=dict(stats, blue_tokens_spent=False)), dict(completed_rounds=True),
                                dict(stats=dict(stats, matches_completed=True)), dict(stats=dict(stats, session_id="")),
                                dict(stats=dict(stats, coins_earned=-1)), dict(rounds=[dict(row, start_attempted=False)]),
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

    def test_ranked_entry_unavailable_is_read_only_and_recorded(self):
        import json
        from test_mp_event_runtime import screen
        from ma9_agent.android_host import AndroidHostSession, PHASE2_PILOT_TASK_IDS
        from ma9_agent.gauntlet_daily_fsm import (
            GauntletDailyPolicy, run_gauntlet_daily_loop, observe_gauntlet_screen, GauntletScreenState)
        from ma9_agent.mp_closed import ended_right_card
        base = self.outputs["stats_path"].parent
        ctx = _FakeContext(_FakeController())
        ctx.storage = StoragePaths.android(bundle_root=ROOT, data_root=base)
        f, words = screen(np.zeros((720,1280,3),np.uint8), ("多人",795,657), ("10天09小时",497,90),
                          ("幽灵系列赛",497,420), ("世界系列赛",497,455))
        f[630:685,690:810] = 252
        policy = GauntletDailyPolicy(mode="sandbag_daily", ranked_attack_only=True, confirmed_only=True,
                                     inspect_only=True)
        self.assertIn("gauntlet", PHASE2_PILOT_TASK_IDS)
        for state in ("stop_event_ended","stop_unranked"):
            frame = f.copy()
            if state == "stop_event_ended":
                frame[507:548,667:899] = (0,217,245)
                rows = words+[word("赛事结束",783,90),word("奖励已就绪",783,484),word("领取",783,527)]
                self.assertEqual(ended_right_card(frame,rows),2)
                for veto in ("确认","领取","6元","购买","重连"):
                    self.assertIsNone(ended_right_card(frame,rows+[word(veto,340,255,.04)]))
                captures = iter((frame, f, frame, frame))
            else:
                rows = words+[word("01天12小时",783,90),word("未取得排名",783,243),
                              word("对决",783,414),word("赛区V",783,448)]
                captures = iter((frame,frame))
            summary = run_gauntlet_daily_loop(ctx,policy,capture_fn=lambda _:next(captures),
                       ocr_fn=lambda *_:rows,budget_root=base/"config",evidence_dir=base/"guards",
                       sleep=lambda _:None)
            self.assertEqual(summary.status,state,summary)
            self.assertEqual(summary.history[0]["reads"],4 if state=="stop_event_ended" else 2)
            self.assertEqual(summary.coin_refreshes_used,0)
            self.assertFalse(ctx.tasker.controller.actions)
            host = AndroidHostSession(ROOT,base,supports_multitouch=True)
            with patch("ma9_agent.navigation.recover_navigation",return_value=True), \
                 patch("ma9_agent.gauntlet_daily_fsm.run_gauntlet_daily_loop",return_value=summary), \
                 patch.object(host,"_probe_live_account_conflict",side_effect=[True,False,False]), \
                 patch("ma9_agent.android_host.handle_account_conflict_reconnect",return_value=(True,"reconnected")) as retry:
                result = host.run_task("gauntlet", {"mode":"preview","event":"ranked","account_conflict_policy":"30m"})
            self.assertEqual(result.status,"skipped",result)
            self.assertEqual(retry.call_args.args[2],"30m")
            self.assertEqual(result.report["conflict_policy"],"30m")
            log = base/"debug/gauntlet"/result.report["session"]/"events.jsonl"
            report = json.loads(log.read_text(encoding="utf8").splitlines()[-1])
            self.assertEqual((report["phase"],report["races"],report["refreshes"]),(state,[],0))
        for words in ([word("D级杯",120,140),word("单人奖励",810,202),word("排名奖励",1080,202),
                       word("比赛",1080,654),word("00:38.482",590,654)],
                      [word("挑战限时",1159,142),word("领取",1080,543),word("多人",798,654),
                       word("每日",588,656),word("赛季",380,656),word("单人",1214,660)]):
            self.assertEqual(observe_gauntlet_screen(words,frame=f).screen, GauntletScreenState.UNKNOWN)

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
