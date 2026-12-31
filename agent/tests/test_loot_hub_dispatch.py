"""Garage entry must not be repeated on a hub frame captured before a slow transition."""
from types import SimpleNamespace as NS
import unittest

from engine_kit import Rig, Screen, spec
from ma9_agent.engine.chart import Chart, Engine, Finish, State
from ma9_agent.engine.gateway import Dispatch, Verdict
from ma9_agent.engine.loot_flow import LOOT_STATES, LootRound


class LootHubDispatchTests(unittest.TestCase):
    def visit(self, *, transition, ocr, sent=True, hold=False):
        hub = Screen("loot_hub", dict(blue_tokens=500, coins=10000, nav_node="daily.loot_hub", ticket_cost=0, ready=True), buttons=("比赛#选车",))
        garage = Screen("loot_garage")
        actions = []

        def current():
            if not actions or rig.clock.now - actions[0][0] < transition:
                return hub
            return garage

        def tap(x, y):
            actions.append((rig.clock.now, current().page))
            return sent

        rig = Rig([spec(p) for p in ("home", "loot_hub", "loot_garage", "receipt", "reveal", "detail", "menu")],
                  current, tap)
        self.addCleanup(rig.close)
        rig.reading = ocr
        held = []
        if hold:
            deliver = rig.gateway.press

            def hold_once(*args):
                if not held:
                    held.append(rig.clock.now)
                    return Dispatch(Verdict.HOLD, "page_changed")
                return deliver(*args)

            rig.gateway.press = hold_once
        chart = Chart("loot_hub_dispatch", "hub", {"hub": LOOT_STATES["hub"],
                                                    "approach": State("approach", run=lambda _: Finish("unexpected")),
                                                    "choose": State("choose", run=lambda run: Finish("chosen"))})
        outcome = Engine(chart, rig.gateway, rig.clock).run("daily.loot", LootRound(port=NS()))
        self.assertEqual(outcome.result, "chosen")
        self.assertFalse(rig.ledger.entries)
        return actions, held

    def test_slow_hub_ocr_cannot_send_an_extra_tap_into_the_garage(self):
        for sent in (True, False):
            for transition in (1., 3.5, 5.6, 7.5, 9.):
                with self.subTest(sent=sent, transition=transition):
                    actions, _ = self.visit(transition=transition, ocr=3.145, sent=sent)
                    self.assertEqual([page for _, page in actions], ["loot_hub"])

    def test_a_missed_input_can_be_retried_on_a_fresh_unchanged_hub(self):
        actions, _ = self.visit(transition=13., ocr=.05, sent=False)
        self.assertEqual([page for _, page in actions], ["loot_hub", "loot_hub"])
        self.assertGreaterEqual(actions[1][0] - actions[0][0], 10.)

    def test_a_gateway_hold_does_not_spend_a_dispatch_attempt(self):
        actions, held = self.visit(transition=.5, ocr=.05, hold=True)
        self.assertEqual([page for _, page in actions], ["loot_hub"])
        self.assertLess(actions[0][0] - held[0], 2.2)
