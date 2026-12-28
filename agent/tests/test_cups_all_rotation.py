"""Tests for hands-free DCBAS all-cups auto-chain mode (``cups_all`` / ``CupsRotation``)."""
from __future__ import annotations

from unittest.mock import Mock, patch
from types import SimpleNamespace
import unittest
from ma9_agent.engine.gallery_navigation import GallerySweep

from ma9_agent import daily_event_screen as screen
from ma9_agent.android_host import AndroidHostSession
from ma9_agent.engine.chart import Outcome
from ma9_agent.engine.car_picker import CarCandidate, PickerResult, PickerStatus
from ma9_agent.engine.cups_rotation import CupsRotation
from ma9_agent.engine.daily_event_flow import CUPS_EVENT_CHART, CupsEventJob
from ma9_agent.engine.daily_event_host import resolve_daily_event_route
from ma9_agent.engine.evidence import Car
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Drive
from engine_kit import FIGURES, Rig, Screen, car, spec


def _cand(cid: str, title: str, score: int = 2500) -> CarCandidate:
    return CarCandidate(
        vehicle_id=cid, title=title, score=score, max_score=score,
        fuel=5, capacity=5, stars=5, max_stars=5,
        point=(200, 300), box=(100, 180, 454, 227),
        playable=True, uncertain=False,
    )


