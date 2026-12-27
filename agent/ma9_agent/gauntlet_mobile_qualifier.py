"""Run only the already prepared qualification races and hold the result page."""
from __future__ import annotations

import re
import time

from .gauntlet_budget import game_day
from .gauntlet_controls import center, credible, inside, qualification_td, verified_race_target
from .gauntlet_daily_fsm import (
    GauntletActionKind as Action,
    GauntletScreenState as Screen,
    GauntletStepDecision,
    observe_gauntlet_screen,
    verify_bo5_result,
)
from .gauntlet_drive_resume import _ms, qualifier_board, record_result
from .gauntlet_guard import DailyGuard, Halt, compact, merged, require_clear
from .gauntlet_mobile_ledger import verify_visible_wallet, wallet
from .selection_runtime import frame_of, ocr_roi
from .viewport import layout_of_frame


def qualification_scoreboard(sample):
    require_clear(sample, allow_close_x=False)
    layout = layout_of_frame(sample.frame)
    labels = (("资格赛结果", (60, 54, 215, 90), "left", "top"),
              ("完成资格赛", (935, 600, 310, 108), "right", "bottom"))
    text = merged(sample.words)
    if re.search(r"失败|失利|未完成|未完赛|放弃|退出|重新开始|确认|取消|00:00[.]000|DNF", text):
        raise Halt("未确认资格赛完整成绩")
    for label, bounds, anchor, vertical in labels:
        roi = layout.roi_xywh_to_canvas(bounds, anchor, v_anchor=vertical)
        matches = [row for row in sample.words if compact(row["text"]) == label]
        if len(matches) != 1 or not credible(matches[0]) or not inside(center(matches[0], frame=sample.frame), roi):
            raise Halt("未确认资格赛结果页")
    clocks = []
    band = layout.roi_xywh_to_canvas((67, 193, 1180, 103), "stretch", v_anchor="center")
    for row in sample.words:
        point = center(row, frame=sample.frame)
        label = compact(row["text"])
        if not inside(point, band) or not re.search(r"[:;]|--|\d[.·]\d{3}", label):
            continue
        elapsed = _ms(label)
        if not elapsed or not credible(row):
            raise Halt("资格赛结果存在无法确认的用时")
        clocks.append((point, elapsed))
    clocks.sort()
    if len(clocks) != 5:
        raise Halt("未确认资格赛五场用时")
    y = layout.y_to_canvas(248, "center")
    if not any(all(abs(point[1]-y) <= 27 and abs(point[0]-layout.x_to_canvas(214+index*234, anchor)) <= 54
                   for index, (point, _) in enumerate(clocks)) for anchor in ("center", "stretch")):
        raise Halt("资格赛用时与分场位置不一致")
    return tuple(clock for _, clock in clocks)


def hold_results(io, sample, classify, *, expected=None, balance=None, scoreboard=qualification_scoreboard):
    times = scoreboard(sample)
    seen_wallet = wallet(sample)
    io.wait(.35)
    fresh = io.read("qualification_hold_recheck")
    if (classify(fresh).screen is not Screen.QUALIFICATION_RESULTS or scoreboard(fresh) != times
            or wallet(fresh) != seen_wallet or (balance is not None and seen_wallet != balance)
            or (expected is not None and times[:len(expected)] != tuple(expected))):
        raise Halt("资格赛结果与已核验成绩或余额不一致")
    io.evidence("qualification_results", "held_without_submission")
    return fresh, times


def _open_final_board(io, sample, obs, classify, verify_wallet):
    if (obs.screen is not Screen.BO5_RACE_RESULT or obs.bo5_race_index != 5
            or obs.bo5_race_kind != "qualification"):
        raise Halt("未确认资格赛最后一局")
    point = verified_race_target(io, sample, obs, classify, labels=("继续", "CONTINUE"),
                                 verify_sample=verify_wallet)
    io.tap(point, "未能打开资格赛结果页")
    io.wait(1)
    sample = io.read("qualification_final_scoreboard")
    if classify(sample).screen is not Screen.QUALIFICATION_RESULTS:
        raise Halt("未确认资格赛结果页，已保留当前画面")
    return sample


