from pathlib import Path
import json
import unittest
from tempfile import TemporaryDirectory

from ma9_agent.basic_cycle import BasicCycle
from tools.audit_basic_cycle import audit


class CycleAuditTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.reports=self.root/"reports"
        self.reports.mkdir()
        self.t=0

    def test_online_efficiency_excludes_verified_reconnect_only(self):
        c = BasicCycle(self.root, "once", "30m", clock=lambda: self.t, scope="skip_classic")
        for key in ("trial", "daily_loot"):
            task = json.loads(c.take_json())
            report = dict(mode="race", session=key)
            if key == "trial":
                report.update(event=key, phase="stopped_target_reached", stats={"start_operations":0})
            else:
                c.authorize_loot([200, 9000], 0)
                self.assertTrue(c.send_start(c.permit_tap))
                self.t += 60
                c.settled_loot([200, 13200], 1, 4200)
                self.t += 1800
                c.resume_wallet([20, 1000], 1800)
                c.authorize_loot([20, 1000], 1)
                self.assertTrue(c.send_start(c.permit_tap))
                self.t += 60
                c.settled_loot([20, 5200], 2, 8400)
                report.update(rounds_requested=2, rounds_settled=2, race_in_flight=False,
                              sessions=[key, "second"], balance_before=[200, 9000], balance_after=[20, 5200],
                              coins_earned=8400, conflict_detections=1,
                              wallet_breaks=[dict(settled=1, previous=[200, 13200], baseline=[20, 1000])],
                              wallet_rebases=[dict(wallet=[20, 1000], offline_seconds=1800)])
            raw = json.dumps(dict(task_id=task["task_id"], report=report, ok=True,
                                  status="skipped" if key == "trial" else "completed"))
            path = self.reports/(key+".json")
            path.write_text(raw, "utf8")
            c.accept_json(raw)
        c.take_json()
        c.close()
        result = audit(c.log, reports=self.reports)
        self.assertTrue(result["verified"], result["errors"])
        self.assertEqual(result["wallet_delta"], [0, 8400])
        self.assertEqual(result["wallet_per_hour"], [0, 252000])
        altered = json.loads(raw)
        altered["report"]["wallet_rebases"][0]["wallet"][0] += 1
        path.write_text(json.dumps(altered), "utf8")
        self.assertFalse(audit(c.log, reports=self.reports)["verified"])

    def run_once(self, scope="all", skip=()):
        c=BasicCycle(self.root,"once","60m",clock=lambda:self.t,scope=scope)
        for k in ("classic","trial","daily_loot"):
            if k in skip:
                continue
            row = json.loads(c.take_json())
            report=dict(mode="race",session=k)
            loot=k=="daily_loot"
            if loot:
                report.update(rounds_requested=2,rounds_settled=2,race_in_flight=False,sessions=[k],
                              balance_before=[200,9000],balance_after=[200,17400],coins_earned=8400)
                for i in range(2):
                    self.t+=1
                    self.assertTrue(c.authorize_loot([200,9000+i*4200],i))
                    self.assertTrue(c.send_start(c.permit_tap))
                    c.settled_loot([200,13200+i*4200],i+1,4200*(i+1))
                    self.assertTrue(audit(c.log)["consistent"])
            else:
                report.update(event=k,phase="stopped_target_reached",stats={"start_operations":0})
            raw=json.dumps(dict(task_id=row["task_id"],report=report,status="completed" if loot else "skipped",ok=True))
            (self.reports/(k+".json")).write_text(raw,"utf8")
            c.accept_json(raw)
        self.assertTrue(json.loads(c.take_json())["done"])
        c.close()
        return c.log

    def test_scope_requires_matching_initial_stops_and_allows_legacy_logs(self):
        log = self.run_once(scope="skip_classic", skip=("classic",))
        checked = audit(log, reports=self.reports)
        self.assertTrue(checked["verified"], checked["errors"])
        self.assertEqual(checked["scope"], "skip_classic")
        summary, events = log / "summary.json", log / "events.jsonl"
        data = json.loads(summary.read_bytes())
        records = [json.loads(line) for line in events.read_bytes().splitlines()]
        self.assertEqual(records[1]["event"], "protected_stop")

        def check():
            summary.write_text(json.dumps(data), "utf8")
            events.write_text("".join(json.dumps(r) + "\n" for r in records), "utf8")
            return audit(log, reports=self.reports)

        data["scope"] = "all"
        self.assertFalse(check()["consistent"])
        records[0]["scope"] = "all"
        self.assertFalse(check()["consistent"])
        data["scope"] = records[0]["scope"] = "skip_classic"
        records.insert(3, records[1].copy())
        self.assertFalse(check()["consistent"])
        records.pop(3)
        del data["scope"]
        self.assertFalse(check()["consistent"])
        del records[0]["scope"]
        self.assertTrue(check()["verified"])

    def test_preview_uses_verified_host_wallet_and_rejects_start(self):
        c = BasicCycle(self.root, "check", "60m")
        for k in ("classic", "trial", "daily_loot"):
            item = json.loads(c.take_json())
            if k == "daily_loot":
                report = dict(mode="select", session=k, sessions=[k], rounds_settled=0,
                              loot_selection=dict(car="KTM", fuel=3, tickets=0, blue=123, coins=9000))
            else:
                entry = dict(league="白金" if k == "classic" else "职业", rating=1322 if k == "classic" else 1219,
                             title=None if k == "classic" else "试驾挑战", model="CAR", performance=3200,
                             milestone=425, capacity=6, fuel=5, blue=123, coins=9000)
                report = dict(mode="preview", event=k, session=k, phase="dry_run_ready", milestone=425,
                              start_attempted=False, stats=dict(start_operations=0), selection_verified=entry)
            raw = json.dumps(dict(task_id=item["task_id"], report=report, ok=True, status="completed"))
            (self.reports/(k+".json")).write_text(raw, "utf8")
            c.accept_json(raw)
        c.close()
        checked = audit(c.log, reports=self.reports)
        self.assertTrue(checked["consistent"], checked["errors"])
        self.assertEqual(checked["wallet"], [123, 9000])
        file = self.reports/"classic.json"
        original = file.read_bytes()
        for attr, value in (("blue", 125), ("coins", 9500), ("milestone", 24), ("fuel", 0), ("rating", None)):
            data = json.loads(original)
            data["report"]["selection_verified"][attr] = value
            file.write_text(json.dumps(data), "utf8")
            self.assertFalse(audit(c.log, reports=self.reports)["consistent"])
        data = json.loads(original)
        data["report"]["start_attempted"] = True
        file.write_text(json.dumps(data), "utf8")
        self.assertFalse(audit(c.log, reports=self.reports)["consistent"])

    def test_complete_and_tampered(self):
        log=self.run_once()
        result=audit(log,reports=self.reports)
        self.assertTrue(result["consistent"],result["errors"])
        self.assertEqual((result["rotations"],result["full_rotations"],result["coins"]),(1,0,8400))
        p=self.reports/"daily_loot.json"
        report=json.loads(p.read_bytes())
        report["report"]["rounds_settled"]=1
        p.write_text(json.dumps(report),"utf8")
        self.assertFalse(audit(log,reports=self.reports)["consistent"])
        self.assertTrue(audit(log)["consistent"])
        p=log/"events.jsonl"
        p.write_bytes(p.read_bytes().replace(b"13200",b"8100"))
        self.assertFalse(audit(log)["consistent"])

    def test_host_rating_and_wallet_must_match_each_settlement(self):
        from agent.tests.test_basic_cycle import sample
        cycle = BasicCycle(self.root, "once", "60m")
        for i, key in enumerate(("classic","trial")):
            task = json.loads(cycle.take_json())
            row, stats = sample(key, rating=1326, blue=200, coins=9000+i*1000)
            row["lobby"]["milestone_score"] = 50
            self.assertIsNone(cycle.authorize_mp(key,row,stats))
            self.assertTrue(cycle.send_start(cycle.permit_tap))
            stats.update(start_operations=1,matches_completed=1,blue_tokens_spent=0,
                         balance_confidence="sampled",rating_start=1326,rating_latest=1320,
                         rating_delta=-6,coins_earned=1000,blue_tokens_latest=200,coins_latest=10000+i*1000)
            report = dict(mode="race",event=key,session=key,phase="completed",stats=stats,
                          start_attempted=True,lobby=row["lobby"],rating_delta=-6,
                          post_rating_verified=i==0,post_lobby=dict(row["lobby"],rating=1320, milestone_score=65))
            raw = json.dumps(dict(task_id=task["task_id"],report=report,status="completed",ok=True))
            (self.reports/(key+".json")).write_text(raw,"utf8")
            cycle.accept_json(raw)
        self.assertEqual(json.loads(cycle.take_json())["task_id"],"daily_loot")
        report = dict(mode="race",sessions=["loot"],rounds_settled=0,rounds_requested=2,race_in_flight=False,
                      coins_earned=0,balance_after=[200,11000])
        raw = json.dumps(dict(task_id="daily_loot",report=report,status="skipped",ok=True))
        (self.reports/"loot.json").write_text(raw,"utf8")
        cycle.accept_json(raw)
        cycle.close()

        def result():
            return audit(cycle.log,reports=self.reports)

        audit_result = result()
        self.assertTrue(audit_result["verified"],audit_result["errors"])
        self.assertEqual(audit_result["wallet_delta"],[0,2000])
        self.assertEqual(audit_result["blocked"],{"classic":"掉分保护","trial":"评级未确认"})
        self.assertEqual(audit_result["ratings"][0]["delta"],-6)
        self.assertIsNone(audit_result["ratings"][1]["after"])
        self.assertFalse(audit(cycle.log)["verified"])
        record = self.reports/"classic.json"
        original = record.read_bytes()
        for area,field,value in (("stats","coins_latest",9999),("stats","blue_tokens_start",100),
                                 ("lobby","rating",1318),("post_lobby","league","黄金"),
                                 ("stats","coins_earned",400),("stats","rating_delta",2)):
            data = json.loads(original)
            data["report"][area][field] = value
            record.write_text(json.dumps(data),"utf8")
            self.assertFalse(result()["consistent"], (area,field,value))

    def test_queue_rejects_unlogged_start_or_swapped_ledger(self):
        folder = self.run_once()
        full = audit(folder,reports=self.reports)
        self.assertTrue(full["verified"])
        self.assertEqual(full["skipped"],{"classic":1,"trial":1,"daily_loot":0})
        self.assertEqual(full["wallet_delta"],[0,8400])
        log = folder/"events.jsonl"
        original = log.read_bytes()
        for kind, field, value in (("dispatch","mode","preview"),("reserve","lap",2),
                                   ("settled","index",2), ("settled","gain",4300)):
            rows = [json.loads(z) for z in original.splitlines()]
            next(r for r in rows if r["event"]==kind)[field]=value
            log.write_text("".join(json.dumps(r)+"\n" for r in rows),"utf8")
            self.assertFalse(audit(folder,reports=self.reports)["verified"], (kind,field,value))
        log.write_bytes(original)
        report = self.reports/"daily_loot.json"
        raw = report.read_bytes()
        for field, value in (("balance_after",[200,20000]),("balance_before",[200,8000]),("coins_earned",7000)):
            data = json.loads(raw)
            data["report"][field] = value
            report.write_text(json.dumps(data),"utf8")
            self.assertFalse(audit(folder,reports=self.reports)["consistent"])

    def test_business_records_are_separately_required_on_request(self):
        from tools.tests.test_audit_daily_loot import race,write
        log = self.run_once()
        folder = self.root/"debug/daily_loot/daily_loot"
        def verify():
            return audit(log,reports=self.reports,debug_root=self.root/"debug")
        self.assertFalse(verify()["consistent"])
        write(folder,race(1)+race(2))
        result = verify()
        self.assertTrue(result["verified"],result["errors"])
        self.assertEqual(result["business"]["daily_loot"]["actions"],28)
        missing = race(2)
        missing.pop(3)
        write(folder,race(1)+missing)
        self.assertFalse(verify()["verified"])
        self.assertFalse(audit(log,debug_root=self.root/"debug")["verified"])

    def test_priority_audit_rechecks_original_empty_pool_and_rejects_policy_changes(self):
        from ma9_agent.cycle_policy import classify_selection_outcome
        c = BasicCycle(self.root, "regular", "30m", clock=lambda: self.t, now=lambda: self.t,
                       scope="skip_classic")
        self.assertEqual(json.loads(c.take_json())["params"]["event"], "trial")
        folder = self.root / "debug" / "mp_trial" / "sessions" / "empty"
        folder.mkdir(parents=True)
        card = dict(vehicle_id="test", reason="fuel_unverified", fuel=[0, 4], required_league="小白")
        data = dict(lobby=dict(league="职业"), event_candidates=0, event_pages=[[card]])
        phase = "event_no_available_car"
        stats = dict(session_id="empty", matches_completed=0, start_operations=0)
        survey = dict(status=phase, stats=stats, rounds=[data])
        source = folder / "summary.json"
        source.write_text(json.dumps(survey), "utf8")
        verdict = classify_selection_outcome("trial", phase, data)
        result = dict(mode="race", session="empty", event="trial", phase=phase, stats=stats,
                      start_attempted=False, start_sent=False, availability=verdict.to_dict())
        tasks = [
            ("empty", "multiplayer", result),
            ("daily", "daily_loot", dict(mode="race", sessions=["daily"], rounds_settled=0,
              rounds_requested=2, race_in_flight=False, balance_after=[10, 11000], coins_earned=0)),
        ]
        for name, task, report in tasks:
            if task == "daily_loot":
                self.assertEqual(json.loads(c.take_json())["task_id"], task)
            raw = json.dumps(dict(task_id=task, report=report, status="skipped", ok=True))
            (self.reports / (name + ".json")).write_text(raw, "utf8")
            c.accept_json(raw)
        self.t = 7201
        self.assertTrue(json.loads(c.take_json())["done"])
        c.close()

        def check():
            return audit(c.log, reports=self.reports, debug_root=self.root / "debug")
        self.assertTrue(check()["verified"], check()["errors"])
        for value in ([4, 4], [0], None):
            card["fuel"] = value
            source.write_text(json.dumps(survey), "utf8")
            self.assertFalse(check()["verified"])
        card["fuel"] = [0, 4]
        source.write_text(json.dumps(survey), "utf8")
        path = c.log / "summary.json"
        changed = json.loads(path.read_bytes())
        changed["rotation_policy"] = "round_robin"
        path.write_text(json.dumps(changed), "utf8")
        self.assertFalse(check()["verified"])

    def test_timed_full_skip_requires_corroborating_zero_start_reports(self):
        c = BasicCycle(self.root, "regular", "60m", clock=lambda: self.t, now=lambda: self.t)
        for key, limit in (("classic", 34000), ("trial", 6000)):
            self.assertEqual(json.loads(c.take_json())["params"]["event"], key)
            stats = dict(session_id=key, start_operations=0, matches_completed=0,
                         milestone_score_start=limit, milestone_score_latest=limit)
            report = dict(mode="race", event=key, session=key, phase="stopped_target_reached",
                          start_attempted=False, start_sent=False, milestone=limit, stats=stats)
            raw = json.dumps(dict(task_id="multiplayer", report=report, status="skipped", ok=True))
            (self.reports/(key+".json")).write_text(raw, "utf8")
            c.accept_json(raw)
        for i in (1, 2):
            self.assertEqual(json.loads(c.take_json())["task_id"], "daily_loot")
            session = "loot"+str(i)
            report = dict(mode="race", sessions=[session], rounds_settled=0, rounds_requested=2,
                          race_in_flight=False, coins_earned=0, balance_after=[200, 11000])
            raw = json.dumps(dict(task_id="daily_loot", report=report, status="skipped", ok=True))
            (self.reports/(session+".json")).write_text(raw, "utf8")
            c.accept_json(raw)
            self.t += 180
        self.t += 7200
        self.assertTrue(json.loads(c.take_json())["done"])
        c.close()
        result = audit(c.log, reports=self.reports)
        self.assertTrue(result["verified"], result["errors"])
        self.assertEqual(result["skipped"], dict(classic=1, trial=1, daily_loot=2))
        self.assertFalse((c.base/"two_hours_ok.json").exists())
        p = self.reports/"trial.json"
        host = json.loads(p.read_bytes())
        host["report"]["stats"]["milestone_score_start"] -= 1
        p.write_text(json.dumps(host), "utf8")
        self.assertFalse(audit(c.log, reports=self.reports)["verified"])

    def test_incomplete_not_counted(self):
        c=BasicCycle(self.root,"regular","60m")
        c.take_json()
        c.close()
        result=audit(c.log)
        self.assertEqual((result["state"],result["rotations"],result["task"]),("aborted",0,"classic"))
        self.assertFalse(result["verified"])
