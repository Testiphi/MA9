import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ma9_agent.daily_event_tickets import Refill, Quote
from ma9_agent.daily_events import DailyEvents, Hub
from ma9_agent.n74 import Season, valid
from ma9_agent.n74_options import load_overrides, match_override, player_options, refill_budget


class N74OptionsTests(unittest.TestCase):
    def test_auto_reopens_gate_only_after_fresh_overview_then_stops_on_tickets(self):
        from ma9_agent.n74 import progress_percent

        with TemporaryDirectory() as tmp:
            s = object.__new__(Season)
            s.log = Path(tmp) / "session"
            s.log.mkdir()
            s.state = Path(tmp) / "resume.json"
            goals = {
                2: {"赢得比赛": [3, 5]},
                3: {"累计桶滚:2": [0, 7]},
                4: {"完成比赛": [1, 1]},
                5: {"赢得比赛": [3, 5], "打破比赛用时纪录:01:17": [3, 5]},
                7: {"完成比赛": [0, 1]},
            }
            old = dict(
                history={str(k): dict(goals=v) for k, v in goals.items()}, total=428, done=88, resume=7
            )
            s.state.write_text(json.dumps(old), encoding="utf8")
            s.setup = s.recover = s.note = s.record = s.back = s.save = s.stable = Mock()
            s.hall_reward = s.hub = s.title74 = lambda: False
            s.text = ""
            s.args = player_options('{"plan":"available"}')
            s.auto = s.racing = True
            s.remaining = 25
            s.no_tickets = False
            s.gate = None
            s.unavailable_levels = set()
            s.rechecked = set()
            s.failed = {}
            s.overrides = {}
            entries = []
            starts = []

            def overview():
                s.done, s.total = 88 + 2 * len(starts), 428
                return s.done, s.total

            def enter(stage):
                entries.append((stage, s.done))
                if stage == 7 and s.done < 90:
                    s.required = 90
                    return False
                s.required = None
                s.level = stage
                return True

            def scan(*args):
                g = goals[s.level]
                s.percent = progress_percent(g)
                return g

            def race():
                if s.level == 7:
                    s.no_tickets = True
                    s.skip_reason = "余票不足"
                    return False
                self.assertEqual(s.level, 5)
                starts.append(s.level)
                goals[5] = {k: [a + 1, b] for k, (a, b) in goals[5].items()}
                s.ready = SimpleNamespace(car="Test", rating=123, fuel=2)
                s.after = SimpleNamespace(tickets=0)
                s.race_time = "01:12.000"
                s.bound_map = {}
                s.track_digest = "x"
                s.variant = None
                s.remaining -= 1
                return True

            s.enter, s.overview, s.scan, s.play_one = enter, overview, scan, race
            s.play()
            self.assertEqual(entries, [(7, 88), (5, 88), (7, 90)])
            self.assertEqual(starts, [5])
            data = json.loads(s.state.read_bytes())
            self.assertEqual((data["status"], data["resume"], data["done"]), ("tickets", 7, 90))
            self.assertEqual(len(data["history"]["5"]["last_race"]["gained"]), 2)
            self.assertIsNone(data["gate"])

    def test_overview_never_joins_74_to_count(self):
        s = object.__new__(Season)
        s.safe = Mock()
        s.text = "章节1章节2章节3章节4HYUNDAINVISI0N74155/428条件"
        s.rows = [
            dict(text=text, confidence=0.98, box=box)
            for text, box in [
                ("HYUNDAI", [194, 75, 142, 25]),
                ("N VISI0N 74", [194, 107, 202, 35]),
                ("155/428条件", [225, 149, 149, 28]),
            ]
        ]
        self.assertEqual(s.overview(), [155, 428])
        for other in ("74155/428条件", "155/429条件", "499/428条件"):
            s.rows[-1]["text"] = other
            with self.assertRaises(RuntimeError):
                s.overview()
        s.rows[-1]["text"] = "155/428条件"
        s.rows[1]["text"] = "OWL SP600"
        with self.assertRaises(RuntimeError):
            s.overview()

    def test_checkpoint_preserves_prior_history_and_readable_report(self):
        with TemporaryDirectory() as tmp:
            s = object.__new__(Season)
            s.log = Path(tmp) / "session"
            s.log.mkdir()
            s.state = Path(tmp) / "resume.json"
            s.level, s.done, s.total = 3, 155, 428
            s.record = Mock()
            s.assigned = "Hyundai IONIQ 5 N"
            s.gate = (12, 200)
            s.failed = {3: "缺油"}
            s.fuel_due = 1797400900
            s.checkpoint("skipped", 3, {"氮气爆发:4": [2, 7]})
            s.required = 200
            s.checkpoint("locked", 12)
            data = json.loads(s.state.read_bytes())
            self.assertEqual(data["history"]["3"]["reason"], "缺油")
            self.assertEqual(data["history"]["3"]["fuel_due"], s.fuel_due)
            self.assertEqual(data["resume"], 12)
            self.assertNotIn("refill_limit", data)
            report = (Path(tmp) / "progress.txt").read_text("utf8")
            for t in ["155/428", "还差 45", "2/7  氮气爆发:4", "缺油"]:
                self.assertIn(t, report)
            self.assertNotIn("阶段 1 ·", report)

    def test_receipt_precedes_rescan_and_survives_interrupted_paging(self):
        with TemporaryDirectory() as tmp:
            s = object.__new__(Season)
            s.log = Path(tmp) / "session"
            s.log.mkdir()
            s.state = Path(tmp) / "resume.json"
            s.level, s.done, s.total = 3, 144, 428
            s.record = Mock()
            s.assigned = "test car"
            s.ready = SimpleNamespace(car="test car", rating=1234, fuel=1)
            s.last_unit_due = 501
            s.after = SimpleNamespace(tickets=0)
            s.race_time = "01:13.000"
            s.bound_map = dict(city="沙漠迷雾", track="古老奇观", event_id=35)
            s.variant, s.track_digest, s.ramps = "n74_shockwave", "abc", []
            s.checkpoint("receipt", 3, {"氮气爆发:4": [6, 7]})
            first = json.loads(s.state.read_bytes())["history"]["3"]["last_race"]
            self.assertTrue(first["awaiting_scan"])
            self.assertEqual(first["tickets"], 0)
            self.assertIn("赛前读数", (Path(tmp) / "progress.txt").read_text("utf8"))
            s.log = Path(tmp) / "resumed"
            s.log.mkdir()
            s.checkpoint("rescanned", 3, {"氮气爆发:4": [7, 7]})
            second = json.loads(s.state.read_bytes())["history"]["3"]["last_race"]
            self.assertEqual(second["gained"], ["氮气爆发:4"])
            self.assertEqual(second["time"], first["time"])
            self.assertNotIn("awaiting_scan", second)

            from ma9_agent.n74 import waiting_levels

            s.gate = (12, 200)
            s.waiting_for = dict(stage=3, until=563)
            s.checkpoint("waiting", 12)
            state = json.loads(s.state.read_bytes())
            self.assertEqual(state["stage"], 12)
            self.assertEqual(state["waiting_for"], s.waiting_for)
            self.assertEqual(waiting_levels(state["history"], 500), {3})
            self.assertFalse(waiting_levels(state["history"], 502))
            self.assertIn("复查阶段 3", (Path(tmp) / "progress.txt").read_text("utf8"))

    def test_inspection_cannot_start_or_authorize_refill(self):
        s = object.__new__(Season)
        s.args = player_options("")
        s.racing = False
        s.remaining = 0
        s.level = 3
        s.inspect_car = Mock(return_value=True)
        s.refill_tickets = s.drive = Mock()
        with self.assertRaises(RuntimeError):
            s.play_one()
        s.inspect_car.assert_not_called()
        s.drive.assert_not_called()

    def test_timer_only_prompts_recheck_once(self):
        from ma9_agent.n74 import waiting_levels, fuel_seconds, saved_gate

        row = dict(text="01小时23分后补充", box=[473, 608, 151, 23], confidence=0.97)
        self.assertEqual(fuel_seconds([row]), 4980)
        self.assertEqual(fuel_seconds([dict(row, text="28分02秒后补充")]), 1682)
        self.assertIsNone(fuel_seconds([dict(row, text="50蓝币跳过")]))
        self.assertIsNone(fuel_seconds([dict(row, text="01小时99分后补充")]))
        hist = {
            "2": dict(fuel_due=501, reason="缺油"),
            "3": dict(fuel_due=700, reason="缺车"),
            "6": dict(fuel_due=700, reason="缺油"),
            "9": dict(fuel_due=50000, reason="缺油"),
        }
        self.assertEqual(waiting_levels(hist, 500), {2})
        self.assertFalse(waiting_levels(hist, 502))
        s = object.__new__(Season)
        s.failed = {2: "缺油", 3: "缺车"}
        s.note = Mock()
        s.unavailable_levels = {2, 3}
        s.rechecked = set()
        s.history = lambda: hist
        with patch("ma9_agent.n74.time.time", return_value=502):
            s.refresh_empty()
            self.assertEqual(s.unavailable_levels, {3})
            s.unavailable_levels.add(2)
            s.failed[2] = "缺油"
            s.refresh_empty()
            self.assertEqual(s.unavailable_levels, {2, 3})
        self.assertEqual(saved_gate(dict(gate=[12, 200], total=428)), 12)
        for bad in ([11, 200], [2, -1], [6, 1], [], [2, True], None, "[12,200]"):
            self.assertIsNone(saved_gate(dict(gate=bad, total=428)))

    def test_waiting_budget_is_opt_in_and_never_buys_tickets(self):
        from ma9_agent.n74_options import wait_budget

        self.assertEqual(wait_budget(player_options('{"plan":"available"}')), 0)
        self.assertEqual(wait_budget(player_options('{"plan":"wait"}')), 3600)
        for plan in ("preview", "once", "five"):
            opts = player_options(json.dumps({"plan": plan}))
            opts.wait_minutes = 12
            with self.assertRaises(ValueError):
                wait_budget(opts)

    def test_gate_wait_needs_a_real_timer_and_revalidates_before_input(self):
        s = object.__new__(Season)
        s.record, s.note, s.tap, s.read, s.check = Mock(), Mock(), Mock(), Mock(), Mock()
        s.done, s.gate, s.remaining = 155, (12, 200), 5
        s.overview = Mock(return_value=[s.done, 428])
        s.checkpoint = Mock()
        s.no_tickets = False
        s.refill, s.racing, s.auto = SimpleNamespace(enabled=False), True, True
        s.unavailable_levels, s.rechecked, s.failed = {2, 8}, set(), {8: "缺油"}
        s.frame, s.rows = None, []
        s.history = lambda: {
            "2": dict(reason="缺油", fuel_due=530, goals={"累计桶滚:2": [0, 2]}),
            "6": dict(reason="缺油", fuel_due=516, goals={"赢得比赛": [2, 3]}),
            "8": dict(reason="缺油", fuel_due=600, goals={"赢得比赛": [2, 3]}),
            "9": dict(reason="缺车", fuel_due=515, goals={"赢得比赛": [2, 3]}),
        }
        s.pick_recovery = Mock(return_value=8)
        with patch("ma9_agent.n74.time.time", return_value=500), patch(
            "ma9_agent.n74.time.monotonic", side_effect=[1, 180, 1, 180]
        ), patch("ma9_agent.n74.read_balances", return_value=(10, 50)) as wallet:
            s.wait_remaining = 90
            self.assertIsNone(s.wait_for_fuel())
            self.assertFalse(s.read.called)
            s.wait_remaining = 900
            wallet.side_effect = [(10, 50), (10, 50), (9, 50)]
            with self.assertRaisesRegex(RuntimeError, "余额变化"):
                s.wait_for_fuel()
            s.pick_recovery.assert_not_called()
            wallet.side_effect = None
            self.assertEqual(s.wait_for_fuel(), 8)
            self.assertEqual(s.unavailable_levels, {2})
            self.assertEqual(s.rechecked, {8})
            self.assertIsNone(s.wait_for_fuel())
            self.assertEqual(s.wait_remaining, 576)
            s.checkpoint.assert_called_with("waiting", 12)
        s.rechecked.clear()
        s.check.side_effect = RuntimeError("stop")
        with patch("ma9_agent.n74.time.time", return_value=500), patch(
            "ma9_agent.n74.read_balances", return_value=(10, 50)
        ), patch("ma9_agent.n74.time.sleep") as pause:
            with self.assertRaisesRegex(RuntimeError, "stop"):
                s.wait_for_fuel()
            pause.assert_not_called()
        s.tap.assert_not_called()

    def test_card_missing_or_double_progress_fails_closed(self):
        from ma9_agent.n74 import consistent_goals, progress_percent

        goals = {str(i): [2, 5] for i in range(6)}
        self.assertTrue(consistent_goals(4, goals, 40))
        self.assertFalse(consistent_goals(4, goals, None))
        fewer = dict(list(goals.items())[1:])
        self.assertFalse(consistent_goals(4, fewer, 40))
        for a in (0, 1, 4):
            changed = dict(goals)
            changed["0"] = [a, 5]
            self.assertFalse(consistent_goals(4, changed, progress_percent(changed), goals))
        s = object.__new__(Season)
        s.scan_pages = Mock(side_effect=[fewer, goals])
        s.level = 4
        s.percent = 40
        s.record = s.note = Mock()
        self.assertEqual(s.scan(), goals)
        self.assertEqual(s.scan_pages.call_count, 2)

    def test_continue_animation_demands_two_new_frames(self):
        s = object.__new__(Season)
        s.read = Mock()
        s.hub = Mock(side_effect=[True, False, True, True])
        s.check_page = Mock(return_value=(100, 200))
        self.assertEqual(s.stable(), (100, 200))
        self.assertEqual(s.read.call_count, 3)
        s.hub = Mock(side_effect=[True, False, True])
        s.check_page = Mock(side_effect=[(100, 200), (99, 200)])
        with self.assertRaisesRegex(RuntimeError, "余额变化"):
            s.stable()

    def test_stunt_and_nitro_adjustments_keep_baseline(self):
        from ma9_agent.n74 import special_targets, local_plan

        doc = {
            "schema_version": 2,
            "city": "花都疾驰",
            "track": "ARC DE TRIOMPHE",
            "status": "scouted",
            "nitro_policy": {},
            "actions": [dict(action="swipe_left", progress_gte=28)],
        }
        goals = {"完美氮气:3": [0, 8], "赢得比赛": [5, 5], "打破比赛用时纪录:01:16": [1, 1]}
        self.assertEqual(special_targets(goals, 43), {"perfect"})
        goals["赢得比赛"] = [4, 5]
        self.assertFalse(special_targets(goals, 36))
        self.assertGreaterEqual(
            sum(a["action"] == "nitro_blue" for a in local_plan(doc, {"perfect"}, [])["actions"]), 3
        )
        self.assertGreaterEqual(
            sum(a["action"] == "hold_drift" for a in local_plan(doc, {"drift"}, [])["actions"]), 3
        )
        self.assertEqual(doc["actions"], [dict(action="swipe_left", progress_gte=28)])

    def test_player_options_cannot_inherit_a_purchase(self):
        for mode, limit in (("preview", 0), ("available", 0), ("once", 1), ("five", 5)):
            a = player_options(json.dumps({"plan": mode}))
            self.assertEqual((a.auto, a.refill, refill_budget(a)), (mode != "preview", bool(limit), limit))
        self.assertFalse(player_options("").rounds)
        with self.assertRaises(ValueError):
            player_options('{"plan":"preview","plan":"five"}')
        for bad in ({"plan": "once", "mode": "preview"}, {"plan": True}, {"plan": "fuel"}, [], None, {}):
            with self.assertRaises(ValueError):
                player_options(json.dumps(bad))
        for enabled, limit in ((False, 1), (True, True), (True, 0), (1, 1), (True, 6), (True, "1")):
            a.refill = enabled
            a.refill_limit = limit
            with self.assertRaises(ValueError):
                refill_budget(a)

    def test_new_permit_requires_verified_previous_purchase(self):
        s = object.__new__(Season)
        s.record = Mock()
        s.refill_limit = 2
        s.refills_used = 0
        s.refill_tokens = 0
        before = Hub("N74-4", 2, 1, (345, 230), ())
        after = Hub("N74-4", 2, 10, (300, 230), ())
        quote = Quote(1, 45, 345, 230)
        with TemporaryDirectory() as tmp, patch.object(DailyEvents, "complete_refill") as complete:
            s.root = Path(tmp)
            s.refill = Refill(s.root, True)
            path = s.refill.reserve(before, quote)
            with self.assertRaises(RuntimeError):
                s.complete_refill(path, before, quote)
            self.assertTrue(s.refill.spent)
            s.refills_used = 0
            s.refill_tokens = 0
            complete.side_effect = lambda path, b, q: s.refill.confirm(path, b, after, q)
            s.complete_refill(path, before, quote)
            self.assertFalse(s.refill.spent)
            s.complete_refill(s.refill.reserve(before, quote), before, quote)
            self.assertTrue(s.refill.spent)
            self.assertEqual(s.refill_tokens, 90)
            with self.assertRaises(RuntimeError):
                s.refill.reserve(before, quote)

    def test_gate_search_skips_ranks_and_unavailable_then_resumes(self):
        s = object.__new__(Season)
        s.note = s.record = s.checkpoint = Mock()
        s.done, s.total = 145, 428
        s.auto = True
        s.gate = None
        s.overrides = {}
        s.failed = {}
        s.unavailable_levels = {7, 8, 9, 10}
        hist = {str(i): {"goals": {"赢得比赛": [1, 1]}} for i in (2, 3, 4, 5)}
        hist["2"]["goals"] = {"累计桶滚:3": [0, 5]}
        hist["4"]["goals"] = {"赢得比赛": [2, 8], "用时1": [3, 8]}
        hist["5"]["goals"] = {"赢得比赛": [1, 3]}
        s.history = lambda: hist

        def enter(level):
            self.assertTrue(valid(level))
            if level == 12 and s.done < 180:
                s.required = 180
                return False
            s.level = level
            return True

        s.enter = enter
        s.visit(12)
        self.assertEqual(s.level, 4)
        self.assertEqual(s.gate, (12, 180))
        s.skip_level("缺油")
        self.assertEqual(s.pick_recovery(145), 5)
        s.unavailable_levels.add(5)
        self.assertIsNone(s.pick_recovery(179))
        s.done = 180
        s.visit(s.pick_recovery(s.done))
        self.assertEqual(s.level, 12)
        self.assertIsNone(s.gate)

    def test_override_strict_scope(self):
        path = Path(__file__).resolve().parents[2] / "data/generated/all_261_strategies_v2.json"
        base = json.loads(path.read_bytes())["tracks"]["沙漠迷雾"]["古老奇观"]
        plan = dict(base, actions=[dict(action="swipe_right", progress_gte=23)])
        item = dict(stage=3, car="Hyundai IONIQ 5 N", rating=1200, condition="累计桶滚:2", strategy=plan)
        ready = SimpleNamespace(car=item["car"], rating=1200)
        goals = {"累计桶滚:2": [1, 7], "赢得比赛": [8, 8]}
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()

            def load(*items):
                (root / "config/n74-routes.json").write_text(json.dumps({"N74": items}), encoding="utf8")
                return load_overrides(root)

            self.assertEqual(load(item)[3], item)
            for bad in (
                dict(item, stage=6),
                dict(item, rating=True),
                dict(item, extra="buy"),
                dict(
                    item, strategy=dict(plan, actions=[dict(action="tap", target=[12, 42], progress_gte=4)])
                ),
            ):
                with self.assertRaises(ValueError):
                    load(bad)
            with self.assertRaises(ValueError):
                load(item, item)
        copy = match_override(item, ready, goals, base)
        self.assertEqual(copy["actions"], plan["actions"])
        copy["actions"].clear()
        self.assertTrue(plan["actions"])
        self.assertTrue(base["actions"])
        self.assertIsNone(match_override(item, ready, dict(goals, 赢得比赛=[7, 8]), base))
        self.assertIsNone(match_override(item, ready, {"累计桶滚:2": [7, 7]}, base))
        self.assertIsNone(match_override(item, ready, goals, dict(base, event_id=500)))
        self.assertIsNone(match_override(dict(item, rating=1210), ready, goals, base))