def run_qualification(context, strategy, hook, ledger, evidence_dir, *, capture=frame_of, ocr=ocr_roi,
                      sleep=time.sleep, scoreboard=qualification_scoreboard, verify_setup=None, before_start=None):
    io = DailyGuard(context, capture, ocr, sleep, evidence_dir)
    io.mobile_td = True

    def classify(sample):
        return observe_gauntlet_screen(sample.words, frame=sample.frame, strategy_data=strategy)

    sample = io.read("qualification_initial")
    obs = classify(sample)
    if obs.screen is Screen.QUALIFICATION_RESULTS:
        verified, times = hold_results(io, sample, classify, scoreboard=scoreboard)
        ledger.check_wallet(verified, same=True)
        return times
    if obs.screen is not Screen.QUALIFICATION_SETUP:
        raise Halt("请在游戏内为资格赛配好五辆车，再从资格赛准备页开始")
    board = qualifier_board(obs, sample.words, frame=sample.frame)
    if board is None or board["times"] or obs.layout_result["diagnostics"].get("expanded_slot") != 1:
        raise Halt("未确认资格赛五辆参赛车、赛道及首场位置")
    balance = wallet(sample)

    def verify_wallet(current):
        verify_visible_wallet(current, balance, same=True)

    def start_sample(current):
        if verify_setup is not None:
            verify_setup(current)
        if (wallet(current) != balance or qualification_td(current) is None
                or qualifier_board(classify(current), current.words, frame=current.frame) != board):
            raise Halt("资格赛开始前未确认原阵容、余额或智能驾驶")

    day = game_day()
    times = None
    for slot in range(1, 6):
        action = Action.START_QUALIFICATION_RACES if slot == 1 else Action.ADVANCE_BO5_NEXT_RACE
        labels = ("开始", "PLAY") if slot == 1 else ("下一场比赛", "NEXTRACE")
        decision = GauntletStepDecision(action, "mobile_qualification", obs.screen, starts_race=True,
                                       metadata=dict(series_kind="qualification", race_slot=slot,
                                                     result_slot=slot-1 if slot > 1 else None))
        point = verified_race_target(io, sample, obs, classify, labels=labels,
                                     verify_sample=start_sample if slot == 1 else verify_wallet)
        if before_start is not None:
            before_start(slot)
        if slot == 1:
            ledger.reserve(sample)
            context.event_start_attempted = True
        ledger.arm_race(slot, board["tracks"])
        io.race_evidence = dict(series="qualification")
        receipt = None

        def verify_return(check_result=None):
            nonlocal receipt, board, times
            current = io.read("qualification_race_result")
            require_clear(current, allow_close_x=False)
            verify_wallet(current)
            result_page = classify(current)
            (check_result or (lambda page: verify_bo5_result(page, decision)))(result_page)
            if slot == 5 and result_page.screen is Screen.QUALIFICATION_RESULTS:
                current, times = hold_results(io, current, classify, expected=board["times"], balance=balance,
                                              scoreboard=scoreboard)
                result = dict(index=5, track=board["tracks"][4], own=times[4], kind="qualification", day=day)
            else:
                result = record_result(board, result_page, current.words, day, frame=current.frame)
                if result is None or result.get("index") != slot:
                    raise Halt("资格赛单场编号、赛道或用时未核验")
                board = result.pop("board")
            ledger.race_result(slot, result, result_page.screen.value)
            city, leaf = result["track"].split("/", 1)
            minutes, millis = divmod(result["own"], 60000)
            seconds, millis = divmod(millis, 1000)
            io.race_evidence.update(city=city, track=leaf, race_time=f"{minutes:02d}:{seconds:02d}.{millis:03d}")
            receipt = current

        io.tap(point, "资格赛开赛未确认")
        io.wait(1)
        if io.invoke(hook, decision, verify_return=verify_return) is not True or receipt is None:
            raise Halt("资格赛单场结果未核验")
        if io.drive_blocked or io.nitro_unresponsive >= 2:
            raise Halt("智能驾驶按键响应未确认，已保留资格赛进度")
        sample, obs = receipt, classify(receipt)

    if obs.screen is not Screen.QUALIFICATION_RESULTS:
        sample = _open_final_board(io, sample, obs, classify, verify_wallet)
        sample, times = hold_results(io, sample, classify, expected=board["times"], balance=balance,
                                     scoreboard=scoreboard)
    ledger.close(sample, Screen.QUALIFICATION_RESULTS.value, preserve_qualification=True)
    return times
