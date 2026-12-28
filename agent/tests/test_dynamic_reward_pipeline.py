"""Offline reward choices through the Android bridge and the real carousel reader."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent.engine import dynamic_reward_picker as reward
from ma9_agent.engine.bridge import run_android_bridged_task
from ma9_agent.engine.chart import Wait
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gateway import Verdict
from ma9_agent.engine.host import ClassicHost
from ma9_agent.engine.mp_flow import claim_dynamic_reward
from ma9_agent.mp_reward_options import CatalogPicker, sanitize_reward_choices

ROOT = Path(__file__).resolve().parents[2]
NISSAN = "car_d55c79c386967123"
BMW = "car_e6c2db9365a25154"
GONE = "car_0000000000000000"


def page(seq, indices=range(5), *, end=False, missing=()):
    frame = np.full((720, 1280, 3), 24, dtype=np.uint8)
    rows = []

    def word(text, x, y, w=60, h=14):
        rows.append(dict(text=text, box=[x-w//2, y-h//2, w, h], confidence=.99))

    word("动态奖励", 122, 101, 130, 34)
    word("从这组奖励中选一个", 640, 232, 220, 30)
    word("确认", 640, 604, 64, 36)
    for i, index in enumerate(indices):
        x = 224 + round(230.4*i) if end else 130 + 230*i
        frame[285:486, x-75:x+80] = (40, 175, 220)
        rng = np.random.default_rng(index)
        frame[350:450, x-65:x+65] = rng.integers(100, 250, (100, 130, 3), dtype=np.uint8)
        if index not in missing:
            word("图纸", x+58, 317, 28)
        word("x2", x+49, 332, 22)
        maker, model = {1: ("BMW", "Z4 LCI E89"), 3: ("Nissan", "370Z Nismo")}.get(index, ("Car", f"Model{index}"))
        word(maker, x-40, 460)
        word(model, x, 482)
    return NS(obs=Observation(seq, float(seq), frame, tuple(rows)), facts=dict(selected=None, card=0))


class RewardPipelineTests(TestCase):
    def setUp(self):
        self.host = NS(root=ROOT, clock=Mock(), gateway=Mock())
        self.port = NS(host=self.host, selection_options={"reward_choices": {"blueprint": [GONE, NISSAN, BMW]}},
                       tap_dynamic_reward=Mock(return_value=True), swipe_dynamic_reward=Mock(return_value=True))
        self.run = NS(memo=NS(port=self.port))

    def step(self, now):
        return claim_dynamic_reward(self.run, now)

    def confirm(self, selected=0):
        self.assertEqual(self.step(NS(facts=dict(selected=selected))).control, "确认")
        self.assertIsNone(self.run.memo._dynamic_reward_state)

    def test_sanitize_saved_choices(self):
        ids = [f"car_{i:016x}" for i in range(120)]
        bad = dict(other=NISSAN, blueprint=[None, {}, [], "oops", ids[0], *ids], decal=(BMW, GONE, BMW))
        self.assertEqual(sanitize_reward_choices(bad), {"blueprint": ids[:96], "decal": [BMW, GONE]})
        self.assertEqual(sanitize_reward_choices(bad, {BMW}), {"decal": [BMW]})
        self.assertEqual(CatalogPicker(ROOT, bad, strict=False).choices, {"decal": [BMW]})
        self.assertEqual(sanitize_reward_choices(dict(blueprint=BMW, decal=42)), {"blueprint": BMW})
        for invalid in (None, 123, [], {"blueprint": GONE}, {"decal": "car_BAD"}):
            self.assertEqual(CatalogPicker(ROOT, invalid, strict=False).choices, {})

    def test_bridge_forwards_reward_choices(self):
        session = NS(context=NS(), storage=NS(bundle_root=ROOT), _emit_log=Mock())
        opts = dict(self.port.selection_options, event="classic", mode="race")
        with patch("ma9_agent.engine.bridge.execute_bridged_job") as execute, \
                patch("ma9_agent.engine.bridge.format_android_mp_result"):
            run_android_bridged_task(session, "multiplayer", opts, 0., Mock())
        self.assertEqual(execute.call_args.kwargs["selection_options"]["reward_choices"], opts["reward_choices"])

    def test_classic_host_swipes_then_taps_via_gateway(self):
        self.host.context = NS()
        self.host.tap = Mock(return_value=True)

        def send(tap, check):
            check()
            return NS(verdict=Verdict.SENT if tap() else Verdict.UNSURE)

        self.host.gateway._send.side_effect = send
        with patch("ma9_agent.engine.host.RaceHost.__post_init__"), \
                patch("ma9_agent.engine.host.build_classic_strategy_and_ranks", return_value=({}, {})):
            self.run.memo.port = ClassicHost(self.host, {}, selection_options=self.port.selection_options)
        with patch.object(reward, "touch_swipe", return_value=True) as swipe:
            self.assertEqual(self.step(page(1, range(5, 10))), Wait("dynamic_reward_scroll"))
            swipe.assert_called_once_with(self.host.context, (935, 405), (475, 405), 695, end_hold_ms=285,
                                          sleep=self.host.clock.sleep, pace_after_stall=True)
        self.assertEqual(self.step(page(2)), Wait("dynamic_reward_card_tapped"))
        self.host.tap.assert_called_once_with(820, 410)
        self.host.gateway._send.assert_called_once()
        self.host.clock.sleep.assert_called_with(.45)
        self.confirm(3)

    def test_default_control_and_risky_pages_never_send_custom_gestures(self):
        now = page(1)
        now.facts["card"] = 3
        self.assertEqual(self.step(now).control, "选择")
        self.confirm(3)
        for indices in (range(5), range(5, 10)):
            now = page(2, indices)
            now.risk = NS(level=Risk.OFFER)
            self.assertEqual(self.step(now).control, "选择")
        self.port.tap_dynamic_reward.assert_not_called()
        self.port.swipe_dynamic_reward.assert_not_called()

    def test_top_choice_immediate_even_with_other_card_missing_then_fresh_popup(self):
        for missing in ((), (0,)):
            self.assertEqual(self.step(page(1, missing=missing)), Wait("dynamic_reward_card_tapped"))
            self.port.tap_dynamic_reward.assert_called_with(820, 410)
            self.confirm(3)
        self.assertEqual(self.port.tap_dynamic_reward.call_count, 2)
        self.port.swipe_dynamic_reward.assert_not_called()

    def test_top_choice_on_second_page(self):
        self.assertEqual(self.step(page(1, (0, 1, 2, 4, 5))), Wait("dynamic_reward_scroll"))
        self.host.gateway.foreign_input.assert_called_once()
        self.assertEqual(self.step(page(2, (6, 7, 8, 3, 9), end=True)), Wait("dynamic_reward_card_tapped"))
        self.assertEqual(self.port.tap_dynamic_reward.call_args.args, (915, 410))
        self.confirm(3)

    def test_second_choice_requires_round_trip_with_verified_overlap(self):
        first = (0, 1, 2, 4, 5)
        self.assertEqual(self.step(page(1, first)), Wait("dynamic_reward_scroll"))
        self.assertEqual(self.step(page(2, (4, 5, 6, 7, 8), end=True)), Wait("dynamic_reward_scroll"))
        forward, back = self.port.swipe_dynamic_reward.call_args_list
        self.assertGreater(forward.args[0][0], forward.args[1][0])
        self.assertLess(back.args[0][0], back.args[1][0])
        self.assertEqual(self.step(page(3, first)), Wait("dynamic_reward_card_tapped"))
        self.port.tap_dynamic_reward.assert_called_once_with(360, 410)
        self.confirm(1)

    def test_unreadable_strip_duplicate_and_tap_limits(self):
        for seq in (1, 2):
            now = page(seq)
            now.obs.frame[:] = 0
            action = self.step(now)
            if seq == 1:
                self.assertEqual(action, Wait("dynamic_reward_reading"))
        self.assertEqual(action.control, "选择")
        self.confirm()
        now = page(3)
        self.assertEqual(self.step(now), Wait("dynamic_reward_card_tapped"))
        self.assertIsInstance(self.step(now), Wait)
        self.assertEqual(self.step(now).control, "选择")
        self.port.tap_dynamic_reward.assert_called_once()
        self.confirm()
        for seq in (4, 5):
            self.assertEqual(self.step(page(seq)), Wait("dynamic_reward_card_tapped"))
        self.assertEqual(self.step(page(6)).control, "选择")
        self.confirm()

    def test_no_preference_swipe_failure_or_covered_target(self):
        self.port.swipe_dynamic_reward.return_value = False
        self.assertEqual(self.step(page(1, range(5, 10))).control, "选择")
        self.confirm()
        self.assertEqual(self.step(page(2, (0, 1, 2, 4, 5))), Wait("dynamic_reward_card_tapped"))
        self.port.tap_dynamic_reward.assert_called_once_with(360, 410)
        self.confirm(1)
        with patch.object(reward, "capture_overlay", return_value=(800, 400, 840, 430)):
            self.assertEqual(self.step(page(3)).control, "选择")
        self.confirm()
        for opts in ({}, {"reward_choices": {}}, {"reward_choices": {"blueprint": [GONE, None]}}):
            self.port.selection_options = opts
            self.assertEqual(self.step(page(4)).control, "选择")
            self.confirm()
        self.port.tap_dynamic_reward.assert_called_once()

    def test_swipe_limit_and_failed_tap(self):
        with patch.object(reward.Carousel, "update", return_value="right"):
            for seq in range(6):
                self.assertEqual(self.step(page(seq, range(5, 10))), Wait("dynamic_reward_scroll"))
            self.assertEqual(self.step(page(6, range(5, 10))).control, "选择")
        self.assertEqual(self.port.swipe_dynamic_reward.call_count, 6)
        self.confirm()
        self.port.tap_dynamic_reward.return_value = False
        self.assertEqual(self.step(page(7)).control, "选择")
        self.confirm()
