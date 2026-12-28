"""Free loot requires live controls and fuel, not frame-to-frame OCR identity."""
from dataclasses import replace
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

from engine_kit import FIGURES, Rig
from test_loot_fast_path import RoundReplay, free_detail, CATALOG
from test_engine_loot_and_picker import _cand
from ma9_agent.engine.car_picker import CarPicker, LootCarPolicy
from ma9_agent.engine.car_picker import PickerResult, PickerStatus
from ma9_agent.engine.chart import Fail, Press, Wait
from ma9_agent.engine.evidence import Car, Observation, PageRead, Sighting
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.loot_flow import LootRound, at_loot_detail
from ma9_agent.engine.recovery import Fault


MISREAD = ("50.5", *FIGURES[1:])


def attempt():
    picked = PickerResult(PickerStatus.READY, car=Car(FIGURES, 3229, 6, 6))
    port = NS()
    memo = LootRound(port, selection=picked, before_launch=Mock(return_value=None))
    return NS(memo=memo, race=None, log=Mock(), purse=Mock(monitor=Mock(return_value=(None, 12000))))


def detail(seq, **overrides):
    facts = dict(figures=FIGURES, score=3229, tank=6, fuel=6, zero_ticket_verified=True,
                 touchdrive=True, playable=True, blue_tokens=None, coins=12000)
    return Sighting(Observation(seq, seq*.2), "detail", PageRead(facts={**facts, **overrides}))


class DetailReviewTests(unittest.TestCase):
    def test_ds_after_switch_does_not_compare_card_to_detail_or_need_a_score(self):
        frame, rows = free_detail()
        ready = CATALOG.read(Observation(2, .4, frame, rows))
        for score in (None, 1818):
            facts = dict(ready.facts, score=score, figures=None, tank=4, fuel=1, touchdrive=True)
            on = replace(ready, read=replace(ready.read, facts=facts))
            off = replace(ready, read=replace(ready.read, facts=dict(facts, touchdrive=False)))
            gateway = Mock()
            gateway.look.side_effect = [off, on]
            gateway.tracker.streak = 1
            switch = Mock(return_value=True)
            picker = CarPicker(gateway, Mock(), None, None, LootCarPolicy(), tap_fn=self.fail, switch_td_on=switch)
            picked = picker._confirm_detail_landing(_cand("ds", score=1976, cap=6), NS(swipes=3))
            self.assertEqual(picked.status, PickerStatus.READY)
            self.assertIs(picked.detail_sighting, on)
            self.assertEqual(picked.facts["score"], score or 1976)
            switch.assert_called_once_with()
            gateway.press.assert_not_called()

    def test_fresh_zero_ticket_can_use_another_reading_or_no_attributes(self):
        for row in (dict(score=None, tank=None, figures=None), dict(score=2834, figures=MISREAD, tank=5, fuel=3)):
            run = attempt()
            decision = at_loot_detail(run, detail(2, **row))
            self.assertIsInstance(decision, Press)
            self.assertEqual((decision.effect, decision.facts["score"]), (Effect.START_RACE, row["score"] or 3229))
            run.memo.before_launch.assert_called_once()

    def test_fuel_price_drive_and_readiness_are_still_mandatory(self):
        for changed, expected in ((dict(price=1), Fail(Fault.SPENDING, "unexpected_ticket_cost")),
                                  (dict(zero_ticket_verified=False), Wait("zero_ticket_unconfirmed")),
                                  (dict(playable=False), Wait("start_not_lit")),
                                  (dict(fuel=0), Fail(Fault.HOST, "car_not_ready")),
                                  (dict(fuel=-1), Fail(Fault.HOST, "car_not_ready")),
                                  (dict(touchdrive=False), Fail(Fault.HOST, "car_not_ready"))):
            run = attempt()
            self.assertEqual(at_loot_detail(run, detail(1, figures=MISREAD, **changed)), expected)
            run.memo.before_launch.assert_not_called()

    def test_real_launch_chart_runs_once_with_persistent_figures_and_score_disagreement(self):
        rig = Rig([])
        self.addCleanup(rig.close)
        frame, rows = free_detail()
        values = {"350.5": "250.5", "3,229": "3,100"}
        noisy = tuple(dict(row, text=values.get(row["text"], row["text"])) for row in rows)
        self.assertNotEqual(rows, noisy)
        replay = RoundReplay(rig, second=(frame, noisy))
        result = replay.job.run()
        self.assertEqual((result.kind, result.result), ("finished", "round"), rig.events)
        self.assertFalse(any(k == "loot_car_mismatch" for k, _ in rig.events))
        self.assertEqual([v["control"] for k, v in rig.events if k == "press" and v["page"] == "detail"], ["发车"])
        replay.cycle.authorize_loot.assert_called_once()
