"""Offline unit tests for production Gauntlet runtime hooks and full BO5 loop integration."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.gauntlet_daily_fsm import (
    GAUNTLET_COORDS_720P,
    GauntletActionKind,
    GauntletDailyMode,
    GauntletDailyPolicy,
    GauntletScreenState,
    observe_gauntlet_screen,
    run_gauntlet_daily_loop,
)
from ma9_agent.gauntlet_runtime_hooks import (
    ATTACK_SELECT_BTN_X_720P,
    ATTACK_SLOT_CLICK_X_720P,
    AttackLineupHookState,
    TDRaceHookState,
    make_attack_lineup_hook,
    make_defense_setup_hook,
    make_td_race_runner_hook,
    preview_attack_lineup,
)
from ma9_agent.mea_strategy import MEAStrategyPlanner
from ma9_agent.runtime_config import RuntimeConfig
from ma9_agent.td_race_adapter import TDRaceRunSummary


def _word(text: str, box: tuple[int, int, int, int] = (400, 300, 200, 40), conf: float = 0.96) -> dict:
    return {"text": text, "box": list(box), "confidence": conf}


def _blank_bgr() -> np.ndarray:
    return np.zeros((720, 1280, 3), dtype=np.uint8)


def _challenge_5map_ocr(*, ready: bool = False) -> list[dict]:
    rows = [
        _word("挑战", (65, 76, 80, 36)),
        _word("4/5", (920, 88, 60, 32)),
        _word("完成", (1100, 80, 90, 36)),
        _word("旷野飙车", (330, 192, 110, 24)),
        _word("河岸狂飙", (446, 192, 110, 24)),
        _word("00:29.500", (250, 272, 120, 28)),
        _word("热带天堂", (810, 242, 82, 22)),
        _word("酒店大道", (810, 266, 82, 22)),
        _word("00:31.200", (805, 385, 92, 22)),
        _word("花都疾驰", (925, 242, 82, 22)),
        _word("地铁冲刺", (925, 266, 82, 22)),
        _word("00:39.000", (920, 385, 92, 22)),
        _word("高地穿梭", (1040, 242, 82, 22)),
        _word("灯塔", (1055, 266, 52, 22)),
        _word("00:39.500", (1035, 385, 92, 22)),
        _word("沙漠迷雾", (1152, 242, 82, 22)),
        _word("地下冲刺", (1152, 266, 82, 22)),
        _word("00:36.500", (1148, 385, 92, 22)),
        _word("自动选车", (120, 648, 120, 36)),
    ]
    if ready:
        rows.append(_word("开始", (1090, 648, 100, 36)))
    else:
        rows.append(_word("为该赛道选择车辆", (585, 260, 140, 44)))
        rows.append(_word("选择车辆", (585, 470, 120, 34)))
    return rows


class _FakeJob:
    def __init__(self, succeeded: bool = True) -> None:
        self.succeeded = succeeded

    def wait(self) -> "_FakeJob":
        return self


class _FakeController:
    def __init__(self) -> None:
        self.clicks: list[tuple[int, int]] = []

    def post_click(self, x: int, y: int) -> _FakeJob:
        self.clicks.append((int(x), int(y)))
        return _FakeJob(True)


class GauntletRuntimeHooksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.strategy_data = json.loads(
            (ROOT / "data/generated/duel_mea_strategy.json").read_text(encoding="utf-8")
        )
        cls.vehicle_catalog = json.loads(
            (ROOT / "data/generated/vehicle_catalog.json").read_text(encoding="utf-8")
        )["vehicles"]
        cls.strategy_catalog = RuntimeConfig.load(ROOT).load_race_strategies()
        cls.planner = MEAStrategyPlanner(cls.strategy_data)
        cls.all_owned_ids = {row["id"] for row in cls.vehicle_catalog}

    def test_defense_setup_hook_delegates_and_checks_status(self) -> None:
        calls: list[dict] = []

        def fake_runner(_ctx, _root, params):
            calls.append(params)
            return {"status": "five_assigned", "assigned": [1, 2, 3, 4, 5]}

        sink: list[dict] = []
        hook = make_defense_setup_hook(ROOT, vehicle_class="D", mode="apply", runner=fake_runner, report_sink=sink)
        obs = observe_gauntlet_screen([_word("资格赛"), _word("自动选车")])
        self.assertTrue(hook(None, obs))
        self.assertEqual(calls[0]["class"], "D")
        self.assertEqual(calls[0]["mode"], "apply")
        self.assertEqual(len(sink), 1)

        hook_fail = make_defense_setup_hook(ROOT, runner=lambda *_a: {"status": "stopped"})
        self.assertFalse(hook_fail(None, obs))

    def test_preview_rejects_last_slot_conflict_before_first_input(self):
        obs = observe_gauntlet_screen(_challenge_5map_ocr(ready=False), strategy_data=self.strategy_data)
        args = dict(vehicle_catalog=self.vehicle_catalog, owned_ids=self.all_owned_ids)
        preview = preview_attack_lineup(obs, planner=self.planner, **args)
        self.assertIsNone(preview["failed_reason"])
        self.assertEqual(len(preview["targets"]), 5)
        self.assertTrue(preview["requires_live_verification"])
        slots = preview["plan"]["plans"][0]["slots"]
        slots[-1]["vehicle_id"] = slots[0]["vehicle_id"]
        fake = SimpleNamespace(plan_td_auto_first=lambda *a, **kw: preview["plan"])
        state = AttackLineupHookState()
        ctrl = _FakeController()
        ctx = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl, stopping=False))
        hook = make_attack_lineup_hook(planner=fake, state=state, **args)
        self.assertFalse(hook(ctx, obs, None))
        self.assertEqual(state.failed_reason, "slot_5_duplicate_vehicle")
        self.assertEqual(ctrl.clicks, [])

    def test_stop_after_expand_prevents_select_and_scan(self):
        obs = observe_gauntlet_screen(_challenge_5map_ocr(ready=False), strategy_data=self.strategy_data)
        ctrl = _FakeController()
        ctx = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl, stopping=False))
        state = AttackLineupHookState()
        hook = make_attack_lineup_hook(
            planner=self.planner, vehicle_catalog=self.vehicle_catalog, owned_ids=self.all_owned_ids,
            sleep=lambda _: setattr(ctx.tasker, "stopping", True), state=state,
            scan_fn=lambda *a, **kw: self.fail("unexpected scan"))
        self.assertFalse(hook(ctx, obs, None))
        self.assertEqual(state.failed_reason, "stopped")
        self.assertEqual(len(ctrl.clicks), 1)
        self.assertFalse(hook(ctx, obs, None))
        self.assertEqual(len(ctrl.clicks), 1)

    def test_attack_lineup_hook_plans_and_assigns_5_mutually_exclusive_cars(self) -> None:
        ctrl = _FakeController()
        ctx = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl, stopping=False))
        obs = observe_gauntlet_screen(_challenge_5map_ocr(ready=False), strategy_data=self.strategy_data)
        self.assertEqual(obs.screen, GauntletScreenState.ATTACK_SQUAD)

        scan_calls: list[dict] = []

        def fake_scan(_ctx, v_class, _catalog, *, target_id, choose, max_pages):
            scan_calls.append({"class": v_class, "target_id": target_id, "choose": choose, "max_pages": max_pages})
            return {"status": "assigned", "vehicle_id": target_id}

        state = AttackLineupHookState()
        hook = make_attack_lineup_hook(
            planner=self.planner,
            vehicle_catalog=self.vehicle_catalog,
            owned_ids=self.all_owned_ids,
            strategy_catalog=self.strategy_catalog,
            scan_fn=fake_scan,
            sleep=lambda _s: None,
            state=state,
        )
        ok = hook(ctx, obs, None)  # type: ignore[arg-type]
        self.assertTrue(ok, state.failed_reason)
        self.assertEqual(len(state.assigned_slots), 5)
        assigned_vids = [item["vehicle_id"] for item in state.assigned_slots]
        self.assertEqual(len(set(assigned_vids)), 5)  # strictly mutually exclusive
        self.assertTrue(all(call["choose"] is True for call in scan_calls))
        # Verify expand + select clicks were issued for slots 1..5
        self.assertEqual(len(ctrl.clicks), 10)
        self.assertEqual(ctrl.clicks[0][0], ATTACK_SLOT_CLICK_X_720P[0])
        self.assertEqual(ctrl.clicks[1][0], ATTACK_SELECT_BTN_X_720P[0])

    def test_attack_lineup_hook_empty_garage_respects_fallback_flag(self) -> None:
        ctrl = _FakeController()
        ctx = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl, stopping=False))
        obs = observe_gauntlet_screen(_challenge_5map_ocr(ready=False), strategy_data=self.strategy_data)

        state_strict = AttackLineupHookState()
        hook_strict = make_attack_lineup_hook(
            planner=self.planner,
            vehicle_catalog=self.vehicle_catalog,
            owned_ids=set(),
            allow_auto_select_fallback=False,
            sleep=lambda _s: None,
            state=state_strict,
        )
        self.assertFalse(hook_strict(ctx, obs, None))  # type: ignore[arg-type]
        self.assertEqual(state_strict.failed_reason, "no_owned_garage_profile")
        self.assertEqual(ctrl.clicks, [])

        state_fb = AttackLineupHookState()
        hook_fb = make_attack_lineup_hook(
            planner=self.planner,
            vehicle_catalog=self.vehicle_catalog,
            owned_ids=set(),
            allow_auto_select_fallback=True,
            sleep=lambda _s: None,
            state=state_fb,
        )
        self.assertTrue(hook_fb(ctx, obs, None))  # type: ignore[arg-type]
        self.assertTrue(state_fb.used_auto_select_fallback)
        self.assertEqual(ctrl.clicks, [GAUNTLET_COORDS_720P["qual_auto_select"]])

    def test_full_bo5_loop_wires_lineup_and_v2_race_hooks_with_control_score(self) -> None:
        ctrl = _FakeController()
        ctx = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl, stopping=False))

        race_invocations: list[dict] = []

        def fake_race_fn(_ctx, strategy_doc, **kwargs):
            race_invocations.append({
                "track": f"{strategy_doc['city']}/{strategy_doc['track']}" if strategy_doc else None,
                "enable_aerial_guard": kwargs.get("enable_aerial_guard"),
                "smart_drive_fallback": kwargs.get("smart_drive_fallback"),
            })
            return TDRaceRunSummary(
                status="finished_race",
                stop_reason="screen:result",
                last_screen="result",
                ticks=120,
                accepted_progress=99,
                strategy_track=f"{strategy_doc['city']}/{strategy_doc['track']}" if strategy_doc else None,
                strategy_status=strategy_doc.get("status") if strategy_doc else None,
                fired_actions=6,
                missed_actions=0,
                elapsed_s=28.5,
            )

        attack_hook = make_attack_lineup_hook(
            planner=self.planner,
            vehicle_catalog=self.vehicle_catalog,
            owned_ids=self.all_owned_ids,
            strategy_catalog=self.strategy_catalog,
            scan_fn=lambda *_a, **kw: {"status": "assigned", "vehicle_id": kw["target_id"]},
            sleep=lambda _s: None,
        )
        race_state = TDRaceHookState()
        race_hook = make_td_race_runner_hook(
            root=ROOT,
            strategy_catalog=self.strategy_catalog,
            allowed_strategy_statuses=("verified_live", "scouted"),
            race_fn=fake_race_fn,
            hud_reader_factory=lambda: None,  # type: ignore[return-value]
            state=race_state,
        )

        # Simulate: unselected squad -> ready squad -> BO5 race#1 win -> #2 win -> #3 win (triggers control idle for #4!) -> summary -> lobby 0/5 stop
        seq_words = [
            _challenge_5map_ocr(ready=False),
            _challenge_5map_ocr(ready=True),
            [_word("比赛#1 获胜"), _word("下一场比赛")],
            [_word("比赛#2 获胜"), _word("下一场比赛")],
            [_word("比赛#3 获胜"), _word("下一场比赛")],
            [_word("挑战获胜"), _word("总评分: +30 GP"), _word("继续")],
            [_word("对决"), _word("0/5"), _word("防御"), _word("挑战")],
        ]
        idx = {"n": 0}

        def fake_ocr(_c, _f, _roi):
            w = seq_words[min(idx["n"], len(seq_words) - 1)]
            idx["n"] += 1
            return w

        summary = run_gauntlet_daily_loop(
            ctx,
            GauntletDailyPolicy(
                mode=GauntletDailyMode.SANDBAG_DAILY,
                control_score_after_3_wins=True,
                allow_start_race=True,
                allow_strategy_statuses=("verified_live", "scouted"),
                max_steps=12,
            ),
            strategy_data=self.strategy_data,
            strategy_catalog=self.strategy_catalog,
            capture_fn=lambda _c: _blank_bgr(),
            ocr_fn=fake_ocr,
            sleep=lambda _s: None,
            attack_lineup_hook=attack_hook,
            race_runner_hook=race_hook,
        )

        self.assertEqual(summary.status, "stop_no_tickets")
        # 4 race runs: Race 1 (start), Race 2 (after #1), Race 3 (after #2), Race 4 (after #3 -> control_score_idle!)
        self.assertEqual(len(race_invocations), 4)
        self.assertEqual(race_invocations[0]["track"], "旷野飙车/河岸狂飙")
        self.assertEqual(race_invocations[1]["track"], "热带天堂/酒店大道")
        self.assertEqual(race_invocations[2]["track"], "花都疾驰/地铁冲刺")
        self.assertTrue(race_invocations[0]["enable_aerial_guard"])
        # Race 4 after 3 wins switches to passive control_score_idle
        self.assertIsNone(race_invocations[3]["track"])
        self.assertFalse(race_invocations[3]["enable_aerial_guard"])
        self.assertFalse(race_invocations[3]["smart_drive_fallback"])


if __name__ == "__main__":
    unittest.main()
