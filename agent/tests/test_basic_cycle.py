"""No device, wall clock or private account data required."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ma9_agent.basic_cycle import BasicCycle, new_cycle, rating_guard, selection_evidence
from ma9_agent.models import League
from ma9_agent.mp_event_screen import CLASSIC_LIMIT


def sample(event, rating=1234, blue=500, coins=10000):
    trial = event == "trial"
    league = "职业" if trial else League.PLATINUM.label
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

    def cycle(self, mode, policy="60m", overlay=True):
        return BasicCycle(self.data, mode, policy, from_overlay=overlay, clock=lambda: self.t, now=lambda: self.wall)

    def take(self, cycle, key):
        task = json.loads(cycle.take_json())
        self.assertEqual(task["params"].get("event", task["task_id"]), key)
        self.assertEqual(task["params"]["max_conflict_reconnects"], 1)
        self.assertEqual(task["params"]["rounds"], 2 if key == "daily_loot" and not cycle.preview else 1)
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

    def race(self, c, key, delta=0, verified=True, **updates):
        task = self.take(c, key)
        self.assertEqual(task["params"]["mode"], "race")
        before = c.latest[key]["rating"]
        row, stats = sample(key, before, self.blue, self.gold)
        self.assertIsNone(c.authorize_mp(key, row, stats))
        self.gold += 100
        stats.update(start_operations=1, matches_completed=1, blue_tokens_spent=0, balance_confidence="sampled",
                     rating_start=before, rating_latest=before+delta, rating_delta=delta,
                     coins_earned=100, coins_latest=self.gold, blue_tokens_latest=self.blue)
        report = dict(mode="race", event=key, stats=stats, post_rating_verified=verified, start_attempted=True,
                      post_lobby=dict(row["lobby"], rating=before+delta))
        report.update(updates)
        return self.receive(c, report)

    def loot(self, c, n=2):
        self.take(c, "daily_loot")
        for i in range(n):
            self.assertTrue(c.authorize_loot((500, self.gold), i))
            self.gold += 50
            c.settled_loot((500, self.gold), i+1, 50*(i+1))
        self.receive(c, dict(mode="race", rounds_requested=2, rounds_settled=n,
                             sessions=["loot"+str(self.index)], balance_after=[500, self.gold],
                             race_in_flight=False, coins_earned=50*n), skipped=not n)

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
        self.take(self.cycle("regular"), "classic")

    def test_wallet_inconsistency_does_not_create_earnings(self):
        self.preview()
        c = self.cycle("test")
        self.take(c, "classic")
        row, stats = sample("classic")
        self.assertIsNone(c.authorize_mp("classic", row, stats))
        stats.update(start_operations=1, matches_completed=1, blue_tokens_spent=0, balance_confidence="sampled",
                     coins_earned=100, coins_latest=self.gold+99, blue_tokens_latest=self.blue)
        for changes in ({}, {"coins_start": self.gold-1}, {"coins_earned": 98}):
            with self.assertRaisesRegex(RuntimeError, "起止余额与收益不符"):
                c.accept_mp("classic", dict(mode="race", event="classic", start_attempted=True,
                                            stats=dict(stats, **changes)), False)
        self.assertIsNotNone(c.active_start)
        self.assertEqual(c.coins, 0)
        c.close()
        self.assertFalse(c.done)
        c = self.cycle("regular")
        for k in ("classic", "trial"):
            self.take(c, k)
            self.receive(c, dict(mode="race", event=k, phase="event_no_available_car",
                                 stats=dict(start_operations=0)), skipped=True)
        self.take(c, "daily_loot")
        self.assertTrue(c.authorize_loot((self.blue, self.gold), 0))
        with self.assertRaisesRegex(RuntimeError, "收益超过实收"):
            c.settled_loot((self.blue, self.gold+99), 1, 100)
        self.assertEqual(c.coins, 0)
        self.assertIsNotNone(c.active_start)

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
        self.assertRaises(RuntimeError,c.authorize_mp,"trial",*sample("trial",blue=499))
        self.assertRaises(RuntimeError,c.authorize_mp,"trial",*sample("trial",coins=9999))

    def test_wrong_session_wrong_task_no_debit_replay(self):
        c = self.cycle("once")
        self.take(c, "classic")
        data = dict(mode="race",event="classic",session="one")
        self.assertRaises(RuntimeError, self.receive,c,data,task="daily_loot",skipped=True)
        self.receive(c,data,skipped=True)
        self.take(c, "trial")
        self.assertRaises(RuntimeError, self.receive,c,dict(data,event="trial"),skipped=True)

    def test_no_fallback_and_distinct_detail_formats(self):
        for event in ("classic", "trial"):
            row, stats = sample(event)
            self.assertEqual(selection_evidence(event,row,stats)["model"],"TEST")
            for field, val in [("rating",3311),("fuel_cur",0),("title_match",False),
                               ("touchdrive_on",False),("playable",False),("blocked_reason","refill")]:
                bad = dict(row,detail_check=dict(row["detail_check"],**{field:val}))
                self.assertRaises(RuntimeError,selection_evidence,event,bad,stats)
            self.assertRaises(RuntimeError,selection_evidence,event,dict(row,weak_fallback=True),stats)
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
        for key in ("classic","trial"):
            task = self.take(ctx.basic_cycle,key)
            target="run_batches" if key=="classic" else "run_series"
            _,stats=sample(key)
            stats.update(session_id=key,milestone_score_latest=6000 if key=="trial" else 34000)
            initial=dict(status="stopped_target_reached",rounds=[],stats=stats)
            with patch.object(host,"_probe_live_account_conflict",return_value=False),patch(
                    "ma9_agent.navigation.recover_navigation",return_value=True),patch(
                    "ma9_agent.mp_workflows._series_catalog",return_value={}),patch(
                    "ma9_agent.mp_workflows."+target,return_value=initial):
                report=host.run_task("multiplayer",task["params"])
            self.assertTrue(report.ok,report.summary)
            self.assertEqual(report.status,"skipped")
            ctx.basic_cycle.accept_json(report.to_json())
        self.assertFalse(ctx.basic_cycle.proof_path.exists())
        self.assertEqual(len(list((self.data/"debug/desktop_runs").glob("*.json"))),2)
        self.assertFalse((self.data/"debug/android_runs").exists())
