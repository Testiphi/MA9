"""No device, wall clock or private account data required."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ma9_agent.basic_cycle import BasicCycle, new_cycle, rating_guard, selection_evidence
from ma9_agent.models import League
from ma9_agent.mp_event_screen import CLASSIC_LIMIT


def sample(event, rating=1234, blue=500, coins=10000, score=None):
    trial = event == "trial"
    league = "职业" if trial else League.PLATINUM.label
    if score is None:
        score = 6000 if trial else CLASSIC_LIMIT
    lobby = dict(league=league, milestone_score=score, rating=rating, on_intro_screen=True,
                 title="固定系列" if trial else None, unranked=False)
    profile = dict(model="TEST", rating=3312)
    card = dict(vehicle_title="TEST", vehicle_id="sample", access="own", rating=3312)
    detail = dict(playable=True, title_match=True, touchdrive_on=True, fuel_cur=3, fuel_max=5,
                  rating=3312, vehicle_id="sample", access="own")
    if not trial:
        detail.update(performance=profile.copy(), model_and_rating_match=True)
    row = dict(lobby=lobby, player_league=league, selection=dict(
        card=card, league=league, status="selected_ready", performance=profile),
        detail_check=detail, final_detail=detail.copy())
    stats = dict(blue_tokens_start=blue, coins_start=coins, start_operations=0)
    return row, stats


class BasicCycleTests(unittest.TestCase):
    def test_unranked_trial_can_only_prove_a_non_racing_check(self):
        row, stats = sample("trial")
        row["lobby"].update(title="试驾挑战", league="小白", unranked=True, rating=None, milestone_score=0)
        row["player_league"] = row["selection"]["league"] = "未排名"
        preview = dict(unranked_preview=True)
        entry = selection_evidence("trial", row, stats, **preview)
        self.assertIsNone(entry["rating"])
        for options in ({},dict(preview,final=True),dict(preview,expected_milestone=6000)):
            with self.assertRaises(RuntimeError):
                selection_evidence("trial",row,stats,**options)
        for bad in (dict(rating=1000), dict(unranked=False), dict(milestone_score=13), dict(title="别的系列")):
            changed = dict(row,lobby=dict(row["lobby"],**bad))
            with self.assertRaises(RuntimeError):
                selection_evidence("trial",changed,stats,**preview)
        check = BasicCycle(self.data,"check","60m")
        result = dict(phase="unranked_preview",event="trial",mode="preview",stats=stats,selection_verified=entry)
        check.accept_mp("trial",result,True)
        self.assertIn("trial",check.blocked)
        self.assertNotIn("trial",check.checks)
        self.assertIsNone(check.active_start)
        self.assertFalse(check.proof_path.is_file())
        check.close()

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.t = 300.
        self.wall = 100000.
        self.gold, self.blue = 10000, 500
        self.index = 0

    def cycle(self, mode, policy="60m", overlay=True, target_races=None):
        return BasicCycle(
            self.data,
            mode,
            policy,
            from_overlay=overlay,
            target_races=target_races,
            clock=lambda: self.t,
            now=lambda: self.wall,
        )

    def take(self, cycle, key):
        rem = cycle.remaining_target()
        expected_rounds = (min(2, rem) if rem is not None else 2) if key == "daily_loot" and not cycle.preview else 1
        task = json.loads(cycle.take_json())
        self.assertEqual(task["params"].get("event", task["task_id"]), key)
        self.assertEqual(task["params"]["max_conflict_reconnects"], 1)
        self.assertEqual(task["params"]["rounds"], expected_rounds)
        return task

    def receive(self, c, report, *, skipped=False, task=None):
        self.index += 1
        report.setdefault("session", str(self.index))
        data = dict(ok=True, task_id=task or ("daily_loot" if c.pending == "daily_loot" else "multiplayer"),
                    status="skipped" if skipped else "completed", report=report)
        return c.accept_json(json.dumps(data))

    def preview(self):
        c = self.cycle("preview")
        for key in ("classic", "trial"):
            self.take(c, key)
            row, stats = sample(key)
            proof = selection_evidence(key, row, stats)
            self.receive(c, dict(mode="preview", event=key, stats=stats, selection_verified=proof))
        self.take(c, "daily_loot")
        self.receive(c, dict(mode="select", rounds_settled=0, log_dir="pre",
                             loot_selection=dict(car="D", tickets=0, fuel=4, blue=500, coins=10000)))
        self.assertTrue(json.loads(c.take_json())["done"])
        c.close()

    def race(self, c, key, delta=0, verified=True, score=None, gain=100, **updates):
        task = self.take(c, key)
        self.assertEqual(task["params"]["mode"], "race")
        before = (c.latest.get(key) or {}).get("rating", 1234)
        row, stats = sample(key, before, self.blue, self.gold, score=score)
        self.assertIsNone(c.authorize_mp(key, row, stats))
        self.assertTrue(c.send_start(c.permit_tap))
        self.gold += gain
        stats.update(start_operations=1, matches_completed=1, blue_tokens_spent=0, balance_confidence="sampled",
                     rating_start=before, rating_latest=before + delta, rating_delta=delta,
                     coins_earned=gain, coins_latest=self.gold, blue_tokens_latest=self.blue)
        report = dict(mode="race", event=key, stats=stats, post_rating_verified=verified, start_attempted=True,
                      post_lobby=dict(row["lobby"], rating=before + delta))
        report.update(updates)
        return self.receive(c, report)

    def loot(self, c, n=2):
        self.take(c, "daily_loot")
        for i in range(n):
            self.assertTrue(c.authorize_loot((500, self.gold), i))
            self.assertTrue(c.send_start(c.permit_tap))
            self.gold += 50
            c.settled_loot((500, self.gold), i+1, 50*(i+1))
        self.receive(c, dict(mode="race", rounds_requested=2, rounds_settled=n,
                             sessions=["loot"+str(self.index)], balance_after=[500, self.gold],
                             race_in_flight=False, coins_earned=50*n), skipped=not n)

    def test_verified_reconnect_rebases_both_currencies_without_extending_budget(self):
        from tools.audit_basic_cycle import audit
        c = self.cycle("regular", policy="30m")
        self.race(c, "classic", score=100, gain=100)
        self.race(c, "trial", score=100, gain=200)
        self.take(c, "daily_loot")
        self.t += 1860
        c.resume_wallet((400, 900), 1800)
        self.assertEqual(c.remaining(), 5340)
        self.assertEqual(c.online_wallet()["net"], [0, 300])
        self.assertEqual(c.online_wallet()["per_hour"], [0, 18000])
        self.assertTrue(c.check_wallet(400, 900))
        self.assertEqual(c.wallet, (400, 900))
        with self.assertRaises(RuntimeError):
            c.resume_wallet((100, 2), 1)
        c.check_wallet(403, 1000)
        self.assertEqual(c.online_wallet()["net"], [3, 400])
        self.assertTrue(c.authorize_loot((403, 1000), 0))
        result = audit(c.log)
        self.assertFalse(result["errors"])
        self.assertEqual(result["wallet_delta"], [3, 400])
        self.assertEqual(result["online_seconds"], 60)

    def test_reconnect_cannot_replace_reserved_race(self):
        c = self.cycle("regular")
        self.take(c, "classic")
        row, stats = sample("classic", score=100)
        c.authorize_mp("classic", row, stats)
        with self.assertRaises(RuntimeError):
            c.resume_wallet((400, 1), 0)
        self.assertIsNotNone(c.active_start)
        self.assertEqual(c.wallet, (500, 10000))

    def test_midnight_refresh_and_conflict_are_separate_audited_segments(self):
        from datetime import datetime
        from unittest.mock import patch
        from ma9_agent.daily_refresh import BEIJING
        from tools.audit_basic_cycle import audit
        day = datetime(2027, 1, 1, tzinfo=BEIJING)
        self.wall = day.timestamp() - 10
        c = self.cycle("regular", policy="30m")
        self.race(c, "classic", score=230, gain=100)
        self.race(c, "trial", score=432, gain=200)
        self.take(c, "daily_loot")
        with patch("ma9_agent.daily_loot.game_date", return_value=day.date()):
            self.t += 309
            self.wall += 309
            with self.assertRaises(RuntimeError):
                c.begin_daily_refresh(day.date(), 10, c.wallet)
            self.t += 1
            self.wall += 1
            with self.assertRaises(RuntimeError):
                c.begin_daily_refresh(day.date(), 9, c.wallet)
            c.begin_daily_refresh(day.date(), 10, c.wallet)
            self.t += 20
            self.wall += 20
            self.assertEqual(c.finish_daily_refresh((450, 800)), 20)
            self.assertFalse(c.reconnect_used)
            with self.assertRaises(RuntimeError):
                c.begin_daily_refresh(day.date(), 10, c.wallet)
            self.t += 1810
            self.wall += 1810
            c.resume_wallet((11, 240), 1800)
            self.assertEqual(c.online_wallet()["net"], [0, 300])
            self.assertTrue(c.authorize_loot((12, 260), 0))
        result = audit(c.log)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["wallet_delta"], [1, 320])
        self.assertEqual(result["online_seconds"], 320)
        file = c.log / "events.jsonl"
        records = [json.loads(line) for line in file.read_text("utf8").splitlines()]
        for row in records:
            if row["event"] == "daily_refresh":
                row["cards"] = 9
        file.write_text("".join(json.dumps(r)+"\n" for r in records), encoding="utf8")
        self.assertTrue(audit(c.log)["errors"])

    def placement_check(self):
        check = self.cycle("check", overlay=False)
        self.take(check, "classic")
        self.receive(check, dict(mode="preview", event="classic", phase="stopped_target_reached",
                                 stats=dict(start_operations=0)), skipped=True)
        self.take(check, "trial")
        row, stats = sample("trial")
        row["lobby"].update(title="试驾挑战", league="小白", unranked=True, rating=None, milestone_score=0)
        row["player_league"] = row["selection"]["league"] = "未排名"
        entry = selection_evidence("trial", row, stats, unranked_preview=True)
        self.receive(check, dict(phase="unranked_preview",event="trial",mode="preview",stats=stats,
                                 selection_verified=entry), skipped=True)
        self.take(check,"daily_loot")
        self.receive(check, dict(mode="select",rounds_settled=0,log_dir="loot-pre",
                                 loot_selection=dict(car="D",tickets=0,fuel=4,blue=500,coins=10000)))
        check.close()
        return check, row, stats

    def trial_placement(self, previous):
        c = self.cycle("once", overlay=False)
        c.allow_trial_placement_once(previous)
        self.take(c, "classic")
        self.receive(c, dict(mode="race", event="classic", phase="stopped_target_reached",
                             stats=dict(start_operations=0)), skipped=True)
        self.take(c, "trial")
        return c

    def test_explicit_desktop_first_placement_has_no_before_rating_or_repeat(self):
        from ma9_agent.mp_stats import MPSessionStats
        run = MPSessionStats()
        run.observe_lobby(league="未排名", rating=None, milestone_score=0)
        run.observe_lobby(league="小白", rating=1054, milestone_score=23)
        self.assertEqual((run.rating_start, run.rating_latest, run.rating_delta), (None, 1054, None))
        preview, row, stats = self.placement_check()
        c = self.trial_placement(preview)
        self.assertIsNone(c.authorize_mp("trial",row,stats))
        self.assertTrue(c.send_start(c.permit_tap))
        self.assertIsNone(c.active_start["rating"])
        reported = dict(stats, start_operations=1, matches_completed=1, blue_tokens_spent=0,
                        balance_confidence="sampled", coins_earned=0, coins_latest=self.gold,
                        blue_tokens_latest=self.blue, rating_start=None, rating_latest=1054, rating_delta=None)
        self.receive(c, dict(mode="race",event="trial",stats=reported,post_rating_verified=True,
                             start_attempted=True,post_lobby=dict(row["lobby"],unranked=False,
                                                                  rating=1054,milestone_score=23)))
        self.assertEqual(c.latest["trial"]["rating"],1054)
        self.assertNotIn("trial",c.blocked)
        self.loot(c)
        c.close()
        self.assertTrue(c.done)
        from tools.audit_basic_cycle import audit
        self.assertEqual(audit(c.log)["errors"], [])
        marker = c.base / "trial_placement_used.json"
        original = marker.read_bytes()
        marker.write_text("{}", encoding="utf8")
        self.assertFalse(audit(c.log)["consistent"])
        marker.write_bytes(original)
        again = self.trial_placement(preview)
        with self.assertRaises(FileExistsError):
            again.authorize_mp("trial",row,stats)
        self.assertIsNone(again.active_start)

    def test_placement_is_never_implicit_timed_or_transferable(self):
        preview, row, stats = self.placement_check()
        with self.assertRaises(RuntimeError):
            self.cycle("once", overlay=True).allow_trial_placement_once(preview)
        for kind in ("regular","check"):
            with self.assertRaises(RuntimeError):
                self.cycle(kind, overlay=False).allow_trial_placement_once(preview)
        for changes in (dict(unranked=False),dict(milestone_score=1),dict(rating=1200)):
            c = self.trial_placement(preview)
            with self.assertRaises(RuntimeError):
                c.authorize_mp("trial",dict(row,lobby=dict(row["lobby"],**changes)),stats)
        c = self.trial_placement(preview)
        with self.assertRaises(RuntimeError):
            c.authorize_mp("trial",dict(row,final_detail=dict(row["final_detail"],fuel_cur=1)),stats)
        self.wall += 1801
        with self.assertRaises(RuntimeError):
            c.authorize_mp("trial",row,stats)
        self.assertFalse((c.base/"trial_placement_used.json").exists())

    def test_two_hours_shorter_of_clocks_no_permission_replay(self):
        self.preview()
        c = self.cycle("test")
        for i in range(12):
            self.race(c, "classic", 1)
            self.race(c, "trial", 2)
            self.loot(c)
            self.t += 600
        self.assertTrue(json.loads(c.take_json())["done"])
        c.close()
        self.assertEqual((c.laps, c.full_laps, c.coins), (12, 12, 3600))
        self.assertEqual(list(c.counts.values()), [12,12,24])
        self.assertEqual(c.latest["trial"]["rating"], 1258)
        self.assertEqual(c.initial["classic"]["rating"], 1234)
        self.assertFalse(self.cycle("night").protected)
        self.assertRaises(RuntimeError, self.cycle, "test")
        self.assertEqual(json.loads((c.log / "summary.json").read_text("utf8"))["state"], "completed")

    def test_regular_cycle_protects_losing_series_and_continues_loot(self):
        cycle = self.cycle("regular")
        cycle.desktop_dispatch = True
        self.assertIn("掉分保护", self.race(cycle, "classic", delta=-3, score=500))
        self.assertEqual(set(cycle.blocked), {"classic"})
        self.race(cycle, "trial", delta=-1, score=500)
        self.assertEqual(set(cycle.blocked), {"classic", "trial"})
        self.loot(cycle)
        self.take(cycle, "daily_loot")
        self.assertEqual(cycle.counts, dict(classic=1, trial=1, daily_loot=2))

    def test_loss_or_unknown_removes_only_that_event(self):
        self.preview()
        c = self.cycle("test")
        self.race(c, "classic", 20)
        self.race(c, "trial", 3)
        self.loot(c, 1)
        self.assertIn("掉分", self.race(c, "classic", -1))
        self.race(c, "trial", 4)
        self.loot(c)
        self.assertIn("未确认", self.race(c, "trial", 0, False))
        self.loot(c)
        self.loot(c)
        self.assertEqual(list(c.counts.values()), [2, 3, 7])
        self.assertEqual((c.laps, c.full_laps), (4, 1))
        self.assertEqual(set(c.blocked), {"classic", "trial"})
        self.wall += 7200
        self.assertTrue(json.loads(c.take_json())["done"])
        c.close()
        self.assertRaises(RuntimeError, self.cycle, "night")

    def test_preflight_consumption_and_process_death(self):
        self.assertRaises(RuntimeError, self.cycle, "test")
        self.assertRaises(RuntimeError, self.cycle, "night")
        self.assertRaises(RuntimeError, new_cycle, self.data, "test", "60m")
        self.preview()
        self.assertRaises(RuntimeError, self.cycle, "test", "30m")
        self.assertRaises(RuntimeError, self.cycle, "test", "60m", False)
        c = self.cycle("test")
        self.take(c, "classic")
        self.assertRaises(RuntimeError, c.take_json)
        self.assertRaises(RuntimeError, self.cycle, "test")
        c.close()
        self.preview()
        self.assertRaises(RuntimeError, self.cycle, "test")
        self.assertFalse(self.cycle("regular").protected)

    def test_stale_preview_or_fresh_partial_preview(self):
        self.preview()
        self.wall += 7201
        self.assertRaises(RuntimeError, self.cycle, "test")
        self.preview()
        self.cycle("preview").close()
        self.assertRaises(RuntimeError, self.cycle, "test")


    def priority_cycle(self, races=10, kind="regular"):
        return BasicCycle(self.data, kind, "30m", scope="skip_classic", clock=lambda: self.t,
                          now=lambda: self.wall, target_races=races)

    def trial_skip(self, reason="fuel_unverified", phase="event_no_available_car"):
        from ma9_agent.cycle_policy import classify_selection_outcome
        sid = "no-start-" + str(self.index)
        card = dict(reason=reason, required_league="小白", vehicle_id="id", fuel=[0, 4])
        if reason is None:
            card.update(fuel=[1, 4], score=900, maximum=1000)
        evidence = dict(event_pages=[[card]], event_candidates=int(reason is None), lobby={"league": "职业"})
        verdict = classify_selection_outcome("trial", phase, evidence)
        return dict(mode="race", event="trial", session=sid, phase=phase, availability=verdict.to_dict(),
                    start_attempted=False, start_sent=False,
                    stats=dict(session_id=sid, start_operations=0, matches_completed=0))

    def test_priority_rechecks_each_race_until_target_and_never_unlocks_night(self):
        from tools.audit_basic_cycle import audit
        c = self.priority_cycle()
        for index in range(10):
            self.race(c, "trial", score=200, delta=1)
            self.t += 100
        self.assertTrue(json.loads(c.take_json())["done"])
        c.close()
        self.assertEqual((c.counts, c.laps, c.full_laps), (dict(classic=0, trial=10, daily_loot=0), 10, 0))
        result = audit(c.log)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["rotation_policy"], "trial_milestone")
        self.assertFalse((c.base / "two_hours_ok.json").exists())
        check = self.priority_cycle(None, "check")
        self.assertEqual(check.rotation_policy, "round_robin")
        check.close()
        once = self.priority_cycle(None, "once")
        self.race(once, "trial", score=500)
        self.loot(once)
        self.assertTrue(json.loads(once.take_json())["done"])
        once.close()

    def test_priority_returns_to_trial_after_two_daily_then_respects_rating_guard(self):
        from tools.audit_basic_cycle import audit
        for reason, phase in (("fuel_unverified", "event_no_available_car"),
                              (None, "event_no_recommended_car"),
                              ("locked_or_upgrade", "event_no_available_car")):
            c = self.priority_cycle(8)
            self.race(c, "trial", score=500)
            self.take(c, "trial")
            self.receive(c, self.trial_skip(reason, phase), skipped=True)
            self.assertEqual(c.lap_fuel_wait_eligible, reason == "fuel_unverified")
            self.loot(c)
            self.race(c, "trial", score=500, delta=-1)
            self.assertEqual(c.blocked["trial"], "掉分保护")
            self.loot(c)
            self.loot(c)
            self.assertTrue(json.loads(c.take_json())["done"])
            c.close()
            self.assertEqual(c.counts, dict(classic=0, trial=2, daily_loot=6))
            self.assertEqual(audit(c.log)["errors"], [])

    def test_priority_requires_complete_full_score_receipt_or_confirmed_pool(self):
        from tools.audit_basic_cycle import audit
        c = self.priority_cycle(4)
        self.take(c, "trial")
        report = self.trial_skip()
        for change in (dict(availability=None), dict(availability={}), dict(phase="stopped_target_reached"),
                       dict(phase="unknown"), dict(phase="cycle_score_stop"), dict(phase="cycle_deadline"),
                       dict(phase="event_no_recommended_car"), dict(start_sent=None), dict(session="invalid"),
                       dict(availability=dict(report["availability"], switch_item_eligible=False)),
                       dict(availability=dict(report["availability"], wait_eligible=False))):
            with self.assertRaises(RuntimeError):
                c.accept_mp("trial", dict(report, **change), True)
            self.assertFalse(c.active_start)
        report.update(phase="stopped_target_reached", milestone=6000, availability=None)
        report["stats"].update(milestone_score_start=6000, milestone_score_latest=6000)
        self.receive(c, report, skipped=True)
        for _ in range(2):
            self.loot(c)
        self.assertTrue(json.loads(c.take_json())["done"])
        c.close()
        self.assertEqual((c.counts["trial"], c.blocked["trial"]), (0, "里程碑已满"))
        self.assertFalse(audit(c.log)["errors"])

    def test_trial_requires_complete_car_evidence_and_consistent_overlaps(self):
        from ma9_agent.cycle_policy import classify_selection_outcome as classify
        empty = dict(vehicle_id="E", required_league="小白", reason="fuel_unverified", fuel=[0, 4])
        fueled = dict(vehicle_id="W", required_league="小白", reason=None, fuel=[1, 4], score=900, maximum=1000)
        none = "event_no_available_car"
        floor = "event_no_recommended_car"
        zero = dict(lobby=dict(league="职业"), event_pages=[[empty], [dict(empty)]], event_candidates=0)
        mixed = dict(zero, event_pages=[[empty, fueled]], event_candidates=1)
        result = classify("trial", none, zero)
        self.assertTrue(result.wait_eligible)
        self.assertEqual(result.counts["confirmed_zero_fuel"], 1)
        self.assertEqual(classify("trial", floor, mixed).kind, "no_suitable_car")
        for bad in ({}, dict(zero, lobby=None), dict(zero, event_candidates=True),
                    dict(zero, event_pages=[[]]), dict(zero, event_slot_order=[True]), mixed):
            self.assertTrue(classify("trial", none, bad).stop_for_review)
        for change in (dict(fuel=[0]), dict(fuel=[0, 0]), dict(fuel=[0, 5]), dict(fuel=[1, 4]),
                       dict(reason="identity_unknown"), dict(reason="no_fuel_indicator", fuel=None),
                       dict(required_league="菜鸟"), dict(vehicle_id=""), dict(reason="locked_or_upgrade")):
            conflict = dict(zero, event_pages=[[empty], [dict(empty, **change)]])
            self.assertTrue(classify("trial", none, conflict).stop_for_review)
        for bad in (zero, dict(mixed, event_pages=[[dict(fueled, score=901)]])):
            self.assertTrue(classify("trial", floor, bad).stop_for_review)

    def test_priority_blocks_silent_milestone_reset_even_if_title_and_rating_match(self):
        c = self.priority_cycle()
        self.race(c, "trial", score=500)
        self.take(c, "trial")
        row, stats = sample("trial", blue=self.blue, coins=self.gold, score=0)
        self.assertEqual(c.authorize_mp("trial", row, stats), "cycle_score_stop")
        self.assertIsNone(c.active_start)
        self.assertIn("里程碑", c.blocked["trial"])
        self.receive(c, dict(mode="race", event="trial", phase="cycle_score_stop"), skipped=True)
        self.take(c, "daily_loot")

    def test_regular_skips_confirmed_caps_for_this_timer_only(self):
        from ma9_agent.basic_cycle import FULL_SKIP_REASON, confirmed_full_skip
        c = self.cycle("regular")
        for key, limit in (("classic", CLASSIC_LIMIT), ("trial", 6000)):
            self.take(c, key)
            stats = dict(session_id=key, start_operations=0, matches_completed=0,
                         milestone_score_start=limit, milestone_score_latest=limit)
            row = dict(mode="race", event=key, session=key, phase="stopped_target_reached",
                       milestone=limit, start_attempted=False, start_sent=False, stats=stats)
            self.assertTrue(confirmed_full_skip(key, row))
            for change in (dict(start_sent=True), dict(start_attempted=True), dict(session="another"),
                           dict(mode="preview"), dict(milestone=limit-1), dict(phase="event_no_available_car"),
                           dict(stats=dict(stats, milestone_score_start=limit-1)),
                           dict(stats=dict(stats, matches_completed=1)), dict(stats=dict(stats, start_operations=1))):
                self.assertFalse(confirmed_full_skip(key, dict(row, **change)))
            self.receive(c, row, skipped=True)
            self.assertEqual(c.blocked[key], FULL_SKIP_REASON)
        self.loot(c)
        self.loot(c)
        self.assertEqual(c.counts, dict(classic=0, trial=0, daily_loot=4))
        self.assertEqual(c.laps, 2)
        self.t += 7200
        self.assertTrue(json.loads(c.take_json())["done"])
        c.close()
        self.assertEqual(json.loads((c.base / "two_hours_ok.json").read_text("utf-8"))["session"], c.log.name)
        self.take(self.cycle("regular"), "classic")

    def test_scope_blocks_before_dispatch_with_no_carryover_or_extra_permission(self):
        from ma9_agent.basic_cycle import MANUAL_SKIP_REASON, new_cycle, scope_for_exclusions
        for skip, first in (((), "classic"), (("classic",), "trial"), (("trial",), "classic"),
                            (("classic", "trial"), "daily_loot")):
            scope = scope_for_exclusions(skip)
            for kind in ("check", "regular"):
                c = new_cycle(self.data, kind, "30m", True, 10 if kind == "regular" else None,
                              None, "{}", scope)
                self.assertEqual(c.blocked, dict.fromkeys(skip, MANUAL_SKIP_REASON))
                self.assertEqual(c.plan_items.keys(), set(skip))
                self.take(c, first)
                self.assertEqual(c.reservations, 0)
                c.close()
        for bad in ("", "trial", "test", None, False, [], {}):
            with self.assertRaisesRegex(ValueError, "范围"):
                new_cycle(self.data, "regular", "30m", True, scope=bad)
        for kind in ("test", "preview"):
            with self.assertRaisesRegex(ValueError, "范围"):
                new_cycle(self.data, kind, "60m", True, scope="skip_classic")
        self.take(self.cycle("regular"), "classic")

    def test_manual_exclusion_cannot_grant_night_mode_after_two_hours(self):
        from ma9_agent.basic_cycle import FULL_SKIP_REASON, MANUAL_SKIP_REASON
        for excluded in (("classic",), ("trial",), ("classic", "trial")):
            with self.subTest(excluded=excluded):
                c = self.cycle("regular", policy="30m", overlay=False)
                for key in ("classic", "trial"):
                    c.stop_event(key, MANUAL_SKIP_REASON if key in excluded else FULL_SKIP_REASON)
                self.loot(c)
                self.t += 7201
                self.assertTrue(json.loads(c.take_json())["done"])
                c.close()
                self.assertEqual(c.total_settled(), 2)
                self.assertFalse((c.base / "two_hours_ok.json").exists())
                with self.assertRaisesRegex(RuntimeError, "先完成两小时轮转验证"):
                    self.cycle("night")

    def test_counter_changes_do_not_hold_an_acknowledged_race_open(self):
        from unittest.mock import patch
        for changes in ({}, {"coins_start": self.gold-1}, {"coins_earned": 98}):
            with self.subTest(changes=changes), TemporaryDirectory() as tmp, patch.object(self, "data", Path(tmp)):
                self.preview()
                c = self.cycle("test")
                self.take(c, "classic")
                row, stats = sample("classic")
                self.assertIsNone(c.authorize_mp("classic", row, stats))
                self.assertTrue(c.send_start(c.permit_tap))
                stats.update(start_operations=1, matches_completed=1, blue_tokens_spent=0, balance_confidence="sampled",
                             coins_earned=100, coins_latest=self.gold+99, blue_tokens_latest=self.blue)
                c.accept_mp("classic", dict(mode="race", event="classic", start_attempted=True,
                                            stats=dict(stats, **changes)), False)
                self.assertIsNone(c.active_start)
                self.assertEqual(c.coins, changes.get("coins_earned", 100))
                self.assertEqual(c.wallet, (self.blue, self.gold+99))
                self.assertFalse(c.suspected_start)
                c.close()
                self.assertFalse(c.done)
        c = self.cycle("regular")
        for k in ("classic", "trial"):
            self.take(c, k)
            self.receive(c, dict(mode="race", event=k, phase="event_absent",
                                 stats=dict(start_operations=0)), skipped=True)
        self.take(c, "daily_loot")
        self.assertTrue(c.authorize_loot((self.blue, self.gold), 0))
        self.assertTrue(c.send_start(c.permit_tap))
        c.settled_loot((self.blue, self.gold+99), 1, 100)
        self.assertEqual(c.coins, 100)
        self.assertIsNone(c.active_start)

    def test_regular_full_skip_no_fuel_cooldown(self):
        c = self.cycle("regular")
        for key in ("classic", "trial"):
            task = self.take(c, key)
            self.assertNotIn("full_milestone_trial", task["params"])
            self.assertEqual(task["params"]["account_conflict_policy"], "60m" if key=="classic" else "stop")
            self.assertRaises(RuntimeError, c.authorize_mp, key, *sample(key))
            self.receive(c, dict(mode="race", event=key, phase="stopped_target_reached", conflict_detections=1,
                                 stats=dict(start_operations=0)), skipped=True)
        self.loot(c, 0)
        self.assertEqual(json.loads(c.take_json())["wait"], 5)
        self.t += 180
        self.take(c, "classic")

    def test_deadline_does_not_abandon_settlement(self):
        self.preview()
        c = self.cycle("test")
        self.race(c, "classic")
        self.race(c, "trial")
        self.take(c, "daily_loot")
        self.t += 7199
        self.assertTrue(c.authorize_loot((500,self.gold),0))
        self.assertTrue(c.send_start(c.permit_tap))
        self.t += 6
        c.settled_loot((500,self.gold+50),1,50)
        self.assertFalse(c.authorize_loot((500,self.gold+50),1))
        self.receive(c,dict(mode="race",sessions=["last"],rounds_requested=2,rounds_settled=1,
                            coins_earned=50,balance_after=[500,self.gold+50],race_in_flight=False))
        self.assertTrue(json.loads(c.take_json())["done"])
        self.assertEqual(c.counts["daily_loot"],1)

    def test_expired_during_start_checkpoint(self):
        self.preview()
        c = self.cycle("test")
        self.take(c, "classic")
        self.assertIsNone(c.authorize_mp("classic", *sample("classic")))
        self.assertRaises(RuntimeError,c.authorize_mp,"classic",*sample("classic"))
        self.wall += 7200
        c.cancel_expired_start()
        self.assertEqual(c.authorize_mp("classic", *sample("classic")), "cycle_deadline")
        self.receive(c, dict(event="classic", mode="race", stats=dict(start_operations=0)), skipped=True)
        self.assertTrue(json.loads(c.take_json())["done"])
        self.assertFalse(c.active_start)

    def test_pre_rating_change_and_cross_task_spend(self):
        self.preview()
        c = self.cycle("test")
        self.take(c,"classic")
        self.assertEqual(c.authorize_mp("classic",*sample("classic",1235)),"cycle_score_stop")
        self.receive(c,dict(mode="race",event="classic",phase="cycle_score_stop"),skipped=True)
        self.take(c,"trial")
        with self.assertRaisesRegex(RuntimeError, "blue_tokens_dropped"):
            c.authorize_mp("trial", *sample("trial", blue=499, coins=9999))
        self.assertEqual(c.wallet, (500, 10000))
        self.assertEqual(c.emergency_reason, "blue_tokens_dropped")
        self.assertRaisesRegex(RuntimeError, "blue_tokens_dropped", c.check_wallet, 500, 10000)

    def test_wrong_session_wrong_task_no_debit_replay(self):
        c = self.cycle("once")
        self.take(c, "classic")
        data = dict(mode="race",event="classic",session="one")
        self.assertRaises(RuntimeError, self.receive,c,data,task="daily_loot",skipped=True)
        self.receive(c,data,skipped=True)
        self.take(c, "trial")
        self.assertRaises(RuntimeError, self.receive,c,dict(data,event="trial"),skipped=True)

    def test_fueled_fallback_and_distinct_detail_formats(self):
        for event in ("classic", "trial"):
            row, stats = sample(event)
            self.assertEqual(selection_evidence(event,row,stats)["model"],"TEST")
            for field, val in [("rating",3311),("fuel_cur",0),("title_match",False),
                               ("touchdrive_on",False),("playable",False),("blocked_reason","refill")]:
                bad = dict(row,detail_check=dict(row["detail_check"],**{field:val}))
                self.assertRaises(RuntimeError,selection_evidence,event,bad,stats)
            for flag in ("weak_fallback", "lower_league_fallback"):
                partial = dict(row, detail_check=dict(row["detail_check"], fuel_max=None, rating=None), **{flag: True})
                self.assertEqual(selection_evidence(event, partial, stats)["fuel"], 3)
            partial = dict(row, selection=dict(row["selection"], performance=None))
            self.assertEqual(selection_evidence(event, partial, stats)["performance"], 3312)
            with self.assertRaises(RuntimeError):
                selection_evidence(event, dict(row, detail_check=dict(row["detail_check"], fuel_max=2)), stats)
            field = "vehicle_id" if event=="trial" else "model_and_rating_match"
            row["final_detail"][field] = None
            self.assertRaises(RuntimeError,selection_evidence,event,row,stats,final=True)

    def test_demotion_outranks_positive_delta(self):
        old = sample("trial")[0]["lobby"]
        self.assertEqual(rating_guard("trial",old,dict(old,league="菜鸟",rating=1350)),"降段保护")
        self.assertEqual(rating_guard("trial",old,dict(old,title="B")),"系列赛已变化")
        self.assertEqual(rating_guard("trial",old,dict(old,rating=None)),"评级未确认")
        self.assertIsNone(rating_guard("trial",old,dict(old,rating=1800,league="精英")))


    def test_pause_after_check_never_sends_late_input_and_does_not_block_settlement(self):
        self.preview()
        c = self.cycle("test")
        self.take(c, "classic")
        self.assertIsNone(c.authorize_mp("classic", *sample("classic")))
        def delayed():
            self.t += 7201
            return c.permit_tap()
        self.assertFalse(c.send_start(delayed))
        self.assertTrue(c.permit_tap())
        c.close()
        self.assertFalse(c.protected)

    def test_single_input_even_if_controller_calls_twice(self):
        self.preview()
        c = self.cycle("test")
        self.take(c, "classic")
        self.assertIsNone(c.authorize_mp("classic", *sample("classic")))
        self.assertEqual(c.send_start(lambda: (c.permit_tap(), c.permit_tap())),(True,False))


    def test_desktop_exclusions_apply_before_preview_and_cannot_restore_live_eligibility(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from tools.run_basic_cycle import run_cycle

        ctx = SimpleNamespace()
        args = SimpleNamespace(mode="once", skip_mp=["classic", "trial"], stop_file=None,
                               account_conflict_policy="60m", trial_placement_once=True)
        with self.assertRaises(ValueError):
            run_cycle(ctx, self.data, self.data, args)
        args.trial_placement_once = False
        seen = []

        def run(task_id, params):
            self.assertEqual(task_id, "daily_loot")
            seen.append(params["mode"])
            self.assertEqual(set(ctx.basic_cycle.blocked), {"classic", "trial"})
            pre = params["mode"] == "select"
            state = "completed" if pre else "skipped"
            result = dict(mode=params["mode"], rounds_settled=0, rounds_requested=params["rounds"],
                          race_in_flight=False, coins_earned=0, log_dir=params["mode"],
                          loot_selection=dict(car="D", fuel=3, tickets=0, blue=500, coins=10000))
            data = dict(ok=True, status=state, task_id=task_id, report=result)
            return SimpleNamespace(ok=True, status=state, summary=state, to_json=lambda: json.dumps(data))

        with patch("ma9_agent.android_host.AndroidHostSession") as constructor:
            host = constructor.return_value
            host.port.stopping.return_value = False
            host.run_task.side_effect = run
            self.assertTrue(run_cycle(ctx, self.data, self.data, args))
        self.assertEqual(seen, ["select", "race"])
        self.assertIsNone(ctx.basic_cycle)

    def test_desktop_uses_maa_controller_same_host_and_no_exception_path(self):
        from ma9_agent.android_host import AndroidHostSession
        from ma9_agent.device_port import MaaDeviceAdapter
        from types import SimpleNamespace
        from unittest.mock import patch
        from tools.run_basic_cycle import run_cycle
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace()))
        host = AndroidHostSession(self.data,self.data,desktop_context=ctx)
        self.assertIsInstance(host.port,MaaDeviceAdapter)
        self.assertIs(host.context,ctx)
        self.assertRaises(ValueError,host.run_task,"multiplayer",dict(event="classic",mode="race"))
        self.assertRaises(ValueError,run_cycle,ctx,self.data,self.data,SimpleNamespace(mode="test"))
        ctx.basic_cycle = self.cycle("check")
        self.assertRaises(ValueError,host.run_task,"multiplayer",dict(event="classic",full_milestone_trial=True))
        from ma9_agent.engine.bridge import BridgeSummary
        from ma9_agent.engine.campaign import Report
        for key in ("classic","trial"):
            task = self.take(ctx.basic_cycle,key)
            cap = 6000 if key=="trial" else 34000
            full_summary = BridgeSummary(
                ok=True, status_code="stopped_target_reached", terminal="goal", booked_rounds=0,
                booked_coins=0, starts_sent=0, report=Report("finished", "goal", {}, {}),
                facts={"milestone": cap},
            )
            with patch.object(host,"_probe_live_account_conflict",return_value=False),patch(
                    "ma9_agent.engine.bridge.execute_bridged_job",return_value=full_summary):
                report=host.run_task("multiplayer",task["params"])
            self.assertTrue(report.ok,report.summary)
            self.assertEqual(report.status,"skipped")
            ctx.basic_cycle.accept_json(report.to_json())
        self.assertFalse(ctx.basic_cycle.proof_path.exists())
        self.assertEqual(len(list((self.data/"debug/desktop_runs").glob("*.json"))),2)
        self.assertFalse((self.data/"debug/android_runs").exists())

    def test_single_loot_preview_requires_an_actual_selection_even_after_continuous(self):
        from unittest.mock import patch
        from ma9_agent.android_host import AndroidHostSession
        for asset in ("data/generated/vehicle_catalog.json", "data/sources/cn_max_rank_catalog.csv"):
            path = self.data / asset
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        host = AndroidHostSession(self.data, self.data, capture_fn=lambda: None, ocr_fn=lambda *_: [])
        opts = dict(mode="select", rounds=-1, use_state_engine=False)
        with patch("ma9_agent.daily_loot.run", return_value=True), patch.object(
                host, "_probe_live_account_conflict", return_value=False):
            failed = host.run_task("daily_loot", opts)
            self.assertFalse(failed.ok)
            self.assertIn("选车复核回执", failed.stop_reason)

        def selected(context, root, log, args):
            self.assertEqual((args.mode, args.rounds), ("select", 1))
            args.loot_selection = dict(car="KTM X-BOW GTX", fuel=8, tickets=0, blue=500, coins=10000)
            return True

        with patch("ma9_agent.daily_loot.run", side_effect=selected):
            report = host.run_task("daily_loot", opts).report
        self.assertEqual((report["rounds_requested"], report["rounds_settled"]), (1, 0))
        self.assertEqual(report["loot_selection"]["fuel"], 8)
        self.assertEqual(opts["rounds"], -1)

    def test_formal_loot_ten_has_separate_receipts_and_never_restarts_a_suspected_race(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from ma9_agent.android_host import AndroidHostSession
        from ma9_agent.ticket_workflows import run_ticket_task
        from ma9_agent.account_conflict import AccountConflictInterruption

        for asset in ("data/generated/vehicle_catalog.json", "data/generated/td_progress_digits.npz",
                      "data/generated/all_261_strategies_v2.json", "data/sources/cn_max_rank_catalog.csv"):
            path = self.data / asset
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace()),
                              get_node_data=lambda name: None)
        argv = SimpleNamespace(node_name="每日车辆战利品_入口", custom_action_param='{"rounds":10}')

        def simulate(context, root, log, args):
            self.assertEqual((args.rounds, args.mode, args.skip_cooldown), (10, "race", True))
            progress = args.run_progress
            progress.observe_hub((500, 10000))
            progress.begin()
            if interrupted:
                raise AccountConflictInterruption("concurrent_login_detected")
            progress.confirm((500, 10050), (500, 10050))
            args.limit_reason = "本轮目标车已用完最后一格油，跳过回油等待"
            return True

        for interrupted in (False, True):
            with patch.dict("os.environ", {"MA9_USE_STATE_ENGINE": "0"}), patch("ma9_agent.daily_loot.run", side_effect=simulate) as run, patch(
                    "ma9_agent.android_host.handle_account_conflict_reconnect", return_value=(True, "online")
                    ) as reconnect, patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                self.assertEqual(run_ticket_task(ctx, self.data, argv, "daily_loot"), not interrupted)
                run.assert_called_once()
                if interrupted:
                    self.assertEqual(reconnect.call_args.args[2], "30m")
                    self.assertEqual(reconnect.call_args.kwargs["max_reconnects"], 1)
            path = sorted((self.data / "debug/desktop_runs").glob("*daily_loot.json"))[-1]
            report = json.loads(path.read_text("utf-8"))["report"]
            self.assertEqual((report["rounds_requested"], report["conflict_policy"]), (10, "30m"))
            self.assertEqual((report["rounds_settled"], report["race_in_flight"]), (int(not interrupted), interrupted))
        ctx.basic_cycle = self.cycle("regular")
        with self.assertRaises(ValueError):
            AndroidHostSession(self.data, self.data, desktop_context=ctx).run_desktop_loot_ten()

    def test_target_ten_races_stops_without_reserving_eleventh_and_never_writes_two_hours_ok(self):
        from tools.audit_basic_cycle import audit

        c = self.cycle("regular", target_races=10)
        # Lap 1: classic 1 + trial 1 + loot 2 = 4
        self.race(c, "classic", score=100, gain=100)
        self.race(c, "trial", score=100, gain=100)
        self.loot(c, 2)
        # Lap 2: classic 1 + trial 1 + loot 2 = 8
        self.race(c, "classic", score=200, gain=100)
        self.race(c, "trial", score=200, gain=100)
        self.loot(c, 2)
        # Lap 3: classic 1 (total 9), trial skips (full), loot MUST clamp to rounds=1 (total 10)
        self.race(c, "classic", score=300, gain=100)
        self.take(c, "trial")
        self.receive(
            c,
            dict(
                mode="race",
                event="trial",
                session="trial-full-lap3",
                phase="stopped_target_reached",
                milestone=6000,
                start_attempted=False,
                start_sent=False,
                stats=dict(
                    session_id="trial-full-lap3",
                    start_operations=0,
                    matches_completed=0,
                    milestone_score_start=6000,
                    milestone_score_latest=6000,
                ),
            ),
            skipped=True,
        )
        loot_job = self.take(c, "daily_loot")
        self.assertEqual(loot_job["params"]["rounds"], 1)
        self.assertTrue(c.authorize_loot((self.blue, self.gold), 0))
        self.assertTrue(c.send_start(c.permit_tap))
        self.gold += 50
        c.settled_loot((self.blue, self.gold), 1, 50, session="loot-final-10")
        # Attempting to reserve an 11th race MUST fail cleanly
        with self.assertRaises(RuntimeError):
            c.authorize_loot((self.blue, self.gold), 1)
        self.receive(
            c,
            dict(
                mode="race",
                sessions=["loot-final-10"],
                rounds_requested=1,
                rounds_settled=1,
                coins_earned=50,
                balance_after=[self.blue, self.gold],
                race_in_flight=False,
            ),
        )
        done_job = json.loads(c.take_json())
        self.assertTrue(done_job["done"])
        self.assertEqual(done_job["stop_category"], "target_reached")
        self.assertEqual(done_job["stop_category_label"], "达标")
        self.assertEqual(done_job["total_settled"], 10)
        c.close()
        saved = json.loads((c.log / "summary.json").read_text("utf-8"))
        self.assertEqual(saved["state"], "completed")
        self.assertEqual(saved["target_races"], 10)
        self.assertEqual(saved["total_settled"], 10)
        self.assertEqual(saved["stop_category"], "target_reached")
        self.assertEqual(saved["stop_reason"], "races_target_reached")
        self.assertFalse((c.base / "two_hours_ok.json").exists())
        checked = audit(c.log)
        self.assertTrue(checked["consistent"], checked["errors"])
        self.assertEqual(checked["total_settled"], 10)

    def test_income_counts_only_this_race_and_does_not_guess_partial_amounts(self):
        from tools.audit_basic_cycle import audit

        cycle = self.cycle("once")
        self.race(cycle, "classic", gain=500, score=100)
        self.gold += 3500  # Between jobs. Must never appear as a race payout.
        self.race(cycle, "trial", gain=350, score=100)
        self.take(cycle, "daily_loot")
        for i, price in enumerate((50, 999)):
            self.assertTrue(cycle.authorize_loot((self.blue, self.gold), i))
            self.assertTrue(cycle.send_start(cycle.permit_tap))
            self.gold += 550
            self.blue += 7
            cycle.settled_loot((self.blue, self.gold), i+1, 50*(i+1), race_coins=price)
        self.receive(cycle, dict(mode="race", rounds_requested=2, rounds_settled=2, sessions=["loot-income"],
                     balance_after=[self.blue, self.gold], race_in_flight=False, coins_earned=100))
        self.assertTrue(json.loads(cycle.take_json())["done"])
        cycle.close()
        self.assertEqual(cycle.income, dict(coins=1950, blue_tokens=14, race_coins=50,
                                            extra_coins=1000, unclassified_coins=900))
        self.assertEqual(cycle.coins, 950)
        checked = audit(cycle.log)
        self.assertTrue(checked["consistent"], checked["errors"])
        self.assertEqual(checked["income"], cycle.income)
        path = cycle.log / "summary.json"
        doc = json.loads(path.read_text("utf8"))
        doc["income"]["coins"] += 3500
        path.write_text(json.dumps(doc), encoding="utf8")
        self.assertFalse(audit(cycle.log)["consistent"])

    def test_target_ten_exact_mp_boundary_does_not_dispatch_loot_or_reserve_eleventh(self):
        c = self.cycle("regular", target_races=10)
        for lap in range(2):
            self.race(c, "classic", score=100 * (lap + 1), gain=100)
            self.race(c, "trial", score=100 * (lap + 1), gain=100)
            self.loot(c, 2)
        self.race(c, "classic", score=300, gain=100)
        self.race(c, "trial", score=300, gain=100)
        # Total is now exactly 10 settled -> take_json MUST return done without dispatching daily_loot
        done_job = json.loads(c.take_json())
        self.assertTrue(done_job["done"])
        self.assertEqual(c.total_settled(), 10)
        self.assertEqual(c.counts, dict(classic=3, trial=3, daily_loot=4))
        c.close()
        saved = json.loads((c.log / "summary.json").read_text("utf-8"))
        self.assertEqual(saved["stop_category"], "target_reached")
        self.assertFalse((c.base / "two_hours_ok.json").exists())

    def test_distinguish_target_reached_graceful_finish_and_emergency_stop(self):
        # 1. Graceful finish (在途收尾) while a race is in flight -> drains current race, refuses next, does not unlock 2h
        c_fin = self.cycle("regular", target_races=10)
        self.take(c_fin, "daily_loot") if False else self.race(c_fin, "classic", score=100, gain=100)
        self.race(c_fin, "trial", score=100, gain=100)
        self.take(c_fin, "daily_loot")
        self.assertTrue(c_fin.authorize_loot((self.blue, self.gold), 0))
        self.assertTrue(c_fin.send_start(c_fin.permit_tap))
        c_fin.request_finish("user_boundary_finish")
        # Already-reserved in-flight race finishes cleanly
        self.gold += 50
        c_fin.settled_loot((self.blue, self.gold), 1, 50, session="loot-drain-1")
        # Next race in batch MUST NOT be reserved
        self.assertFalse(c_fin.authorize_loot((self.blue, self.gold), 1))
        self.receive(
            c_fin,
            dict(
                mode="race",
                sessions=["loot-drain-1"],
                rounds_requested=2,
                rounds_settled=1,
                coins_earned=50,
                balance_after=[self.blue, self.gold],
                race_in_flight=False,
            ),
        )
        end_job = json.loads(c_fin.take_json())
        self.assertTrue(end_job["done"])
        self.assertEqual(end_job["stop_category"], "graceful_finish")
        self.assertEqual(end_job["stop_category_label"], "在途收尾")
        c_fin.close()
        fin_sum = json.loads((c_fin.log / "summary.json").read_text("utf-8"))
        self.assertEqual((fin_sum["state"], fin_sum["stop_category"], fin_sum["total_settled"]),
                         ("completed", "graceful_finish", 3))
        self.assertFalse((c_fin.base / "two_hours_ok.json").exists())

        # 2. Emergency stop (急停) with in-flight race -> incomplete race NOT counted, permit_tap denied, aborted
        c_em = self.cycle("regular", target_races=10)
        self.take(c_em, "classic")
        row, stats = sample("classic", score=100, coins=self.gold)
        self.assertIsNone(c_em.authorize_mp("classic", row, stats))
        self.assertTrue(c_em.send_start(lambda: c_em.permit_tap()))
        c_em.emergency_stop("user_stop")
        self.assertTrue(c_em.suspected_start)
        self.assertFalse(c_em.permit_tap())
        c_em.close(stop_reason="user_stop", emergency=True)
        em_sum = json.loads((c_em.log / "summary.json").read_text("utf-8"))
        self.assertEqual((em_sum["state"], em_sum["stop_category"], em_sum["total_settled"], em_sum["coins"]),
                         ("aborted", "emergency_stop", 0, 0))
        self.assertTrue(em_sum["suspected_start"])

    def test_formal_mfa_finish_is_per_run_and_drains_first_of_two_loot_races(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from ma9_agent.basic_cycle import run_basic_cycle_session
        from ma9_agent.mp_control import click

        post = Mock(return_value=SimpleNamespace(succeeded=True))
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(post_click=post)))
        previous = self.cycle("regular")
        (previous.log / "FINISH").touch()
        previous.close()

        def task(task_id, params):
            cycle = ctx.basic_cycle
            self.assertEqual(params["account_conflict_policy"], "30m")
            if task_id == "multiplayer":
                report = dict(mode="race", event=params["event"], phase="event_absent", start_attempted=False)
                status = "skipped"
            else:
                self.assertEqual(params["rounds"], 2)
                self.assertTrue(cycle.authorize_loot((500, 10000), 0))
                with patch("ma9_agent.mp_control.canvas_point_to_controller", return_value=(100, 200)):
                    self.assertEqual(cycle.send_start(lambda: (click(ctx, 100, 200), click(ctx, 100, 200))),
                                     (True, False))
                post.assert_called_once_with(100, 200)
                (cycle.log / "FINISH").touch()
                cycle.settled_loot((500, 10050), 1, 50, session="loot")
                self.assertFalse(cycle.authorize_loot((500, 10050), 1))
                report = dict(mode="race", rounds_requested=2, rounds_settled=1, sessions=["loot"],
                              balance_after=[500, 10050], race_in_flight=False, coins_earned=50)
                status = "completed"
            payload = dict(ok=True, task_id=task_id, status=status, report=report)
            return SimpleNamespace(ok=True, status=status, summary=status, to_json=lambda: json.dumps(payload))

        outcome = run_basic_cycle_session(SimpleNamespace(desktop=True, context=ctx, run_task=task),
                                          self.data, "regular", target_races=10)
        self.assertEqual((outcome["stop_category"], outcome["total_settled"]), ("graceful_finish", 1))
        events = Path(outcome["summary_path"]).with_name("events.jsonl").read_text("utf-8").splitlines()
        rows = [json.loads(row) for row in events]
        self.assertEqual([r["in_flight"] for r in rows if r["event"] == "finish_requested"], [True])
        self.assertEqual(sum(r["event"] == "reserve" for r in rows), 1)
        self.assertIsNone(ctx.basic_cycle)

    def test_overlay_finish_latched_before_tap_and_emergency_takes_priority(self):
        from types import SimpleNamespace
        signal = SimpleNamespace(finish=False)
        signal.get = lambda: signal.finish
        cycle = new_cycle(self.data, "regular", "30m", True, 10, signal)
        self.take(cycle, "classic")
        self.assertIsNone(cycle.authorize_mp("classic", *sample("classic", score=100)))

        def after_pause():
            signal.finish = True
            return cycle.permit_tap()

        self.assertFalse(cycle.send_start(after_pause))
        self.assertFalse(cycle.delivered)
        self.assertTrue(cycle.finish_requested)
        cycle.cancel_expired_start()
        cycle.emergency_stop("overlay_stop_button")
        cycle.close()
        self.assertEqual(cycle.stop_category, "emergency_stop")
        self.assertFalse(cycle.suspected_start)
        self.assertFalse((cycle.base / "two_hours_ok.json").exists())

    def test_ordinary_check_preview_shared_between_android_and_formal_mfa_with_identical_plan(self):
        from ma9_agent.basic_cycle import new_cycle, run_basic_cycle_session
        from types import SimpleNamespace

        # Ordinary preview (`check`) MUST work in non-debug Android builds without unlocking debug `preview`/`test`
        android_check = new_cycle(self.data, "check", "stop", debug=False)
        android_check.close()
        with self.assertRaises(RuntimeError):
            new_cycle(self.data, "preview", "stop", debug=False)
        with self.assertRaises(RuntimeError):
            new_cycle(self.data, "test", "60m", debug=False)

        def run_with_stub(data_dir):
            ctx = SimpleNamespace(basic_cycle=None)
            port = SimpleNamespace(stopping=lambda: False)

            def fake_run_task(task_id, params):
                if task_id == "multiplayer" and params["event"] == "classic":
                    row, stats = sample("classic", score=1200, coins=self.gold)
                    rep = dict(
                        event="classic",
                        mode="preview",
                        session="pre-classic",
                        phase="dry_run_ready",
                        milestone=1200,
                        start_attempted=False,
                        stats=dict(stats, start_operations=0),
                        selection_verified=selection_evidence("classic", row, stats),
                    )
                    payload = dict(ok=True, status="completed", task_id="multiplayer", report=rep)
                    return SimpleNamespace(ok=True, status="completed", summary="ok", stop_reason=None, to_json=lambda: json.dumps(payload))
                if task_id == "multiplayer" and params["event"] == "trial":
                    rep = dict(
                        event="trial",
                        mode="preview",
                        session="pre-trial",
                        phase="stopped_target_reached",
                        milestone=6000,
                        start_attempted=False,
                        stats=dict(session_id="pre-trial", start_operations=0, matches_completed=0),
                    )
                    payload = dict(ok=True, status="skipped", task_id="multiplayer", report=rep)
                    return SimpleNamespace(ok=True, status="skipped", task_id="multiplayer", summary="skip", stop_reason=None, to_json=lambda: json.dumps(payload))
                rep = dict(
                    mode="select",
                    rounds_settled=0,
                    rounds_requested=1,
                    race_in_flight=False,
                    coins_earned=0,
                    log_dir="pre-loot",
                    loot_selection=dict(car="KTM", fuel=4, tickets=0, blue=500, coins=self.gold),
                )
                payload = dict(ok=True, status="completed", task_id="daily_loot", report=rep)
                return SimpleNamespace(ok=True, status="completed", summary="ok", stop_reason=None, to_json=lambda: json.dumps(payload))

            host = SimpleNamespace(context=ctx, port=port, run_task=fake_run_task)
            return run_basic_cycle_session(host, data_dir, "check", "stop")

        res_a = run_with_stub(self.data / "desktop_side")
        res_b = run_with_stub(self.data / "android_side")
        self.assertTrue(res_a["ok"] and res_b["ok"])
        self.assertEqual(res_a["plan"], res_b["plan"])
        self.assertEqual(res_a["plan"]["classic"]["status"], "will_run")
        self.assertEqual(res_a["plan"]["trial"]["status"], "skipped")
        self.assertEqual(res_a["plan"]["trial"]["reason"], "里程碑已满")
        self.assertEqual(res_a["plan"]["daily_loot"]["status"], "will_run")
        self.assertEqual(res_a["total_settled"], 0)
        self.assertFalse((self.data / "desktop_side/debug/basic_cycle/checked.json").exists())

    def test_availability_classifier_distinguishes_no_fuel_unsuitable_and_uncertain(self):
        from ma9_agent.android_host import AndroidHostSession
        from ma9_agent.cycle_policy import (
            AVAIL_CONFIRMED_NO_FUEL,
            AVAIL_NO_SUITABLE_CAR,
            AVAIL_RECOGNITION_UNCERTAIN,
            classify_selection_outcome,
        )
        from types import SimpleNamespace
        from unittest.mock import patch

        # 1. Trial: confirmed 0 fuel vs unsuitable vs uncertain recognition
        v_fuel = classify_selection_outcome(
            "trial",
            "event_no_available_car",
            {"lobby": {"league": "职业"}, "event_candidates": 0, "event_pages": [
                [{"reason": "fuel_unverified", "fuel": [0, 4], "required_league": "小白", "vehicle_id": "a"}]]},
        )
        self.assertEqual((v_fuel.kind, v_fuel.wait_eligible, v_fuel.stop_for_review), (AVAIL_CONFIRMED_NO_FUEL, True, False))

        v_unsuit = classify_selection_outcome(
            "trial",
            "event_no_available_car",
            {"lobby": {"league": "小白"}, "event_candidates": 0, "event_pages": [
                [{"reason": "higher_league", "required_league": "大师", "vehicle_id": "a"}]]},
        )
        self.assertEqual((v_unsuit.kind, v_unsuit.wait_eligible, v_unsuit.stop_for_review), (AVAIL_NO_SUITABLE_CAR, False, False))

        v_uncertain = classify_selection_outcome(
            "trial",
            "event_no_available_car",
            {"lobby": {"league": "职业"}, "event_candidates": 0, "event_pages": [
                [{"reason": "identity_unknown", "vehicle_id": "a"}]]},
        )
        self.assertEqual((v_uncertain.kind, v_uncertain.wait_eligible, v_uncertain.stop_for_review), (AVAIL_RECOGNITION_UNCERTAIN, False, True))

        # 2. Classic: confirmed NO_OIL vs below floor vs fuel_unknown
        v_c_fuel = classify_selection_outcome(
            "classic",
            "selection_failed:no_playable_car_found",
            {"selection": {"card_counts": {"pages": 1, "complete": 3, "fuel_known": 3, "no_oil": 3, "fuel_unknown": 0, "below_floor": 0, "uncertain_detail": 0}}},
        )
        self.assertEqual((v_c_fuel.kind, v_c_fuel.wait_eligible), (AVAIL_CONFIRMED_NO_FUEL, True))

        v_c_unsuit = classify_selection_outcome(
            "classic",
            "selection_failed:no_playable_car_found",
            {"selection": {"card_counts": {"pages": 1, "complete": 2, "fuel_known": 2, "no_oil": 0, "fuel_unknown": 0, "below_floor": 2, "uncertain_detail": 0}}},
        )
        self.assertEqual((v_c_unsuit.kind, v_c_unsuit.wait_eligible), (AVAIL_NO_SUITABLE_CAR, False))

        v_c_uncertain = classify_selection_outcome(
            "classic",
            "selection_failed:no_playable_car_found",
            {"selection": {"card_counts": {"pages": 1, "complete": 2, "fuel_known": 1, "no_oil": 1, "fuel_unknown": 1, "below_floor": 0, "uncertain_detail": 0}}},
        )
        self.assertEqual((v_c_uncertain.kind, v_c_uncertain.stop_for_review), (AVAIL_RECOGNITION_UNCERTAIN, True))

        # 3. AndroidHostSession MUST safety-stop (never skip as no-fuel) when recognition is uncertain
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace()))
        host = AndroidHostSession(self.data, self.data, desktop_context=ctx)
        ctx.basic_cycle = self.cycle("once")
        task = self.take(ctx.basic_cycle, "classic")
        from ma9_agent.cycle_policy import classify_selection_outcome
        from ma9_agent.engine.bridge import BridgeSummary
        from ma9_agent.engine.campaign import Report
        verdict = classify_selection_outcome("classic", "selection_failed:no_playable_car_found", {
            "selection": {
                "card_counts": {
                    "pages": 1, "complete": 2, "fuel_known": 1, "no_oil": 1,
                    "fuel_unknown": 1, "below_floor": 0, "uncertain_detail": 0,
                }
            }
        })
        uncertain_summary = BridgeSummary(
            ok=False, status_code="stop_runtime_error", terminal="halted", booked_rounds=0,
            booked_coins=0, starts_sent=0, report=Report("halted", "choice:no_playable_car_found", {}, {}),
            port_error={"phase": "selection_failed:no_playable_car_found", "availability": verdict.to_dict()},
        )
        with (
            patch.object(host, "_probe_live_account_conflict", return_value=False),
            patch("ma9_agent.engine.bridge.execute_bridged_job", return_value=uncertain_summary),
        ):
            out = host.run_task("multiplayer", task["params"])
        self.assertFalse(out.ok)
        self.assertEqual(out.status, "safety_stopped")
        self.assertEqual(out.stop_reason, "selection_recognition_uncertain")
        self.assertEqual(out.report["availability"]["kind"], AVAIL_RECOGNITION_UNCERTAIN)
        ctx.basic_cycle.close(emergency=True)

    def test_original_pack_recovery_720p_and_1280x802_veto_antireplay_and_dedup(self):
        import os

        import cv2
        import numpy as np

        # Classification and OCR are stubbed here. Exercise the actual comparison,
        # stale-start refusal, veto and ledger at both heights in a clean checkout.
        generated = np.full((720, 1280, 3), (20, 26, 38), dtype=np.uint8)
        for x, color in zip((80, 340, 600), ((55, 90, 150), (93, 48, 70), (65, 120, 95))):
            generated[204:528, x:x + 190] = color
        with self.subTest(sample="generated"):
            self._check_pack_recovery(generated, self.data / "generated")

        # An explicitly supplied private recording adds a second pass.
        recording = os.environ.get("MA9_TEST_CLASSIC_PACK_FRAME")
        if recording:
            with self.subTest(sample="recorded"):
                self.assertTrue(Path(recording).is_file(), "missing requested 720p pack fixture")
                frame = cv2.imdecode(np.fromfile(recording, np.uint8), cv2.IMREAD_COLOR)
                self.assertIsNotNone(frame)
                self._check_pack_recovery(frame, self.data / "recorded")

    def _check_pack_recovery(self, frame_720p, data_root):
        import cv2
        import numpy as np
        from types import SimpleNamespace
        from unittest.mock import patch
        from ma9_agent.popup_model import CommonPopupKind, PopupActionKind, PopupCategory, PopupDetection
        from ma9_agent.cycle_policy import ReceiptLedger
        from ma9_agent.pack_recovery import inspect_pending_classic_pack, recover_original_classic_pack

        repo_root = Path(__file__).resolve().parents[2]
        self.assertEqual(frame_720p.shape[:2], (720, 1280))
        # Build a 1280x802 tall-aspect canvas wrapping the same pack sample for cross-aspect regression.
        frame_802 = np.zeros((802, 1280, 3), dtype=np.uint8)
        frame_802[41:761, :, :] = frame_720p

        def seed_session(root_dir: Path, sid: str, guard_img: np.ndarray, *, suspected: bool = False):
            sdir = root_dir / "debug/sessions" / sid
            gdir = sdir / "guards"
            gdir.mkdir(parents=True, exist_ok=True)
            gfile = gdir / "001-stopped_popup_guard-fixture.png"
            ok_enc, buf = cv2.imencode(".png", guard_img)
            self.assertTrue(ok_enc)
            gfile.write_bytes(buf.tobytes())
            row = {
                "round": 1,
                "status": "stopped_popup_guard",
                "start_attempted": True,
                "start_sent": not suspected,
                "entered": not suspected,
                "race_finished": not suspected,
                "result_confirmed": not suspected,
                "settled": False,
                "returned": False,
                "guard_frame": "guards/001-stopped_popup_guard-fixture.png",
                "lobby": {"league": "黄金", "rating": 1316, "milestone_score": 12000, "title": None},
                "settlement_rewards": {"coins_earned": 7700},
            }
            (sdir / "rounds.jsonl").write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
            summary = {
                "started_at_ts": 1_700_000_000.0,
                "stats": {
                    "session_id": sid,
                    "start_operations": 1,
                    "matches_completed": 0,
                    "blue_tokens_start": 39278,
                    "blue_tokens_latest": 39278,
                    "coins_start": 23652326,
                    "blue_tokens_spent": None if sid.endswith("720p") else 0,
                    "observed_decreases": 0,
                },
            }
            (sdir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")

        # 1. Suspected start (start_attempted=True, start_sent/entered=False) MUST be refused
        seed_session(data_root, "20261221-161952-suspected", frame_720p, suspected=True)
        with self.assertRaisesRegex(RuntimeError, "suspected_start_no_resend"):
            inspect_pending_classic_pack(data_root, "20261221-161952-suspected", now_ts=1_700_000_100.0)

        # 2. Successful recovery on BOTH 720p and 1280x802, plus anti-replay & dedup & price veto
        for tag, img in (("720p", frame_720p), ("802p", frame_802)):
            sid = f"20261221-161952-ok{tag}"
            seed_session(data_root, sid, img)
            taps = []
            clicked = False

            def cap(_ctx):
                return np.full_like(img, 18) if clicked else img.copy()

            def fake_ocr(_ctx, f, _roi):
                if clicked:
                    return [{"text": "多人游戏", "box": [100, 100, 100, 30], "confidence": 0.99}]
                return [{"text": "继续", "box": [1080, 630, 100, 40], "confidence": 0.99}]

            def fake_tap(_ctx, x, y):
                nonlocal clicked
                taps.append((x, y))
                clicked = True
                return True

            det = PopupDetection(
                CommonPopupKind.SETTLEMENT_CONTINUE,
                PopupCategory.REWARD_SETTLEMENT,
                PopupActionKind.CLICK_TARGET,
                "carousel",
                target=(1130, 650),
            )
            fake_cards = (
                ((1130, 650), "parts:1速x1,氮气推进x1,氮气推进x1")
                if tag == "720p"
                else ((1130, 650), [(1, 1, "3ROADSTER:30"), (2, 2, "PRAGAR1:20")])
            )
            fake_intro = SimpleNamespace(
                on_intro_screen=True,
                rating=1330,
                league=League.GOLD,
                milestone_score=12400,
            )
            fake_cur = {"blue_tokens": 39278, "coins": 23652326 + 7700}
            ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False), event_start_attempted=False)

            with (
                patch("ma9_agent.pack_recovery.classify_common_popup", side_effect=lambda _w, frame=None, allow_settlement=True: None if clicked else det),
                patch("ma9_agent.pack_recovery._classic_receipt_page", return_value=fake_cards),
                patch("ma9_agent.pack_recovery.classic_pack_target", return_value=(1130, 650)),
                patch("ma9_agent.pack_recovery.mp_navigation_blocked", return_value=False),
                patch("ma9_agent.pack_recovery.parse_top_bar_currencies", return_value=fake_cur),
                patch("ma9_agent.pack_recovery.read_mp_lobby_status", return_value=fake_intro),
            ):
                # Even identical OCR cannot authorize an input if the card pixels changed.
                changed = img.copy()
                changed[220:510, 150:670] ^= 255
                with self.assertRaisesRegex(RuntimeError, "卡包区域与原局留证不静止一致"):
                    recover_original_classic_pack(
                        ctx, repo_root, data_root, sid,
                        capture_fn=lambda _ctx: changed.copy(), ocr_fn=fake_ocr,
                        tap_fn=fake_tap, sleep_fn=lambda _s: None, now_ts=1_700_000_120.0,
                    )
                self.assertEqual(taps, [])
                proof = recover_original_classic_pack(
                    ctx,
                    repo_root,
                    data_root,
                    sid,
                    capture_fn=cap,
                    ocr_fn=fake_ocr,
                    read_region_fn=lambda *_a, **_k: [],
                    tap_fn=fake_tap,
                    sleep_fn=lambda _s: None,
                    now_ts=1_700_000_120.0,
                )
            self.assertEqual(proof["starts"], 0)
            self.assertEqual(len(taps), 1)
            self.assertEqual(proof["coins_earned"], 7700)
            self.assertEqual(proof["rating_delta"], 14)
            self.assertIsNone(proof["rating_guard_reason"])
            self.assertTrue(proof["dedup_recorded"])

            # Replay MUST be refused with zero taps and zero double-counting
            with self.assertRaisesRegex(RuntimeError, "pack_recovery_already_settled"):
                recover_original_classic_pack(
                    ctx,
                    repo_root,
                    data_root,
                    sid,
                    capture_fn=cap,
                    ocr_fn=fake_ocr,
                    tap_fn=fake_tap,
                    sleep_fn=lambda _s: None,
                    now_ts=1_700_000_130.0,
                )
            self.assertEqual(len(taps), 1)

        # 3. Price/confirm veto -> _classic_receipt_page returns None -> ZERO taps, NO .continued marker written
        veto_sid = "20261221-161952-veto720p"
        seed_session(data_root, veto_sid, frame_720p)
        veto_taps = []
        ctx_veto = SimpleNamespace(tasker=SimpleNamespace(stopping=False), event_start_attempted=False)
        with (
            patch("ma9_agent.pack_recovery.classify_common_popup", return_value=None),
            patch("ma9_agent.pack_recovery._classic_receipt_page", return_value=None),
        ):
            with self.assertRaisesRegex(RuntimeError, "安全或目录核验"):
                recover_original_classic_pack(
                    ctx_veto,
                    repo_root,
                    data_root,
                    veto_sid,
                    capture_fn=lambda _c: frame_720p.copy(),
                    ocr_fn=lambda _c, _f, _r: [{"text": "确认购买", "box": [600, 400, 120, 32], "confidence": 0.99}],
                    tap_fn=lambda _c, x, y: (veto_taps.append((x, y)) or True),
                    sleep_fn=lambda _s: None,
                    now_ts=1_700_000_120.0,
                )
        self.assertEqual(veto_taps, [])
        self.assertFalse((data_root / f"debug/mp_pack_recovery/{veto_sid}.continued").exists())

        # 4. ReceiptLedger standalone deduplication invariant
        ledger = ReceiptLedger()
        self.assertTrue(ledger.record_once("classic", "sess-1", 1, 7700))
        self.assertFalse(ledger.record_once("classic", "sess-1", 1, 7700))
        self.assertEqual((ledger.total_races, ledger.total_coins), (1, 7700))

    def test_formal_mfa_basic_cycle_action_and_preserves_milestones(self):
        import importlib
        from types import SimpleNamespace
        from unittest.mock import patch

        runtime_action = importlib.import_module("runtime_action")
        self.assertTrue(hasattr(runtime_action, "MPAllMilestonesAction"))
        self.assertTrue(hasattr(runtime_action, "BasicCycleRunAction"))

        nodes = {
            "三项轮转_配置_模式": {"attach": {"kind": "check", "target_races": None}},
            "三项轮转_配置_顶号": {"attach": {"policy": "stop"}},
            "三项轮转_配置_范围": {"attach": {"scope": "skip_classic"}},
        }
        ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace()),
            get_node_data=nodes.get,
            override_next=lambda *a, **k: True,
        )
        argv = SimpleNamespace(
            node_name="多人_三项轮转入口",
            custom_action_param='{"entry":"basic_cycle"}',
        )
        (self.data / "debug").mkdir(exist_ok=True)
        fake_outcome = {
            "ok": True,
            "session": "mfa-check-001",
            "kind": "check",
            "target_races": None,
            "total_settled": 0,
            "races": {"classic": 0, "trial": 0, "daily_loot": 0},
            "coins": 0,
            "stopped": {},
            "plan": {},
            "stop_category": "target_reached",
            "stop_category_label": "达标",
            "stop_reason": "preview_completed",
            "summary": "[达标] 轮转1轮 · 多人上 0局 · 多人中 0局 · 车辆战利品 0局 · 金币 +0",
            "summary_path": str(self.data / "debug/basic_cycle/mfa-check-001/summary.json"),
        }
        with (
            patch.object(runtime_action, "find_project_root", return_value=self.data),
            patch("ma9_agent.player_workflow.preflight", return_value=None),
            patch("ma9_agent.mp_runtime._emit_mp_gui_log") as emit,
            patch("ma9_agent.basic_cycle.run_basic_cycle_session", return_value=fake_outcome) as run_sess,
        ):
            ok = runtime_action.BasicCycleRunAction().run(ctx, argv)
        self.assertTrue(ok)
        run_sess.assert_called_once()
        self.assertEqual(run_sess.call_args.args[2], "check")
        self.assertEqual(run_sess.call_args.kwargs["scope"], "skip_classic")
        self.assertIsNone(run_sess.call_args.kwargs["target_races"])
        self.assertTrue(any("三项轮转" in str(c.args[1]) for c in emit.call_args_list))

        # Historical override in MFA attach MUST be rejected without invoking runner
        nodes["三项轮转_配置_模式"] = {"attach": {"kind": "test", "target_races": None}}
        with (
            patch.object(runtime_action, "find_project_root", return_value=self.data),
            patch("ma9_agent.player_workflow.preflight", return_value=None),
            patch("ma9_agent.mp_runtime._emit_mp_gui_log"),
            patch("ma9_agent.basic_cycle.run_basic_cycle_session") as run_bad,
        ):
            self.assertFalse(runtime_action.BasicCycleRunAction().run(ctx, argv))
        run_bad.assert_not_called()
