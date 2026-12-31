"""Host callbacks do not supply fuel, select a car, enter a race, or weaken eligibility."""
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock

from ma9_agent.engine.car_picker import CarCandidate, CarPicker, PickerResult, PickerStatus
from ma9_agent.engine.chart import Go, Wait
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.loot_flow import _await_loot_hub, at_daily_gallery
from ma9_agent.engine.recovery import Fault


def candidate(name):
    return CarCandidate(name, name, 3000, 3500, 1, 4, 4, 5, (150, 100), (80, 80, 100, 130), True, False)


def picker(callback):
    return CarPicker(Mock(), Mock(), Mock(), Mock(), Mock(), tap_fn=Mock(), fuel_popup=callback)


class FuelPopupTests(TestCase):
    def test_dialog_before_page_classification_and_next_car(self):
        hook = Mock(return_value="skip")
        p, car, other = picker(hook), candidate("Car A"), candidate("Car B")
        unknown = NS(page=None)
        p.gateway.look.return_value = unknown
        p.clock.monotonic.return_value = 0.0
        p.scroller.garage_pages = {"garage"}
        stopped = p._confirm_detail_landing(car, Mock())
        self.assertEqual(stopped.reason, "fuel_temporarily_skipped")
        hook.assert_called_once_with(car, unknown)
        p.gateway.press.return_value = NS(dispatched=True)
        p._scan = Mock(side_effect=[stopped, PickerResult(PickerStatus.READY, candidate=other)])
        self.assertIs(p.pick().candidate, other)
        p.gateway.press.assert_called_once_with("返回", Effect.BACK)
        self.assertIn("cara", p.fuel_skipped)
        p.tap_fn.assert_not_called()

    def test_unknown_action_and_unconfirmed_exit_do_not_retry(self):
        p, car = picker(Mock(return_value="other")), candidate("Car A")
        answer = p._confirm_detail_landing(car, Mock())
        self.assertEqual((answer.status, answer.fault), (PickerStatus.UNSURE, Fault.HOST))
        p.gateway.press.return_value = NS(dispatched=False)
        p._scan = Mock(return_value=PickerResult(PickerStatus.UNSURE, "fuel_temporarily_skipped", car))
        self.assertEqual(p.pick().reason, "fuel_return_unconfirmed")
        p._scan.assert_called_once()
        p.tap_fn.assert_not_called()

    def test_free_refill_does_not_bypass_detail_or_race_checks(self):
        callback = Mock(side_effect=["refueled"] + [None] * 21)
        p = picker(callback)
        p.gateway.look.return_value = NS(page=None, risk=NS(level=NS(name="CLEAR")))
        answer = p._confirm_detail_landing(candidate("Car A"), Mock())
        self.assertIs(answer.status, PickerStatus.UNSURE)
        p.tap_fn.assert_not_called()
        p.gateway.press.assert_not_called()


class NavigationBudgetTests(TestCase):
    def test_only_enter_transfers_gallery_to_an_independent_hub_read(self):
        run = NS(purse=Mock(), watched=0, streak=1, memo=NS(claim_attempts=0))
        for label, dest in (("进入", "entry_wait"), ("领取", None)):
            page = NS(facts={}, read=NS(controls={"战利品入口": NS(label=label)}))
            decision = at_daily_gallery(run, page)
            self.assertEqual((decision.control, decision.effect, decision.then),
                             ("战利品入口", Effect.OPEN, dest))
        self.assertIsInstance(_await_loot_hub(run, page), Wait)
        run.watched, run.streak = 12, 4
        self.assertEqual(_await_loot_hub(run, page), Go("approach"))
