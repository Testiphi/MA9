"""Offline unit tests for the Gauntlet daily state machine and MA9 evidence-chain fusion."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.currency_guard import GAUNTLET_REFRESH_ROIS_720P, SpendDecisionStatus
from ma9_agent.gauntlet_daily_fsm import (
    GAUNTLET_COORDS_720P,
    GAUNTLET_OPP_CHALLENGE_BTNS_720P,
    GAUNTLET_OPP_INFO_PTS_720P,
    GauntletActionKind,
    GauntletDailyMode,
    GauntletDailyPolicy,
    GauntletDailyStateMachine,
    GauntletScreenState,
    OpponentProfile,
    choose_best_opponent,
    compute_claimable_chest_tiers,
    observe_gauntlet_screen,
    parse_opponent_ranks,
    parse_stable_gloves,
    parse_ticket_fraction,
    run_gauntlet_daily_loop,
)
from ma9_agent.runtime_config import RuntimeConfig


def _word(text: str, box: tuple[int, int, int, int] = (400, 300, 200, 40), conf: float = 0.96) -> dict:
    return {"text": text, "box": list(box), "confidence": conf}


def _blank_bgr() -> np.ndarray:
    return np.zeros((720, 1280, 3), dtype=np.uint8)


def _home_duel_frame_bgr() -> np.ndarray:
    img = _blank_bgr()
    # Selected 多人游戏 tile white interior at y=630..685, x=690..810; club neighbor dark
    img[630:685, 690:810] = (245, 245, 245)
    return img


def _challenge_5map_ocr_from_screenshot_10(*, ready: bool = False) -> list[dict]:
    """Synthetic OCR rows matching real CN screenshot 10_进攻_五图对手预览_未选车.jpg geometry (1280x720)."""
    rows = [
        _word("挑战", (65, 76, 80, 36)),
        _word("0/5", (920, 88, 60, 32)),
        _word("完成", (1100, 80, 90, 36)),
        # Slot 1 expanded (旷野飙车 / 河岸狂飙)
        _word("旷野飙车", (330, 192, 110, 24)),
        _word("河岸狂飙", (446, 192, 110, 24)),
        _word("00:23.371", (250, 272, 120, 28)),
        # Slot 2..5 collapsed cards (matching mea_map_layout expanded=1 cells)
        _word("热带天堂", (810, 242, 82, 22)),
        _word("酒店大道", (810, 266, 82, 22)),
        _word("00:27.206", (805, 385, 92, 22)),
        _word("花都疾驰", (925, 242, 82, 22)),
        _word("地铁冲刺", (925, 266, 82, 22)),
        _word("00:35.007", (920, 385, 92, 22)),
        _word("高地穿梭", (1040, 242, 82, 22)),
        _word("灯塔", (1055, 266, 52, 22)),
        _word("00:35.541", (1035, 385, 92, 22)),
        _word("沙漠迷雾", (1152, 242, 82, 22)),
        _word("地下冲刺", (1152, 266, 82, 22)),
        _word("00:32.623", (1148, 385, 92, 22)),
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


class FieldParsersTest(unittest.TestCase):
    def test_ticket_and_stable_gloves_parsers(self) -> None:
        self.assertEqual(parse_ticket_fraction("0/5 +"), (0, 5))
        self.assertEqual(parse_ticket_fraction("O/5"), (0, 5))
        self.assertEqual(parse_ticket_fraction("I/5"), (1, 5))
        self.assertIsNone(parse_ticket_fraction("GP 1371/1400"))
        self.assertIsNone(parse_ticket_fraction("09小时37分"))

        # Must ignore transient "+5" animation badges and read stable "n/22"
        self.assertIsNone(parse_stable_gloves("+5"))
        self.assertEqual(parse_stable_gloves([_word("+5"), _word("14/22")]), (14, 22))
        self.assertEqual(parse_stable_gloves("22/22"), (22, 22))

    def test_opponent_rank_parsing_and_best_choice(self) -> None:
        sb = parse_opponent_ranks(
            "对手信息 1,381 1,476 1,546 1,662 1,738 00:35.123 GP 1,240",
            opponent_index=2,
            glove_reward=5,
        )
        self.assertEqual(sb.ranks, (1381, 1476, 1546, 1662, 1738))
        self.assertTrue(sb.is_sandbagger)

        strong = parse_opponent_ranks(
            "5,385 4,962 4,837 4,660 4,512",
            opponent_index=0,
            glove_reward=2,
        )
        self.assertFalse(strong.is_sandbagger)

        weak_sb = parse_opponent_ranks("1,381 1,400 1,500 1,550 1,600", opponent_index=1, glove_reward=3)
        # Among two sandbaggers, pick highest glove reward (+5 over +3)
        self.assertEqual(choose_best_opponent([strong, weak_sb, sb]).index, 2)
        # Among non-sandbaggers, pick lowest total rank
        mid = parse_opponent_ranks("3,100 3,200 3,300 3,400 3,500", opponent_index=1, glove_reward=3)
        self.assertEqual(choose_best_opponent([strong, mid]).index, 1)

    def test_claimable_chest_tiers(self) -> None:
        self.assertEqual(compute_claimable_chest_tiers(0, ()), [])
        self.assertEqual(compute_claimable_chest_tiers(10, ()), [1, 5, 10])
        self.assertEqual(compute_claimable_chest_tiers(22, (1, 5, 10)), [18, 22])


class GauntletEvidenceFusionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.strategy_data = json.loads(
            (ROOT / "data/generated/duel_mea_strategy.json").read_text(encoding="utf-8")
        )
        cls.strategy_catalog = RuntimeConfig.load(ROOT).load_race_strategies()

    def test_fuses_duel_home_zone_evidence(self) -> None:
        frame = _home_duel_frame_bgr()
        words = [
            _word("世界系列赛", (210, 430, 180, 40)),
            _word("对决", (860, 390, 90, 38)),
            _word("赛区V", (870, 440, 90, 34)),
        ]
        obs = observe_gauntlet_screen(words, frame=frame, strategy_data=self.strategy_data)
        self.assertEqual(obs.screen, GauntletScreenState.HOME_DUEL_CARD)
        self.assertEqual(obs.selected_zone, "五区")
        self.assertIn("duel_home_zone", obs.evidence_sources)

    def test_fuses_mea_map_layout_and_v2_strategies_on_attack_squad(self) -> None:
        words = _challenge_5map_ocr_from_screenshot_10(ready=False)
        obs = observe_gauntlet_screen(words, strategy_data=self.strategy_data)
        self.assertEqual(obs.screen, GauntletScreenState.ATTACK_SQUAD)
        self.assertIn("mea_map_layout", obs.evidence_sources)
        self.assertIsNotNone(obs.attack_snapshot)
        assert obs.attack_snapshot is not None
        self.assertEqual(obs.attack_snapshot["tracks"][0], ("旷野飙车", "河岸狂飙"))
        self.assertEqual(obs.attack_snapshot["tracks"][4], ("沙漠迷雾", "地下冲刺"))

        fsm = GauntletDailyStateMachine(
            GauntletDailyPolicy(
                mode=GauntletDailyMode.SANDBAG_DAILY,
                allow_strategy_statuses=("verified_live", "scouted"),
                allow_start_race=False,
            ),
            strategy_catalog=self.strategy_catalog,
        )
        dec = fsm.decide(obs)
        self.assertEqual(dec.action, GauntletActionKind.PLAN_AND_SELECT_ATTACK_LINEUP)
        strategies = dec.metadata["strategies"]
        self.assertEqual(len(strategies), 5)
        self.assertTrue(all(item["strategy_found"] for item in strategies))

        # When ready=True but allow_start_race=False -> stops cleanly at STOP_DRY_RUN_READY
        obs_ready = observe_gauntlet_screen(
            _challenge_5map_ocr_from_screenshot_10(ready=True), strategy_data=self.strategy_data
        )
        dec_dry = fsm.decide(obs_ready)
        self.assertEqual(dec_dry.action, GauntletActionKind.STOP_DRY_RUN_READY)
        self.assertFalse(dec_dry.starts_race)

    def test_recognizes_all_cn_gauntlet_screens(self) -> None:
        # 首次进入资格赛引导页
        obs_intro = observe_gauntlet_screen([_word("对决"), _word("赛区 V"), _word("未取得排名"), _word("资格赛"), _word("5/5")])
        self.assertEqual(obs_intro.screen, GauntletScreenState.QUALIFICATION_INTRO)
        self.assertEqual(obs_intro.tickets_cur, 5)
        self.assertEqual(obs_intro.selected_zone, "五区")

        # 进组后排位大厅 (screenshot 09)
        obs_lobby = observe_gauntlet_screen(
            [_word("对决"), _word("赛区 V"), _word("0/5"), _word("GP 1371/1400"), _word("每日挑战奖励"), _word("防御"), _word("挑战")]
        )
        self.assertEqual(obs_lobby.screen, GauntletScreenState.RANKED_LOBBY)
        self.assertEqual(obs_lobby.tickets_cur, 0)

        # 防守详情 (screenshot 08) & 防御结果 (screenshot 11)
        obs_def = observe_gauntlet_screen([_word("防御"), _word("提升你的主场时间"), _word("提升 1")])
        self.assertEqual(obs_def.screen, GauntletScreenState.DEFENSE_OVERVIEW)
        obs_def_res = observe_gauntlet_screen([_word("防御结果"), _word("保持主场时间"), _word("提交时间")])
        self.assertEqual(obs_def_res.screen, GauntletScreenState.DEFENSE_RESULT_SUMMARY)

        # BO5 单局结算 (screenshot 03)
        obs_bo5 = observe_gauntlet_screen([_word("比赛#3 获胜"), _word("返回大厅"), _word("下一场比赛")])
        self.assertEqual(obs_bo5.screen, GauntletScreenState.BO5_RACE_RESULT)
        self.assertEqual(obs_bo5.bo5_race_index, 3)
        self.assertTrue(obs_bo5.bo5_race_won)

        # 进攻五图总结算 (screenshot 12)
        obs_sum = observe_gauntlet_screen([_word("挑战获胜"), _word("总评分: +30 GP"), _word("对手信息"), _word("继续")])
        self.assertEqual(obs_sum.screen, GauntletScreenState.ATTACK_RESULT_SUMMARY)
        self.assertTrue(obs_sum.attack_summary_won)

        # 资格赛结果 (screenshot 05) & 资格赛失利
        obs_qr = observe_gauntlet_screen([_word("资格赛结果"), _word("重新开始 1"), _word("完成资格赛")])
        self.assertEqual(obs_qr.screen, GauntletScreenState.QUALIFICATION_RESULTS)
        obs_qf = observe_gauntlet_screen([_word("资格赛失利"), _word("重新开始")])
        self.assertEqual(obs_qf.screen, GauntletScreenState.QUALIFICATION_FAILED_ZERO)


class GauntletDailyStateMachineFlowsTest(unittest.TestCase):
    def test_stops_immediately_on_zero_tickets_and_gloves_target(self) -> None:
        fsm = GauntletDailyStateMachine(GauntletDailyPolicy(mode=GauntletDailyMode.SANDBAG_DAILY))
        obs_no_tk = observe_gauntlet_screen([_word("对决"), _word("0/5"), _word("防御"), _word("挑战")])
        dec = fsm.decide(obs_no_tk)
        self.assertEqual(dec.action, GauntletActionKind.STOP_NO_TICKETS)
        self.assertTrue(dec.terminal)

        # Gloves at 22 with unclaimed chests -> claims chest first, then stops when all claimed
        obs_22 = observe_gauntlet_screen([_word("挑战"), _word("3/5"), _word("22/22"), _word("刷新 25000")])
        dec_claim = fsm.decide(obs_22)
        self.assertEqual(dec_claim.action, GauntletActionKind.CLAIM_DAILY_CHEST)
        fsm.memory.claimed_chest_tiers.update({1, 5, 10, 18, 22})
        dec_done = fsm.decide(obs_22)
        self.assertEqual(dec_done.action, GauntletActionKind.STOP_DAILY_DONE)
        self.assertTrue(dec_done.terminal)

    def test_blue_token_refresh_is_hard_blocked_and_sticky(self) -> None:
        fsm = GauntletDailyStateMachine(
            GauntletDailyPolicy(
                mode=GauntletDailyMode.SANDBAG_DAILY,
                prefer_sandbagger=True,
                allow_coin_refresh=True,
            )
        )
        # Pre-populate 3 strong (non-sandbagger) opponents
        fsm.memory.inspected_opponents = {
            0: OpponentProfile(0, (4800, 4700, 4600, 4500, 4400), 23000, 4600.0, False, 2),
            1: OpponentProfile(1, (3800, 3700, 3600, 3500, 3400), 18000, 3600.0, False, 3),
            2: OpponentProfile(2, (5200, 5100, 5000, 4900, 4800), 25000, 5000.0, False, 5),
        }
        # Frame has blue-token icon pixels on the refresh button
        frame = _blank_bgr()
        rx, ry, _, _ = GAUNTLET_REFRESH_ROIS_720P["refresh_blue_scan"]
        frame[ry + 5 : ry + 30, rx + 20 : rx + 50] = (230, 120, 20)  # BGR vivid blue

        obs = observe_gauntlet_screen(
            [_word("挑战"), _word("4/5"), _word("5/22"), _word("刷新 50000", GAUNTLET_REFRESH_ROIS_720P["refresh_btn"])],
            frame=frame,
        )
        fsm.memory.claimed_chest_tiers.update({1, 5})
        dec = fsm.decide(obs, frame=frame)
        # Must NOT refresh; must mark sticky block and challenge weakest opponent (index 1)
        self.assertTrue(fsm.memory.blue_token_refresh_blocked)
        self.assertEqual(dec.action, GauntletActionKind.CHALLENGE_OPPONENT)
        self.assertEqual(dec.target, GAUNTLET_OPP_CHALLENGE_BTNS_720P[1])

    def test_qualifier_hold_never_submits_early(self) -> None:
        obs_qr = observe_gauntlet_screen([_word("资格赛结果"), _word("完成资格赛")])
        fsm_hold = GauntletDailyStateMachine(
            GauntletDailyPolicy(mode=GauntletDailyMode.QUALIFIER_HOLD, allow_submit_qualification=True, snipe_submit_now=False)
        )
        dec = fsm_hold.decide(obs_qr)
        self.assertEqual(dec.action, GauntletActionKind.STOP_HOLD_QUALIFIED)
        self.assertTrue(dec.terminal)

        fsm_snipe = GauntletDailyStateMachine(
            GauntletDailyPolicy(mode=GauntletDailyMode.QUALIFIER_HOLD, allow_submit_qualification=True, snipe_submit_now=True)
        )
        dec_snipe = fsm_snipe.decide(obs_qr)
        self.assertEqual(dec_snipe.action, GauntletActionKind.SUBMIT_QUALIFICATION)

    def test_bo5_control_score_toggles_idle_after_3_wins(self) -> None:
        fsm = GauntletDailyStateMachine(
            GauntletDailyPolicy(mode=GauntletDailyMode.SANDBAG_DAILY, control_score_after_3_wins=True)
        )
        for race_no in (1, 2, 3):
            obs = observe_gauntlet_screen([_word(f"比赛#{race_no} 获胜"), _word("下一场比赛")])
            dec = fsm.decide(obs)
            self.assertEqual(dec.action, GauntletActionKind.ADVANCE_BO5_NEXT_RACE)
            self.assertEqual(dec.metadata["control_score_idle"], race_no >= 3)
        self.assertEqual(fsm.memory.bo5_wins_observed, 3)

    def test_runtime_loop_revenge_and_secondary_blue_token_refresh_cancel(self) -> None:
        ctrl = _FakeController()
        ctx = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl, stopping=False))

        # Scenario 1: Ranked Lobby -> Open Revenge Log -> Trigger Revenge -> Stop on dry-run Attack Squad
        seq_words = [
            [_word("对决"), _word("赛区 V"), _word("3/5"), _word("防御"), _word("挑战")],
            [_word("对战记录"), _word("复仇", (940, 320, 120, 40))],
            [_word("挑战"), _word("自动选车"), _word("开始")],
        ]
        idx = {"n": 0}

        def ocr_seq(_ctx, _frame, _roi):
            w = seq_words[min(idx["n"], len(seq_words) - 1)]
            idx["n"] += 1
            return w

        summary = run_gauntlet_daily_loop(
            ctx,
            GauntletDailyPolicy(mode=GauntletDailyMode.SANDBAG_DAILY, prefer_revenge=True, allow_start_race=False),
            capture_fn=lambda _c: _blank_bgr(),
            ocr_fn=ocr_seq,
            sleep=lambda _s: None,
        )
        self.assertEqual(summary.status, "stop_dry_run_ready")
        self.assertEqual(summary.selected_zone, "五区")
        self.assertEqual(ctrl.clicks[0], GAUNTLET_COORDS_720P["lobby_log_btn"])
        self.assertEqual(ctrl.clicks[1], (1000, 340))  # center of 复仇 box

        # Scenario 2: Refresh confirm modal shows blue token -> clicks close X (not OK) and sets sticky block
        ctrl2 = _FakeController()
        ctx2 = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl2, stopping=False))
        confirm_blue_frame = _blank_bgr()
        mx, my, _, _ = GAUNTLET_REFRESH_ROIS_720P["confirm_modal"]
        confirm_blue_frame[my + 30 : my + 70, mx + 80 : mx + 120] = (230, 125, 20)

        frames_s2 = [
            _blank_bgr(),          # opp page -> inspect 0
            _blank_bgr(),          # opp 0 info
            _blank_bgr(),          # opp page -> inspect 1
            _blank_bgr(),          # opp 1 info
            _blank_bgr(),          # opp page -> inspect 2
            _blank_bgr(),          # opp 2 info
            _blank_bgr(),          # opp page -> approve coin refresh (text says 25000, no blue on btn)
            confirm_blue_frame,    # secondary confirm modal reveals blue-token icon!
            _blank_bgr(),          # opp page again -> sticky block -> challenge weakest (0)
            _blank_bgr(),          # attack squad -> stop dry run
        ]
        words_s2 = [
            [_word("挑战"), _word("4/5"), _word("0/22"), _word("刷新 25000", GAUNTLET_REFRESH_ROIS_720P["refresh_btn"])],
            [_word("对手信息"), _word("4200 4100 4000 3900 3800")],
            [_word("挑战"), _word("4/5"), _word("0/22"), _word("刷新 25000", GAUNTLET_REFRESH_ROIS_720P["refresh_btn"])],
            [_word("对手信息"), _word("4500 4400 4300 4200 4100")],
            [_word("挑战"), _word("4/5"), _word("0/22"), _word("刷新 25000", GAUNTLET_REFRESH_ROIS_720P["refresh_btn"])],
            [_word("对手信息"), _word("4900 4800 4700 4600 4500")],
            [_word("挑战"), _word("4/5"), _word("0/22"), _word("刷新 25000", GAUNTLET_REFRESH_ROIS_720P["refresh_btn"])],
            [_word("确认刷新", GAUNTLET_REFRESH_ROIS_720P["confirm_modal"])],
            [_word("挑战"), _word("4/5"), _word("0/22"), _word("刷新 25000", GAUNTLET_REFRESH_ROIS_720P["refresh_btn"])],
            [_word("挑战"), _word("自动选车"), _word("开始")],
        ]
        pos = {"f": 0, "w": 0}

        def cap_s2(_c):
            f = frames_s2[min(pos["f"], len(frames_s2) - 1)]
            pos["f"] += 1
            return f

        def ocr_s2(_c, _f, _roi):
            w = words_s2[min(pos["w"], len(words_s2) - 1)]
            pos["w"] += 1
            return w

        s2 = run_gauntlet_daily_loop(
            ctx2,
            GauntletDailyPolicy(
                mode=GauntletDailyMode.SANDBAG_DAILY,
                prefer_revenge=False,
                allow_coin_refresh=True,
                allow_start_race=False,
                max_steps=15,
            ),
            capture_fn=cap_s2,
            ocr_fn=ocr_s2,
            sleep=lambda _s: None,
        )
        self.assertTrue(s2.blue_token_refresh_blocked)
        self.assertIn(GAUNTLET_COORDS_720P["opp_refresh_confirm_close"], ctrl2.clicks)
        self.assertNotIn(GAUNTLET_COORDS_720P["opp_refresh_confirm_ok"], ctrl2.clicks)
        self.assertIn(GAUNTLET_OPP_INFO_PTS_720P[0], ctrl2.clicks)


if __name__ == "__main__":
    unittest.main()
