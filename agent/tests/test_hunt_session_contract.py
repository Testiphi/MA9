"""Ticketed daily integration. Rank and objective pages never share a launch or refill."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from ma9_agent.engine.chart import Fail, Finish, Go, Press, Wait
from ma9_agent.engine.car_picker import PickerResult, PickerStatus
from ma9_agent.engine.daily_event_flow import HuntRound, _direct_hunt_detail, _choose_hunt
from ma9_agent.engine.daily_event_host import resolve_daily_event_route, run_android_daily_event_task
from ma9_agent.engine.daily_event_pages import HuntEntry
from ma9_agent.engine.hunt_objectives import HuntObjective
from ma9_agent.engine.hunt_session import HuntSession, hunt_hub, scan_hunt


def board(progress=0, spin=True):
    return (
        HuntObjective("car_timed", "Dodge Viper ACR", 34000, progress, 8, reward="blueprint"),
        HuntObjective("car_timed", "Ferrari Roma", 31750, 0, 8, reward="blueprint"),
        *(HuntObjective("timed", target_ms=n, reward="pack") for n in (35000, 36000, 37000)),
        HuntObjective("spin", amount=4, reward="pack", met=spin),
        HuntObjective("finish", done=1, total=1, reward="blueprint"),
        HuntObjective("car_timed", "Miura", 31000, 0, 1, reward="key", locked=True),
    )


def context(ranked=False):
    state = HuntSession(ranked)
    port = NS(hunt_session=state, host=Mock(), choose=Mock(), event_arg=state.event, ticket_refiller=None)
    run = NS(memo=HuntRound(port), purse=Mock(), log=Mock(), inputs=0, watched=3, streak=2)
    page = NS(facts=dict(car_title="Miura", event_kind=state.event, tickets=4, ticket_cost=2,
                         pending_count=0, pass_locked=False, rank_status="new" if ranked else None),
              read=NS(controls={"选车": True}))
    run.purse.read.return_value = (100, 100000)
    return run, page, port, state


class HuntSessionTests(unittest.TestCase):
    def test_gallery_veto_stops_without_recovery_or_ticket_authority(self):
        from ma9_agent.engine.daily_event_flow import _seek_gallery
        from ma9_agent.engine.recovery import Fault
        for phase in ("gallery_risk", "gallery_input_unconfirmed"):
            run, _, port, _ = context()
            port.last_error_facts = {"phase": phase}
            port.seek_gallery = Mock(return_value=False)
            self.assertEqual(_seek_gallery(run), Fail(Fault.HOST, phase))
            port.choose.assert_not_called()
            self.assertIsNone(port.ticket_refiller)

    def test_hunt_exit_explains_a_weak_garage_and_only_flags_a_current_start(self):
        from ma9_agent.engine.bridge import BridgeSummary
        from ma9_agent.engine.campaign import Report
        summary = BridgeSummary(True, "completed", "empty", 0, 0, 0,
                                Report("finished", "goal", {}, {}), facts={"reason": "hunt_stop_loss"},
                                loot_meta={"hunt": {"hunt_advice": "建议升级，预计满足 1/4 项车包条件"}})
        def result():
            return run_android_daily_event_task(NS(context=NS(), storage=NS(bundle_root="."), _emit_log=Mock()),
                                               "daily_events", dict(event="hunt", mode="race", rounds=1),
                                               0., "stop", Mock(return_value=summary), lambda *args: args)
        self.assertIn("建议升级", result()[3])
        summary.report = Report("halted", "host: gallery_risk", {}, {})
        self.assertIn("疑似价格", result()[3])
        self.assertNotIn("suspected_start", result()[-1])
        summary.race_in_flight = True
        self.assertTrue(result()[-1]["suspected_start"])
        self.assertNotIn("疑似价格", result()[3])

    def test_same_gallery_position_cannot_switch_hunts(self):
        entry = HuntEntry("进入", (640, 680), title="Miura", ranked=False)
        self.assertTrue(entry.same(HuntEntry("进入", (642, 680), title="Miura", ranked=False)))
        self.assertFalse(entry.same(HuntEntry("进入", (640, 680), title="Miura", ranked=True)))
        self.assertFalse(entry.same(HuntEntry("进入", (640, 680), title="Nissan", ranked=False)))

    def test_rank_requires_own_selection_zero_record_and_one_entry(self):
        for rank in (False, True):
            run, page, port, state = context(rank)
            page.facts["event_kind"] = "hunt" if rank else "hunt_rank"
            self.assertEqual(hunt_hub(run, page).result, "closed")
        run, page, port, state = context(True)
        page.facts.update(rank_status="done")
        self.assertEqual(hunt_hub(run, page).result, "goal")
        page.facts.update(rank_status="unknown")
        self.assertIsInstance(hunt_hub(run, page), Wait)
        page.facts.update(rank_status="new", ticket_cost=1)
        self.assertIsInstance(hunt_hub(run, page), Wait)
        page.facts.update(ticket_cost=2)
        self.assertEqual(hunt_hub(run, page).control, "选车")
        run.inputs = 1
        self.assertIsInstance(hunt_hub(run, page), Wait)
        self.assertIsInstance(_choose_hunt(run), Fail)
        port.choose.assert_not_called()
        run.memo.rank_detail = Mock()
        run.memo.rank_detail.observe.return_value = PickerResult(PickerStatus.READY, facts={"score": 3920})
        self.assertEqual(_direct_hunt_detail(run, page), Go("launch"))
        state.settled(port, {"ranking_recorded": True}, NS(ok=True), 32111)
        self.assertEqual(state.end_if_done().result, "goal")
        self.assertTrue(state.report["ranking_recorded"])
        self.assertEqual(hunt_hub(run, page).result, "goal")
        self.assertEqual(resolve_daily_event_route("hunt_rank")[2], "hunt_rank")
        for cap in (5, -1):
            execute = Mock(return_value=Mock(loot_meta={}, settled_facts=[], booked_rounds=1, played_rounds=1,
                                             report=NS(status="finished"), race_in_flight=False))
            session = NS(context=NS(), storage=NS(bundle_root=None), _emit_log=Mock())
            run_android_daily_event_task(session, "daily_events", dict(event="hunt_rank", mode="race", rounds=cap),
                                         0., "stop", execute, Mock())
            self.assertEqual(execute.call_args.kwargs["max_rounds"], 1)

    def test_lock_and_incomplete_board_never_arm_a_refill(self):
        run, page, port, state = context()
        page.facts.update(pass_locked=True, tickets=0)
        self.assertEqual(hunt_hub(run, page).result, "closed")
        page.facts.update(pass_locked=False)
        self.assertEqual(hunt_hub(run, page), Go("hunt_scan"))
        with patch("ma9_agent.engine.hunt_session.read_hunt_board", return_value=(board(), False)):
            self.assertIsInstance(scan_hunt(run), Finish)
        self.assertIn("hunt_advice", state.report)
        self.assertEqual(hunt_hub(run, page).result, "empty")
        self.assertIsNone(run.memo.refill_request)
        port.choose.assert_not_called()
        run.purse.interrupt.assert_called_once()

    def test_generic_green_badges_do_not_exhaust_independent_blueprints(self):
        run, page, port, state = context()
        self.assertEqual(hunt_hub(run, page), Go("hunt_scan"))
        with patch("ma9_agent.engine.hunt_session.read_hunt_board", return_value=(board(), True)):
            self.assertEqual(scan_hunt(run), Go("hub"))
            self.assertEqual(state.plan.priority_cars[0], "Dodge Viper ACR")
            self.assertIsInstance(hunt_hub(run, page), Press)
            state.settled(port, dict(selection={"vehicle_title": "Dodge Viper ACR"},
                                     detail={"score": 2827}), NS(ok=True), 34500)
        self.assertEqual(state.plan.priority_cars[0], "Ferrari Roma")
        self.assertEqual(state.report["hunt_rounds"][0]["met"], 4)
        self.assertEqual(state.report["hunt_rounds"][0]["total"], 4)
        self.assertFalse(state.report["hunt_rounds"][0]["blueprint_progress"])
        self.assertIsNone(state.end_if_done())
        page.facts.update(car_title="Another car")
        self.assertIsInstance(hunt_hub(run, page), Fail)

    def test_two_weak_leaders_notify_and_end_before_another_car(self):
        run, page, port, state = context()
        hunt_hub(run, page)
        with patch("ma9_agent.engine.hunt_session.read_hunt_board", return_value=(board(spin=False), True)):
            scan_hunt(run)
            for name, score, top in [("Dodge Viper ACR", 2827, False), ("Miura", 3575, True),
                                     ("Maserati Alfieri", 3209, True)]:
                self.assertIsNone(state.end_if_done())
                facts = {"vehicle_title": name, "hunt_fallback": top}
                state.after_pick(PickerResult(PickerStatus.READY, facts=facts))
                state.settled(port, dict(selection=facts, detail={"score": score}), NS(ok=True), 36400)
        self.assertEqual(state.end_if_done().result, "empty")
        self.assertIn("1/4", state.report["hunt_advice"])
        self.assertIn("升级", state.report["hunt_advice"])
        page.facts.update(tickets=0)
        self.assertEqual(hunt_hub(run, page).result, "empty")
        self.assertIsNone(run.memo.refill_request)

    def test_shortfall_avoids_buying_more_attempts_when_tickets_run_out(self):
        run, page, port, state = context()
        hunt_hub(run, page)
        with patch("ma9_agent.engine.hunt_session.read_hunt_board", return_value=(board(), True)):
            scan_hunt(run)
            state.settled(port, dict(selection={"vehicle_title": "Dodge Viper ACR"},
                                     detail={"score": 2827}), NS(ok=True), 36300)
        page.facts.update(tickets=1)
        with patch("ma9_agent.engine.hunt_session.prepare_if_allowed") as request:
            self.assertEqual(hunt_hub(run, page).result, "empty")
            request.assert_not_called()
        self.assertIn("2/4", state.report["hunt_advice"])

    def test_single_event_lease_stays_bound_to_its_title(self):
        run, page, port, state = context()
        self.assertEqual(hunt_hub(run, page), Go("hunt_scan"))
        with patch("ma9_agent.engine.hunt_session.read_hunt_board", return_value=(board(), True)):
            scan_hunt(run)
        page.facts.update(tickets=1)
        with patch("ma9_agent.engine.hunt_session.prepare_if_allowed", return_value=True) as request:
            self.assertIsInstance(hunt_hub(run, page), Press)
            request.assert_called_once_with(run, page, "hunt", "Miura")
