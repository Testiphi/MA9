"""Exercise real channel resolution, Gateway dispatch and Campaign scheduling without a device."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest

import json5

from engine_kit import Rig, Screen, spec
from ma9_agent import game_client as game
from ma9_agent.engine.campaign import Campaign, Plan
from ma9_agent.engine.chart import Outcome
from ma9_agent.engine.evidence import Risk
from ma9_agent.engine.ledger import PRESSED
from ma9_agent.engine.recovery import Fault, Recovery, Step


class Channels(unittest.TestCase):
    def test_interface_and_foreground_cover_the_same_fourteen_packages(self):
        ui = json5.loads((Path(__file__).resolve().parents[2] / "assets/interface.json").read_text("utf-8"))
        cases = ui["option"]["游戏渠道"]["cases"]
        self.assertEqual(len(game.CHANNEL_BY_PACKAGE), 14)
        self.assertEqual([case["name"] for case in cases], ["自动", *game.CLIENTS])
        for case in cases:
            name = case["pipeline_override"]["国服_开始唤醒"]["custom_action_param"]["channel"]
            self.assertEqual(name, case["name"])
            if name != "自动":
                port = SimpleNamespace(inspect=lambda: game.CLIENTS[name][0])
                ctx = SimpleNamespace(daily_game_port=port, tasker=SimpleNamespace(stopping=False))
                self.assertEqual(game.wake(ctx, inspect_only=True)["foreground"], name)

    def test_old_task_and_overlay_names(self):
        ctx = SimpleNamespace()
        self.assertEqual(game.selected_channel(ctx, "九游官包"), "灵犀/九游官服")
        ctx.get_node_data = lambda _: {"attach": {"channel": "九游官包"}}
        self.assertEqual(game.selected_channel(ctx, "三星"), "灵犀/九游官服")
        self.assertEqual(game.selected_channel(ctx, "仅检测"), "仅检测")
        self.assertNotIn("官服", game.CLIENTS)


NOTICE = Screen("notice", dict(kind="gameplay_mechanic_tip"), ("X#关闭",))
LOBBY = Screen("lobby", buttons=("返回",))
HUB = Screen("hub", buttons=("经典系列赛",))


class SoftRecovery(unittest.TestCase):
    def setup_page(self, *frames):
        script = iter(frames)
        rig = Rig([spec("notice", modal=True), spec("lobby"), spec("hub"), spec("detail"),
                   spec("daily_gallery"), spec("purchase", modal=True, hazard=True)],
                  lambda: next(script, frames[-1]))
        self.addCleanup(rig.close)
        self.rig, self.policy = rig, Recovery(gateway=rig.gateway)
        return rig

    def plan(self, fault=Fault.STUCK, **kwargs):
        return self.policy.plan("a", fault, self.rig.clock.wall(), **kwargs).step

    def test_confirm_guide_and_limit_across_faults_and_reload(self):
        rig = self.setup_page(NOTICE)
        for fault in (Fault.LOST, Fault.TRANSIENT):
            self.assertEqual(self.plan(fault), Step.RETRY)
        self.policy = Recovery(state=self.policy.state(), gateway=rig.gateway)
        self.assertEqual(self.plan(), Step.HALT)
        self.assertEqual(rig.taps, ["X#关闭"] * 2)

    def test_reenter_only_from_confirmed_parent(self):
        for parent, taps in ((HUB, ["返回", "经典系列赛"]), (LOBBY, ["返回"]),
                             (replace(HUB, words=("￥6",)), ["返回"])):
            rig = self.setup_page(LOBBY, LOBBY, parent)
            self.assertEqual(self.plan(), Step.RETRY if parent is HUB else Step.HALT)
            self.assertEqual(rig.taps, taps)

    def test_open_ledger_blocks_back_and_close_even_without_caller_flag(self):
        for screen in (NOTICE, LOBBY):
            for sent in (False, True):
                rig = self.setup_page(screen)
                rig.ledger.arm(rig.ledger.reserve("a"))
                if sent:
                    rig.ledger.advance(PRESSED)
                self.plan()
                self.assertFalse(rig.taps)
                self.assertEqual(rig.gateway.observer.seq, 0)

    def test_each_nonclear_grade_blocks_both_inputs(self):
        for screen in (NOTICE, LOBBY):
            for grade, words in zip(list(Risk)[1:], [("￥",), ("确认",), ("蓝币",), ("购买",), ("购买", "确认")]):
                rig = self.setup_page(screen, replace(screen, words=words))
                self.assertEqual(self.plan(), Step.HALT)
                self.assertIs(rig.gateway.tracker.last.risk.level, grade)
                self.assertFalse(rig.taps)

    def test_arming_during_resample_prevents_delivery(self):
        rig = self.setup_page(LOBBY)
        def frames():
            yield LOBBY
            rig.ledger.arm(rig.ledger.reserve("a"))
            yield LOBBY
        rig.screen = frames().__next__
        self.assertEqual(self.plan(), Step.HALT)
        self.assertFalse(rig.taps)

    def test_no_blind_fallback_or_unregistered_dismiss(self):
        for frame in (Screen(None), replace(NOTICE, facts={}), Screen("purchase", buttons=("X",)),
                      replace(NOTICE, buttons=("购买#关闭",)), replace(LOBBY, buttons=())):
            rig = self.setup_page(frame)
            self.assertEqual(self.plan(), Step.HALT)
            self.assertFalse(rig.taps)
        rig = self.setup_page(NOTICE, LOBBY)
        self.assertEqual(self.plan(), Step.HALT)
        self.assertFalse(rig.taps)

    def test_resources_park_only_proven_shortages(self):
        for facts in (dict(fuel=0), dict(tickets=0, ticket_cost=1), dict(pending_unlocked=0, pending_locked=2)):
            rig = self.setup_page(Screen("detail", facts))
            self.assertEqual(self.plan(), Step.PARK)
            self.assertFalse(rig.taps)
        self.setup_page(Screen("detail", dict(tickets=0, price=0)))
        self.assertNotEqual(self.plan(), Step.PARK)
        self.assertEqual(self.plan(reason="insufficient_tickets"), Step.PARK)
        self.assertEqual(self.plan(Fault.SPENDING, reason="no_fuel"), Step.RESTART)

    def test_campaign_runs_next_job_without_restart_or_wait(self):
        rig = self.setup_page(Screen("detail", dict(fuel=0)))
        runs = []
        first = SimpleNamespace(name="a", run=lambda: Outcome("failed", "stuck", "pick", Fault.STUCK))
        second = SimpleNamespace(name="b", run=lambda: runs.append(rig.clock.wall()) or Outcome("finished", "goal", "x"))
        campaign = Campaign([Plan(first), Plan(second)], rig.ledger, rig.clock, rig.folder / "board.json",
                            restart=None, recovery=self.policy)
        campaign.run(seconds=5)
        self.assertEqual(len(runs), 1)
        self.assertGreater(campaign.board["a"].parked_until, runs[0])
        self.assertFalse(rig.taps)