class CupsAllAutoChainTests(unittest.TestCase):
    def test_android_entry_for_rotation_and_single_rank(self):
        session = Mock()
        session._stop_fn.return_value = session._probe_live_account_conflict.return_value = False
        with patch("ma9_agent.event_refill.pending_event_refill", return_value=False), \
                patch("ma9_agent.engine.bridge.gray_engine_enabled", return_value=True), \
                patch("ma9_agent.engine.bridge.run_android_bridged_task") as bridge:
            for opts in (dict(event="cups_all", mode="preview"), dict(event="cups", mode="preview"),
                         dict(event="hunt_rank", mode="race", rounds=5),
                         dict(event="hunt_rank", mode="race", rounds=-1, run_limit="available")):
                original = opts.copy()
                result = AndroidHostSession._run_ticket_event(session, "daily_events", opts, 0.)
                self.assertIs(result, bridge.return_value)
                self.assertEqual(original, opts)
                routed = bridge.call_args.args[2]
                self.assertEqual(routed["event"], opts["event"])
                if opts["event"] == "hunt_rank":
                    self.assertEqual(routed["rounds"], 1)
                    self.assertEqual(routed.get("run_limit", "one"), "one")
            self.assertEqual(bridge.call_count, 4)

    def test_final_retirement_reports_the_whole_sweep(self):
        for result, reason in (("closed", "pass_required"), ("empty", "no_car_with_fuel")):
            rot = CupsRotation()
            port = SimpleNamespace(cups_rotation=rot, _inspected_tiles=[], _sweep=GallerySweep())
            gateway = Mock()
            gateway.observer.catalog.pages = DEFAULT_REGISTRY.catalog_for(("daily.cups",)).pages
            job = CupsEventJob(gateway, Mock(), port, target_grade="cups")
            job.engine.run = Mock(side_effect=[
                Outcome("finished", "goal", "hub", facts={"grade": "D"}),
                *(Outcome("finished", "empty", "choose", facts={"grade": g, "reason": "no_car_with_fuel"})
                  for g in "CBA"),
                Outcome("finished", result, "hub", facts={"grade": "S", "reason": reason}),
            ])
            out = job.run()
            self.assertEqual((out.kind, out.result, out.state), ("finished", "empty", "hub"))
            self.assertEqual(out.facts["reason"], "all_open_cups_finished")
            self.assertEqual(out.facts["completed_cup_grades"], ["D"])
            self.assertEqual(set(out.facts["exhausted_cup_grades"]), set("CBA" if result == "closed" else "CBAS"))

    def test_route_resolution_and_chart_validity(self):
        self.assertEqual(resolve_daily_event_route("cups_all"), ("daily.cups", "全部杯赛连刷（D~S杯）", "cups"))
        self.assertEqual(resolve_daily_event_route("cups"), ("daily.cups", "杯赛蓝币", "cups"))
        self.assertEqual(resolve_daily_event_route("B"), ("daily.cups", "B级杯", "B"))
        pages = DEFAULT_REGISTRY.catalog_for(("daily.cups",)).pages
        self.assertEqual(CUPS_EVENT_CHART.problems(pages), [])

    def test_chains_open_cups_skipping_completed_fuel_drained_and_absent_grades(self):
        pages = DEFAULT_REGISTRY.catalog_for(("daily.cups",)).pages
        specs = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in pages.values()]

        # Open cups in gallery:
        #   - D: already all goals done (completed immediately -> chains to C)
        #   - C: pending goal, but all C-class cars out of fuel (exhausted -> chains to B)
        #   - B: pending goal, 1 car ready -> races 1 round and finishes!
        #   - A, S: not open today -> gallery sweep finishes cleanly with all_open_cups_finished!
        open_cups = {
            "D": (screen.Goal("KTM X-Bow GTX", 1, 1, 60),),
            "C": (screen.Goal("Pininfarina H2 Speed", 0, 1, 75),),
            "B": (screen.Goal("Lamborghini Huracan EVO Spyder", 0, 1, 100),),
        }
        state = {
            "page": "daily_gallery",
            "active_grade": None,
            "tickets": 5,
            "wallet": (2000, 50000),
            "raced_grades": [],
        }

        def current():
            b, c = state["wallet"]
            w = dict(blue_tokens=b, coins=c)
            p = state["page"]
            if p == "daily_gallery":
                return Screen("daily_gallery", w, buttons=("返回",))
            if p == "daily_cups_hub":
                g = state["active_grade"]
                goals = open_cups[g] + (screen.Goal("car2", 1, 1, 60), screen.Goal("car3", 1, 1, 75))
                return Screen(
                    "daily_cups_hub",
                    dict(w, grade=g, ranking_tab=False, goals=goals,
                         pending_cars=tuple(x.car for x in goals if x.pending),
                         tickets=state["tickets"], ticket_cost=1),
                    buttons=("比赛#选车", "返回"),
                )
            if p == "daily_event_garage":
                return Screen("daily_event_garage", w, buttons=("返回",))
            if p == "detail":
                scr = car((b, c), "开始#票券发车", score=4108, fuel=5, tank=5)
                return Screen("detail", dict(scr.facts, price=1, tickets=state["tickets"]),
                              buttons=("开始#票券发车", "返回"))
            if p == "solo_result":
                return Screen("solo_result", dict(race_time="00:44.000"), buttons=("继续",))
            if p == "rewards":
                return Screen("rewards", dict(coins_earned=4200, race_time="00:44.000"), buttons=("继续",))
            return Screen("daily_gallery", w, buttons=("返回",))

        rig = Rig(specs, current)
        self.addCleanup(rig.close)

        def on_tap(x, y):
            p = state["page"]
            if p == "daily_cups_hub":
                if state["active_grade"] in rot.retired:
                    state["page"] = "daily_gallery"
                    state["active_grade"] = None
                else:
                    state["page"] = "daily_event_garage"
            elif p == "daily_event_garage":
                state["page"] = "daily_cups_hub"
            elif p == "detail":
                state["tickets"] -= 1
                state["page"] = "racing"
            elif p == "solo_result":
                state["page"] = "rewards"
            elif p == "rewards":
                g = state["active_grade"]
                state["raced_grades"].append(g)
                open_cups[g] = (screen.Goal("Lamborghini Huracan EVO Spyder", 1, 1, 100),)
                state["wallet"] = (state["wallet"][0] + 100, state["wallet"][1] + 4200)
                state["page"] = "daily_cups_hub"
            return True

        rig.tap = on_tap
        rot = CupsRotation()

        class Port:
            def __init__(self):
                self.cups_rotation = rot
                self._inspected_tiles = []
                self._sweep = GallerySweep()
                self.last_error_facts = {}

            def seek_gallery(self) -> bool:
                for g in ("D", "C", "B"):
                    if g not in rot.retired:
                        state["active_grade"] = g
                        state["page"] = "daily_cups_hub"
                        return True
                self._sweep.complete = True
                return False

            def choose(self, _run, grade: str, pending_cars: tuple[str, ...]) -> PickerResult:
                if grade == "C":
                    return PickerResult(PickerStatus.EMPTY, "no_car_with_fuel")
                state["page"] = "detail"
                cand = _cand("car_b", "Lamborghini Huracan EVO Spyder", score=4108)
                return PickerResult(
                    PickerStatus.READY, "selected_ready", candidate=cand,
                    car=Car(FIGURES, 4108, 5, 5), facts={"vehicle_title": cand.title},
                )

            def drive(self, entered, *, joining: bool, grade: str, rotation_track: str | None) -> Drive:
                entered()
                state["page"] = "solo_result"
                return Drive.FINISHED

        port = Port()
        job = CupsEventJob(rig.gateway, rig.clock, port, target_grade="cups", preview=False, journal=rig.journal)

        # Call 1: D is already done -> retires D -> enters C -> C out of fuel -> retires C -> enters B -> races B!
        out1 = job.run()
        self.assertEqual((out1.kind, out1.result), ("finished", "round"), rig.events[-12:])
        self.assertEqual(state["raced_grades"], ["B"])
        self.assertEqual(rot.completed, {"D"})
        self.assertEqual(rot.exhausted, {"C"})
        self.assertEqual(rot.played, {"B"})

        # Call 2: still on B hub -> B now completed -> retires B -> returns to gallery -> no A/S open -> clean goal!
        out2 = job.run()
        self.assertEqual((out2.kind, out2.result), ("finished", "empty"), rig.events[-12:])
        self.assertEqual(out2.facts["reason"], "all_open_cups_finished")
        self.assertEqual(rot.completed, {"B", "D"})
        self.assertEqual(rot.exhausted, {"C"})

    def test_zero_tickets_stops_immediately_without_chaining_other_cups(self):
        rot = CupsRotation()
        memo = SimpleNamespace(grade="D", port=SimpleNamespace(_inspected_tiles=[], _sweep=GallerySweep()))
        out = SimpleNamespace(kind="finished", result="empty", facts={"reason": "insufficient_tickets", "grade": "D"})
        self.assertFalse(rot.advance(memo, out, lambda *_a, **_k: None))
        self.assertEqual(rot.retired, frozenset())

    def test_no_open_cups_finishes_closed_cleanly(self):
        rot = CupsRotation()
        self.assertEqual(rot.exhausted_search().reason, "gallery_search_unconfirmed")
        fin = rot.exhausted_search(confirmed=True)
        self.assertEqual((fin.result, fin.facts["reason"]), ("closed", "no_open_cups"))

    def test_preview_tile_queries_real_cup_grade_templates_never_cup_cups(self):
        from pathlib import Path
        import numpy as np

        ev_dir = Path(__file__).resolve().parents[2] / "assets/resource/image/daily_events"
        rot = CupsRotation(completed={"D"})
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        # Must cleanly scan C/B/A/S templates without raising FileNotFoundError/KeyError for nonexistent cup_cups.
        self.assertIsNone(rot.preview_tile(frame, ev_dir, [], allow_slots=False, rows=[]))
        self.assertIsNone(rot.preview_tile(frame, ev_dir, [], allow_slots=True, rows=[]))


if __name__ == "__main__":
    unittest.main()
