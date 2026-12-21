"""Verified UI transactions used only by the Gauntlet daily loop."""
from __future__ import annotations

import math
import re

from .common_popups import (CommonPopupKind, PopupActionKind, PopupCategory,
                            find_modal_pink_close_x)
from .currency_guard import (
    GAUNTLET_REFRESH_ROIS_720P as REFRESH, SpendDecisionStatus,
    has_blue_token_pixels, inspect_gauntlet_refresh_button, inspect_gauntlet_refresh_confirm_modal,
)
from .gauntlet_guard import Halt, compact, merged, reject_risk, require_clear
from .viewport import full_frame_roi, layout_of_frame, ocr_bounds_for_frame, try_to_height_720p


def _roi(frame, rect, anchor="center", v_anchor="center"):
    return layout_of_frame(frame).roi_xywh_to_canvas(rect, anchor, v_anchor=v_anchor)


def _pt(frame, point, anchor="center", v_anchor="center"):
    return layout_of_frame(frame).point_to_canvas(point, anchor, v_anchor=v_anchor)


def center(row, *, frame=None, max_width=None, max_height=None):
    box = row.get("box")
    if not isinstance(box, (list, tuple)) or len(box) != 4 or not all(
            type(n) in (int, float) and math.isfinite(n) for n in box):
        return None
    x, y, w, h = box
    if max_width is None or max_height is None:
        fw, fh = ocr_bounds_for_frame(frame)
        if max_width is None:
            max_width = fw
        if max_height is None:
            max_height = fh
    if not (0 <= x < x + w <= max_width and 0 <= y < y + h <= max_height):
        return None
    return int(x + w / 2), int(y + h / 2)


def inside(point, roi):
    x, y, w, h = roi
    return bool(point and x <= point[0] < x + w and y <= point[1] < y + h)


def nearby(a, b, margin=6):
    return bool(a and b and abs(a[0] - b[0]) <= margin and abs(a[1] - b[1]) <= margin)


def credible(row):
    score = row.get("confidence")
    return type(score) in (float, int) and .90 <= score <= 1


def _rows(sample, roi):
    return [r for r in sample.words if compact(r.get("text", "")) and inside(center(r, frame=sample.frame), roi)]


def _pending_prompt(words):
    return re.search(r"确认|确定|是否|取消|CONFIRM|CANCEL|AREYOUSURE", merged(words))


def race_button_lit(frame, point, *, start):
    """Local BGR samples on the observed label. Grey disabled controls retain their text."""
    x, y = point
    patch = frame[y - 15:y + 15, x - 54:x + 54]
    if patch.shape != (30, 108, 3):
        return False
    blue, green, red = patch.astype("int16").transpose(2, 0, 1)
    lime = (red >= 150) & (red <= 240) & (green >= 211) & (green - red >= 19) & (blue <= 125)
    if lime.mean() >= .45:
        return True
    orange = (red >= 220) & (green >= 90) & (green <= 175) & (blue <= 80)
    return bool(start and orange.mean() >= .45)


def history_headers(frame, words):
    """Require the history title and both distinct column headers in their own regions."""
    labels = (
        ("挑战日志", (65, 80, 165, 66), "left", "top"),
        ("我的挑战", (280, 150, 210, 70), "center", "top"),
        ("被对手挑战", (815, 150, 250, 70), "center", "top"),
    )
    found = []
    for label, roi, anchor, v_anchor in labels:
        area = _roi(frame, roi, anchor, v_anchor)
        hits = [r for r in words if credible(r) and compact(r["text"]) == label
                and inside(center(r, frame=frame), area)]
        if len(hits) != 1:
            return ()
        found.extend(hits)
    return tuple(found)


def leave_challenge_history(io, sample, classify):
    from .mp_event_screen import _back_arrow

    def verify(current):
        require_clear(current, allow_close_x=False)
        if (classify(current).reason != "challenge_history" or _pending_prompt(current.words)
                or not _back_arrow(current.frame)
                or not history_headers(current.frame, current.words)):
            raise Halt("challenge_history_unverified")

    verify(sample)
    io.wait(.35)
    verify(io.read("history_back_verify"))
    io.tap(_pt(sample.frame, (38, 30), "left", "top"), "history_back_failed")
    io.wait(1)
    after = io.read("history_return")
    require_clear(after, allow_close_x=False)
    if classify(after).screen.value != "ranked_lobby":
        raise Halt("history_return_unverified")
    return after


def qualification_td(sample):
    from .mp_classic_screen import _lime_pixel_fraction
    if not any(credible(r) and compact(r["text"]) == "TOUCHDRIVE"
               for r in _rows(sample, _roi(sample.frame, (818, 610, 170, 42), "right", "bottom"))):
        return None
    values = []
    for x, label in ((840, "开"), (910, "关")):
        box_roi = _roi(sample.frame, (x, 652, 64, 42), "right", "bottom")
        hits = _rows(sample, box_roi)
        if len(hits) != 1 or not credible(hits[0]) or compact(hits[0]["text"]) != label:
            raise Halt("qualification_td_label_unverified")
        px, py, pw, ph = _roi(sample.frame, (x + 4, 657, 54, 27), "right", "bottom")
        values.append(_lime_pixel_fraction(sample.frame[py:py + ph, px:px + pw]))
    if max(values) < .5 or min(values) > .1:
        raise Halt("qualification_td_color_unverified")
    return values[0] > values[1]


def _qualification_intro_lit(frame, point):
    # The orange qualification entry overlaps the lime finish control.
    x, y = point
    patch = frame[y-15:y+15, x-54:x+54]
    if patch.shape != (30, 108, 3):
        return False
    blue, green, red = patch.transpose(2, 0, 1)
    return bool(((red >= 225) & (green >= 70) & (green <= 165) & (blue <= 75)).mean() >= .45)


def verified_race_target(io, sample, obs, classify, *, labels, verify_sample=None):
    """Two observations must agree on the page, the race and the actual button."""
    base_roi = (910, 590, 355, 126)

    def target(current):
        require_clear(current)
        if verify_sample is not None:
            verify_sample(current)
        roi = _roi(current.frame, base_roi, "right", "bottom")
        hits = [r for r in _rows(current, roi) if compact(r["text"]) in labels]
        if (len(hits) != 1 or not credible(hits[0]) or _pending_prompt(current.words)
                or has_blue_token_pixels(current.frame, roi)[0]):
            raise Halt("race_button_unverified")
        point = center(hits[0], frame=current.frame)
        text = compact(hits[0]["text"])
        if text == "资格赛":
            lit = _qualification_intro_lit(current.frame, point)
        else:
            lit = race_button_lit(current.frame, point, start=text in ("开始", "PLAY"))
        if not lit:
            raise Halt("race_button_inactive")
        # A number or second label beside the expected button may denote a cost.
        x, y = point
        if any(r is not hits[0] for r in _rows(current, (x - 130, y - 40, 260, 80))):
            raise Halt("race_button_extra_label")
        return point, text

    def identity(page):
        return (page.screen, page.ready_to_start, page.bo5_race_kind, page.bo5_race_index,
                page.bo5_race_won, page.attack_summary_won, page.attack_snapshot,
                page.tickets_cur, page.selected_zone)

    # The completed stunt mission banner temporarily covers Continue.
    for _ in range(8):
        text = merged(sample.words)
        if (labels != ("继续","CONTINUE") or "已完成" not in text or "等级" not in text
                or "在对决中" not in text or "继续" in text):
            break
        require_clear(sample)
        io.wait(.6)
        sample = io.read("summary_mission_banner")
        if identity(classify(sample)) != identity(obs):
            raise Halt("race_button_or_page_changed")
    from .button_frames import bright_sweep, label_state, retry_delay
    first = None
    for attempt in range(6):
        if attempt:
            io.wait(retry_delay(attempt-1))
            fresh = io.read("race_button_recheck")
            if identity(classify(fresh)) != identity(obs):
                raise Halt("race_button_or_page_changed")
        else:
            fresh = sample
        try:
            point, current = target(fresh)
        except Halt as exc:
            roi = _roi(fresh.frame, base_roi, "right", "bottom")
            rows = [r for r in _rows(fresh, roi) if compact(r["text"])]
            # The diagonal curtain can leave the completed BO5 visible before
            # Continue appears. Wait only; two clear new reads are still needed.
            if (exc.reason == "race_button_unverified" and not rows and attempt < 4
                    and labels == ("继续", "CONTINUE")
                    and obs.screen.value == "attack_result_summary"
                    and type(obs.attack_summary_won) is bool
                    and not _pending_prompt(fresh.words)
                    and not has_blue_token_pixels(fresh.frame, roi)[0]):
                first = None
                continue
            if (exc.reason not in ("race_button_unverified","race_button_inactive")
                    or attempt == 5 or len(rows) != 1 or _pending_prompt(fresh.words)
                    or has_blue_token_pixels(fresh.frame, roi)[0]
                    or not credible(rows[0])
                    or not (bright_sweep(fresh.frame, center(rows[0], frame=fresh.frame)) or (
                        label_state(rows[0]["text"], labels) == "fragment" and
                        race_button_lit(fresh.frame, center(rows[0], frame=fresh.frame), start="开始" in labels)))):
                raise
            first = None
            continue
        if first is None:
            first, label, sample = point, current, fresh
            continue
        second = point
        break
    else:
        raise Halt("race_button_unverified")
    if label != current or not nearby(first, second) or identity(classify(fresh)) != identity(obs):
        raise Halt("race_button_or_page_changed")
    if label == "开始" and getattr(obs.screen, "value", None) == "qualification_setup":
        before, after = qualification_td(sample), qualification_td(fresh)
        if before != after:
            raise Halt("qualification_td_changed")
        if after is False:
            io.tap(_pt(fresh.frame, (873, 672), "right", "bottom"), "qualification_td_enable_failed")
            io.wait(.45)
            check = io.read("qualification_td_check")
            point, text = target(check)
            if (qualification_td(check) is not True or identity(classify(check)) != identity(obs)
                    or text != label or not nearby(point,second)):
                raise Halt("qualification_td_unverified")
            return point
    return second


def _finish_label(sample, area, pattern, *, anchor=None, v_anchor=None):
    roi = _roi(sample.frame, area, anchor, v_anchor or "center") if anchor is not None else area
    hits = [r for r in _rows(sample, roi) if re.fullmatch(pattern, compact(r["text"]))]
    if len(hits) != 1 or not credible(hits[0]):
        raise Halt("early_finish_label_unverified")
    return compact(hits[0]["text"]), center(hits[0], frame=sample.frame)


def winning_dialog(words):
    title = merged(words)
    return all(t in title for t in ("如果你现在离开挑战", "将被视作获胜", "总评分", "未完成"))


def _winning_score(sample, io):
    area = _roi(sample.frame, (475, 540, 200, 82), "center", "center")
    parts = sorted((r for r in _rows(sample, area) if compact(r["text"])),
                   key=lambda r: center(r, frame=sample.frame)[0])
    if len(parts) == 1:
        return _finish_label(sample, area, r"总评分:[+][1-9][0-9]{0,2}")[0]
    p0_roi = _roi(sample.frame, (510, 555, 105, 50), "center", "center")
    p1_roi = _roi(sample.frame, (620, 555, 55, 50), "center", "center")
    if (not io or len(parts) != 2 or compact(parts[0]["text"]) != "总评分:"
            or not .85 <= parts[0].get("confidence", 0) <= 1 or not credible(parts[1])
            or not re.fullmatch(r"[+][1-9]\d{0,2}", compact(parts[1]["text"]))
            or not inside(center(parts[0], frame=sample.frame), p0_roi)
            or not inside(center(parts[1], frame=sample.frame), p1_roi)):
        raise Halt("early_finish_label_unverified")
    import cv2
    zx, zy, zw, zh = _roi(sample.frame, (500, 550, 186, 60), "center", "center")
    for factor in (3, 4):
        io.check()
        zoom = cv2.resize(sample.frame[zy:zy+zh, zx:zx+zw], None, fx=factor, fy=factor,
                          interpolation=cv2.INTER_CUBIC)
        rows = io.ocr_fn(io.context, zoom, (0, 0, zoom.shape[1], zoom.shape[0]))
        io.check()
        if (len(rows) != 2 or not all(credible(r) and center(r, frame=zoom) for r in rows)
                or merged(sorted(rows, key=lambda r: center(r, frame=zoom)[0])) != merged(parts)):
            raise Halt("early_finish_label_unverified")
    return merged(parts)


def _winning_fields(sample, outcomes, io):
    """Prove this is a win from the explicit verdict and both columns of times."""
    if (len(outcomes) != 5 or outcomes.count("win") != 3
            or outcomes.count("pending") not in (1, 2)):
        raise Halt("early_finish_state")
    _finish_label(sample, (565, 65, 150, 78), "完成", anchor="center", v_anchor="center")
    _finish_label(sample, (475, 160, 320, 48), "如果你现在离开挑战,?", anchor="center", v_anchor="center")
    _finish_label(sample, (490, 201, 310, 42), "将被视作获胜。?", anchor="center", v_anchor="center")
    _winning_score(sample, io)
    _finish_label(sample, (665, 540, 95, 82), "GP", anchor="center", v_anchor="center")
    if re.search("失败|失利|认输|放弃|退出|取消|扣除|购买|充值|升级|确认|重试", merged(sample.words)):
        raise Halt("early_finish_conflict")
    clock = r"00:[0-5][0-9][.][0-9]{3}|01:[0-5][0-9][.][0-9]{3}"
    pairs = []
    for i, expected in enumerate(outcomes):
        y = 260 + i*53
        left, _ = _finish_label(sample, (381, y, 155, 48), clock, anchor="center", v_anchor="center")
        right, _ = _finish_label(sample, (700, y, 165, 48), clock + "|未完成", anchor="center", v_anchor="center")
        actual = "pending" if right == "未完成" else "win" if right < left else "loss"
        if (actual != expected or left == right or "00:00.000" in (left, right)
                or (actual == "pending" and i < 5 - outcomes.count("pending"))):
            raise Halt("early_finish_time_conflict")
        pairs.append((left,right))
    _, button = _finish_label(sample, (856, 550, 280, 70), "完成", anchor="center", v_anchor="center")
    if not race_button_lit(sample.frame, button, start=False):
        raise Halt("early_finish_disabled")
    return button, tuple(pairs)


def winning_finish_quote(sample, outcomes, io=None):
    button, pairs = _winning_fields(sample, outcomes, io)
    # Only a weak isolated glyph in the obscured background beneath the dialog.
    ignore_roi = _roi(sample.frame, (430, 643, 75, 65), "center", "bottom")
    rows = [r for r in sample.words if not (
        r.get("text") == "元" and r.get("confidence", 1) < .4
        and inside(center(r, frame=sample.frame), ignore_roi))]
    require_clear(sample, words=rows, allow_close_x=False)
    return button, pairs


def _win_badge_reference(sample, states, io):
    """Identify a saved scoreboard for comparison only. Never return a tap target."""
    from .screen_risk import risk_words
    hits = [r for r in sample.words if risk_words([r])]
    canvas, layout = try_to_height_720p(sample.frame)
    badge_roi = _roi(sample.frame, (338, 181, 13, 13), "center", "center")
    if (len(hits) != 1 or risk_words(sample.words) != ("¥",)
            or compact(hits[0]["text"]) != "¥" or not 0 < hits[0].get("confidence", 1) < .3
            or not inside(center(hits[0], frame=sample.frame), badge_roi)
            or not all(8 <= w <= 17 for w in hits[0]["box"][2:])
            or canvas is None or layout is None):
        raise Halt("popup:forbidden_purchase")
    # White opponent shield with a dark pink star, border and tapered base.
    sx, sy, sw, sh = layout.roi_xywh_to_canvas((332, 172, 27, 35), "center", v_anchor="center")
    patch = canvas[sy:sy+sh, sx:sx+sw]
    if patch.shape != (35, 27, 3):
        raise Halt("popup:forbidden_purchase")
    white = patch.min(axis=2) > 180
    if (not white[4,4:22].all() or white[8:13,5:21].mean() < .85
            or white[15:19,11:15].mean() > .25 or white[20:23,6:20].mean() < .8
            or white[28:34,:5].any() or white[28:34,-5:].any()
            or white[28:33,9:17].sum() < 9):
        raise Halt("popup:forbidden_purchase")
    require_clear(sample, words=[r for r in sample.words if r is not hits[0]], allow_close_x=False)
    return _winning_fields(sample, states, io)[1]


def _clean_win_pair(io, states, times):
    previous = None
    for _ in range(2):
        io.wait(.45)
        fresh = io.read("early_finish_resume_check")
        point, pairs = winning_finish_quote(fresh, states, io)
        if times != pairs or (previous is not None and not nearby(previous, point)):
            raise Halt("early_finish_changed")
        previous = point
    return point


def resume_winning_finish(io, sample, debug):
    """Resume only the exact interrupted pre-click dialog, never a new challenge."""
    import json
    import cv2
    import numpy as np
    from .gauntlet_guard import Sample

    io.check()
    try:
        report = json.loads((debug / "gauntlet_daily_run.json").read_bytes())
        guard = report["guard"]
        last = report["history"][-1]
        count = last["metadata"]["result_slot"]
        badge = (guard["stage"] in ("early_finish_dialog", "early_finish_win")
                 and guard["reason"] == "popup:forbidden_purchase")
        label = (guard["stage"] == "early_finish_dialog"
                 and guard["reason"] == "early_finish_label_unverified")
        if (report["status"] != "stop_safety_blocked" or not (badge or label)
                or not re.fullmatch("[a-f0-9]{32}", guard["case"])
                or last["action"] != "finish_attack_early" or last["reason"] != "verified_three_wins"
                or count not in (3, 4)):
            raise Halt("early_finish_no_verified_series")
        results = [item["observation"] for item in report["history"][-count:]]
        if not all(r["bo5_race_index"] == i and r["bo5_race_kind"] == "attack"
                   and type(r["bo5_race_won"]) is bool for i,r in enumerate(results, 1)):
            raise Halt("early_finish_no_verified_series")
        states = ["win" if r["bo5_race_won"] else "loss" for r in results] + ["pending"]*(5-count)
        case = debug / "gauntlet-guards" / guard["case"]
        frame = cv2.imdecode(np.frombuffer((case / "frame.png").read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        canvas, _ = try_to_height_720p(frame)
        if canvas is None or frame is None:
            raise Halt("early_finish_missing_dialog")
        frame = canvas
    except (OSError, KeyError, TypeError, ValueError, IndexError, cv2.error) as exc:
        raise Halt("early_finish_no_verified_series") from exc

    io.check()
    saved = Sample(frame, io.ocr_fn(io.context, frame, full_frame_roi(frame)), None, None)
    io.check()
    if badge:
        times = _win_badge_reference(saved, states, io)
        if winning_finish_quote(sample, states, io)[1] != times:
            raise Halt("early_finish_changed")
        point = _clean_win_pair(io, states, times)
        io.evidence("early_finish_resume", str(count))
        io.tap(point, "early_finish_win_tap_failed")
        return
    previous, times = winning_finish_quote(saved, states, io)
    for n in range(2):
        if n:
            io.wait(.35)
            sample = io.read("early_finish_resume_check")
        point, pairs = winning_finish_quote(sample, states, io)
        if not nearby(previous, point) or times != pairs:
            raise Halt("early_finish_changed")
    io.evidence("early_finish_resume", str(count))
    io.tap(point, "early_finish_win_tap_failed")


def interrupted_win(debug, day, sample, page):
    """Bind a won board to this day's interrupted return, including all five opponent clocks."""
    import json
    from datetime import datetime, timezone
    try:
        report = json.loads((debug / "gauntlet_daily_run.json").read_bytes())
        guard = report["guard"]
        allowed_reasons = ("early_finish_wrong_page", "passive_screen:blueprint_reveal")
        if (report["mode"] != "sandbag_daily" or report["status"] != "stop_safety_blocked"
                or guard["stage"] != "early_finish_return" or guard["reason"] not in allowed_reasons
                or not re.fullmatch("[a-f0-9]{32}", guard["case"])):
            raise Halt("early_finish_no_verified_series")
        case = debug / "gauntlet-guards" / guard["case"]
        evidence = case / "report.json"
        if (json.loads(evidence.read_bytes()) != guard or not (case / "frame.png").is_file()
                or datetime.fromtimestamp(evidence.stat().st_mtime, timezone.utc).strftime("%Y%m%d") != day):
            raise Halt("early_finish_no_verified_series")
        history = report["history"]
        last = history[-1]
        n = last["metadata"]["result_slot"]
        blue_ok = (
            sample.blue >= report["blue_tokens_latest"]
            if guard["reason"] == "passive_screen:blueprint_reveal"
            else sample.blue == report["blue_tokens_latest"]
        )
        if (last["action"] != "finish_attack_early" or last["reason"] != "verified_three_wins"
                or n not in (3, 4) or history[-n-1]["action"] != "start_attack_race"
                or sample.blue is None or not blue_ok
                or report["blue_tokens_latest"] < report["blue_tokens_baseline"]):
            raise Halt("early_finish_no_verified_series")
        initial = history[-n-1]["observation"]
        before = initial["attack_snapshot"]
        after = page.attack_snapshot
        if (not before["complete"] or before["slot_outcomes"] != ["pending"]*5
                or not after["complete"] or before["tracks"] != list(map(list, after["tracks"]))
                or before["opponent_times"] != list(after["opponent_times"])
                or len(before["tracks"]) != 5 or len(before["opponent_times"]) != 5
                or page.tickets_cur is None or page.tickets_max != 5
                or initial["tickets"] != [page.tickets_cur, 5]):
            raise Halt("early_finish_changed")
        outcomes = []
        races = report["race_summaries"][-n:]
        for i, row in enumerate(history[-n:], 1):
            result, race = row["observation"], races[i-1]
            if (result["bo5_race_index"] != i or result["bo5_race_kind"] != "attack"
                    or type(result["bo5_race_won"]) is not bool or race["race_slot"] != i
                    or race["verified"] is not True or race["status"] != "finished_race"
                    or race["lifecycle"]["result_confirmed"] is not True):
                raise Halt("early_finish_no_verified_series")
            outcomes.append("win" if result["bo5_race_won"] else "loss")
        if (outcomes.count("win") != 3 or outcomes[-1] != "win"
                or list(after["slot_outcomes"]) != outcomes + ["pending"]*(5-n)):
            raise Halt("early_finish_changed")
        return n, (tuple(map(tuple, before["tracks"])), tuple(before["opponent_times"]),
                   tuple(after["slot_outcomes"]), page.tickets_cur)
    except (OSError, KeyError, ValueError, TypeError, IndexError) as exc:
        raise Halt("early_finish_no_verified_series") from exc


def _early_finish_showcase_continue(sample):
    """Detect the white Continue button on a settled free pack or Hall showcase during return."""
    from .currency_guard import is_forbidden_purchase_visual
    from .hall_reward import hall_cards
    from .screen_risk import CRITICAL, store_grid

    hall = hall_cards(sample.frame, sample.words)
    if hall:
        return hall["target"]
    btn = reward_continue(sample)
    if btn and btn[0] == "继续":
        return btn[1]
    rows = sample.words
    title = merged(rows)
    canvas, layout = try_to_height_720p(sample.frame)
    if (
        canvas is None
        or layout is None
        or "你获得了这些奖励" not in title
        or "恭喜" not in title
        or CRITICAL.search(title)
        or store_grid(rows)
        or is_forbidden_purchase_visual(sample.frame)
        or _pending_prompt(rows)
        or re.search("购买|充值|支付|兑换|出售|抽取|再来|领取|商店|确认|取消|升级|解锁|PRICE|CANCEL|CONFIRM", title.upper())
    ):
        return None
    bx, by, bw, bh = layout.roi_xywh_to_canvas((1067, 629, 173, 58), "right", v_anchor="bottom")
    patch = canvas[by:by+bh, bx:bx+bw]
    if patch.size == 0 or (patch.min(axis=2) > 190).mean() < 0.78:
        return None
    cont_roi = layout.roi_xywh_to_canvas((1050, 606, 221, 110), "right", v_anchor="bottom")
    hits = [r for r in _rows(sample, cont_roi) if credible(r) and compact(r["text"]) == "继续"]
    return center(hits[0], frame=sample.frame) if len(hits) == 1 else None


def wait_attack_return(io, classify, stage):
    """The loading splash after Return can persist for more than a minute."""
    ordinary = 0
    delay = 1
    level_seen = False
    showcase_clicks = 0
    for _ in range(110):
        io.wait(delay)
        current = io.read(stage)
        if stage == "early_finish_return":
            from .common_popups import close_level, level_header
            from .currency_guard import is_forbidden_purchase_visual
            from .passive_screen import passive_screen, reward_reveal
            from .screen_risk import CRITICAL, store_grid

            if level_header(current.words):
                if level_seen:
                    raise Halt("season_reward_changed")
                level_seen = True
                current = close_level(io, current)
            raw_title = merged(current.words)
            if "点击任意位置跳过" in raw_title and (
                passive_screen(current.frame, current.words) == "blueprint_reveal"
                or reward_reveal(current.frame, current.words)
                or (
                    "名人堂" in raw_title
                    and "狂野之星组" in raw_title
                    and not CRITICAL.search(raw_title)
                    and not store_grid(current.words)
                    and not is_forbidden_purchase_visual(current.frame)
                )
            ):
                delay = 1.0
                continue
            pt = _early_finish_showcase_continue(current)
            if pt is not None and showcase_clicks < 3:
                io.wait(0.4)
                again = io.read(stage)
                pt2 = _early_finish_showcase_continue(again)
                if pt2 is not None and nearby(pt, pt2):
                    showcase_clicks += 1
                    io.evidence(stage, f"showcase_{showcase_clicks}")
                    io.tap(pt2, "early_finish_showcase_tap_failed")
                    delay = 1.5
                    continue
        page = classify(current)
        reject_risk(current, popup=page.popup)
        yield current, page
        text = merged(current.words)
        if (page.screen.value == "unknown" and "竞速传奇" in text and "狂野" in text
                and current.frame.mean() < 60):
            delay = 1.5
            continue
        ordinary += 1
        if ordinary >= 35:
            return
        delay = 1


def finish_three(io, sample, classify, index, *, interrupted_board=None):
    if index not in (3, 4):
        raise Halt("early_finish_index")

    def back(s):
        page = classify(s)
        require_clear(s, allow_close_x=False)
        if (page.bo5_race_kind != "attack" or page.bo5_race_index != index
                or page.bo5_race_won is not True):
            raise Halt("early_finish_result_changed")
        return _finish_label(s, (55, 618, 300, 91), "返回大厅", anchor="left", v_anchor="bottom")[1], index

    def board_state(s):
        page = classify(s)
        require_clear(s, allow_close_x=False)
        states = tuple((page.attack_snapshot or {}).get("slot_outcomes", ()))
        if (page.screen.value != "attack_squad" or _pending_prompt(s.words) or len(states) != 5
                or states[:index].count("win") != 3 or states[index-1] != "win"
                or states[:index].count("loss") != index-3
                or any(v != "pending" for v in states[index:])):
            raise Halt("early_finish_board_unverified")
        if interrupted_board is not None:
            snap = page.attack_snapshot
            identity = (tuple(map(tuple, snap.get("tracks", ()))),
                        tuple(snap.get("opponent_times", ())), states, page.tickets_cur)
            if (not snap.get("complete") or len(identity[0])!=5 or len(identity[1])!=5
                    or page.tickets_max!=5 or identity != interrupted_board):
                raise Halt("early_finish_changed")
        return states

    def board(s):
        states = board_state(s)
        return _finish_label(s, (1040, 66, 210, 79), "完成", anchor="right", v_anchor="top")[1], states

    def visible_board(s):
        """Opening the finish preview is distinct from accepting its result."""
        names = merged(s.words)
        if ("自动选车" not in names or "开始" not in names or "完成" not in names
                or "未完成" in names or "离开挑战" in names or _pending_prompt(s.words)):
            return
        fx, fy, fw, fh = _roi(s.frame, (1052, 83, 178, 41), "right", "top")
        if (s.frame[fy:fy+fh, fx:fx+fw].min(axis=2) > 215).mean() < .78:
            return
        page = classify(s)
        snap = page.attack_snapshot or {}
        if (page.screen.value != "attack_squad" or not snap.get("complete")
                or page.tickets_cur is None or page.tickets_max != 5
                or len(snap.get("tracks", ())) != 5 or len(snap.get("opponent_times", ())) != 5
                or s.blue is None or s.coins is None):
            return
        point, outcomes = board(s)
        return (point, (snap["tracks"], snap["opponent_times"], outcomes, page.tickets_cur, s.blue, s.coins))

    def twice(s, read, stage):
        p, key = read(s)
        io.wait(.35)
        q, again = read(io.read(stage))
        if not nearby(p, q) or key != again:
            raise Halt("early_finish_changed")
        io.evidence(stage, str(index))
        io.tap(q, stage + "_tap_failed")
        return key

    if interrupted_board is None:
        twice(sample, back, "early_finish_back")
        for current, page in wait_attack_return(io, classify, "early_finish_return"):
            if page.screen.value == "attack_squad":
                break
            if page.screen.value not in ("unknown","bo5_race_result"):
                raise Halt("early_finish_wrong_page")
        else:
            raise Halt("early_finish_timeout")
    else:
        current = sample
    # The diagonal wipe can uncover all five outcomes while still covering
    # the top-right Finish button. Wait only on the same clean won board.
    original = board_state(current)
    for _ in range(4):
        if _rows(current, _roi(current.frame, (1040, 66, 210, 79), "right", "top")):
            break
        io.wait(.45)
        current = io.read("early_finish_board_wait")
        if board_state(current) != original:
            raise Halt("early_finish_changed")
    states = twice(current, board, "early_finish_board")
    io.wait(1.5)
    dialog = io.read("early_finish_dialog")
    # A tap immediately after a toast or level-up can be swallowed. Open the
    # preview once more only on three fresh matching, unobscured boards.
    if "自动选车" in merged(dialog.words) and (source := visible_board(current)):
        retry = None
        for attempt in range(3):
            if attempt:
                io.wait(.55)
                dialog = io.read("early_finish_dialog")
            if winning_dialog(dialog.words):
                break
            retry = visible_board(dialog)
            if not retry or not nearby(source[0], retry[0], 3) or source[1] != retry[1]:
                raise Halt("early_finish_changed")
        else:
            io.evidence("early_finish_board_retry", str(index))
            io.tap(retry[0], "early_finish_board_tap_failed")
            io.wait(1.5)
            dialog = io.read("early_finish_dialog")
    previous = None
    times = None
    for attempt in range(2):
        if attempt:
            io.wait(.35)
            dialog = io.read("early_finish_win")
        try:
            point, pairs = winning_finish_quote(dialog, states, io)
        except Halt as exc:
            if exc.reason != "popup:forbidden_purchase":
                raise
            # A single weak shield glyph can justify waiting, never clicking.
            # Archive the intercept, then require two wholly clean new frames.
            pairs = _win_badge_reference(dialog, states, io)
            if times is not None and pairs != times:
                raise Halt("early_finish_changed")
            io.evidence("stop_safety_blocked", exc.reason)
            point = _clean_win_pair(io, states, pairs)
            break
        if previous is not None and (not nearby(previous, point) or pairs != times):
            raise Halt("early_finish_changed")
        previous, times = point, pairs
    io.evidence("early_finish_win", str(index))
    io.tap(point, "early_finish_win_tap_failed")


def duel_welcome_close(sample):
    from .passive_screen import passive_screen
    if passive_screen(sample.frame, sample.words) != "duel_info":
        return None
    point = find_modal_pink_close_x(sample.frame)
    return point if inside(point, _roi(sample.frame, (1140, 100, 80, 65), "center", "center")) else None


def season_claim_target(sample):
    """Only the finished duel card on the multiplayer home, never the store banner."""
    def label(area, name, anchor="center", v_anchor="center"):
        roi = _roi(sample.frame, area, anchor, v_anchor)
        hits = [r for r in _rows(sample, roi) if credible(r) and compact(r["text"]) == name]
        return center(hits[0], frame=sample.frame) if len(hits) == 1 else None

    if (label((180, 125, 330, 70), "马上领取你的奖励!") and label((40, 591, 160, 57), "评级分", "left", "bottom")
            and label((250, 590, 140, 60), "排名", "left", "bottom") and label((390, 225, 145, 78), "擂台币")
            and label((655, 225, 110, 78), "蓝币") and label((975, 225, 200, 78), "擂台币")):
        area = _roi(sample.frame, (1010, 600, 253, 110), "right", "bottom")
        hits = [r for r in _rows(sample, area) if credible(r) and compact(r["text"]) == "领取"]
        target = center(hits[0], frame=sample.frame) if len(hits) == 1 else None
        if not target or len(_rows(sample, area)) != 1 or _pending_prompt(sample.words):
            return None
        blue_roi = _roi(sample.frame, (655, 225, 110, 78), "center", "center")
        require_clear(sample, words=[r for r in sample.words if not (
            compact(r["text"]) == "蓝币" and inside(center(r, frame=sample.frame), blue_roi))])
        return _yellow_claim(sample, target)

    if not (label((60, 370, 320, 90), "经典系列赛") and label((370, 365, 240, 100), "试驾挑战")
            and label((725, 610, 150, 83), "多人", "center", "bottom")
            and label((940, 60, 245, 80), "赛事结束", "center", "top")
            and label((940, 445, 245, 60), "奖励已就绪")):
        return None
    area = _roi(sample.frame, (940, 505, 245, 50), "center", "center")
    hits = [r for r in _rows(sample, area) if credible(r) and compact(r["text"]) == "领取"]
    target = center(hits[0], frame=sample.frame) if len(hits) == 1 else None
    if not target or len(_rows(sample, area)) != 1 or _pending_prompt(sample.words):
        return None
    require_clear(sample)
    return _yellow_claim(sample, target)


def _yellow_claim(sample,target):
    x,y = target
    b,g,r = sample.frame[y-12:y+12,x-75:x+75].astype("int16").transpose(2,0,1)
    if ((r>225)&(g>185)&(b<95)).mean() >= .62:
        return target
    return None


def _final_reward_tail(sample, rows):
    """The 18 and 22 milestones can reveal one shared reward carousel."""
    # The scroll ends on the currency card. Verify a single duplicate epic
    # blueprint and its passive trade value at the left, outside the button.
    canvas, layout = try_to_height_720p(sample.frame)
    if canvas is None or layout is None:
        return None
    bx, by, bw, bh = layout.roi_xywh_to_canvas((1067, 629, 173, 58), "right", v_anchor="bottom")
    patch = canvas[by:by+bh, bx:bx+bw]
    amount_roi = layout.roi_xywh_to_canvas((611, 446, 97, 56), "center", v_anchor="center")
    if (patch.size == 0 or (patch.min(axis=2) > 190).mean() < .8
            or not any(compact(r["text"]) == "1,100" and credible(r)
                       and inside(center(r, frame=sample.frame), amount_roi) for r in rows)):
        return None
    expected = [
        (layout.roi_xywh_to_canvas((120, 165, 165, 49), "center", v_anchor="center"), "史诗卡牌"),
        (layout.roi_xywh_to_canvas((238, 205, 88, 36), "center", v_anchor="center"), "图纸"),
        (layout.roi_xywh_to_canvas((115, 480, 177, 36), "center", v_anchor="center"), "交易价格:"),
        (layout.roi_xywh_to_canvas((154, 515, 98, 32), "center", v_anchor="center"), "40"),
    ]
    card_roi = layout.roi_xywh_to_canvas((75, 160, 251, 392), "center", v_anchor="center")
    body_roi = layout.roi_xywh_to_canvas((80, 240, 236, 240), "center", v_anchor="center")
    card = [r for r in rows if inside(center(r, frame=sample.frame), card_roi)]
    for area, text in expected:
        hits = [r for r in card if inside(center(r, frame=sample.frame), area)]
        if len(hits) != 1 or not credible(hits[0]) or compact(hits[0]["text"]) != text:
            return None
        card.remove(hits[0])
    if (not 2 <= len(card) <= 5 or any(not inside(center(r, frame=sample.frame), body_roi)
            or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,24}|×1", compact(r["text"])) for r in card)):
        return None
    # Only the last glyph of the preceding blueprint can remain at x=0.
    clip_roi = layout.roi_xywh_to_canvas((0, 213, 24, 23), "left", v_anchor="center")
    clipped = [r for r in rows if inside(center(r, frame=sample.frame), clip_roi)]
    if (len(clipped) > 1 or clipped and (compact(clipped[0]["text"]) != "纸"
                                      or clipped[0]["box"][0] > 6)):
        return None
    return [r for r in rows if r not in clipped and not inside(center(r, frame=sample.frame), card_roi)]


def reward_continue(sample):
    """Known earned coins, two blueprints or daily progress, never trade controls."""
    rows = sample.words
    title = merged(rows)
    if "你获得了这些奖励" in title:
        texts = [compact(r["text"]) for r in rows if compact(r["text"])]
        if any(t in ("擂台币", "播台币") for t in texts):
            # Single earned gauntlet currency card. Ignore the unreadable G logo only.
            expected = [
                (_roi(sample.frame, (510, 65, 260, 58), "center", "top"), "你获得了这些奖励"),
                (_roi(sample.frame, (660, 210, 110, 65), "center", "center"), "擂台币|播台币"),
                (_roi(sample.frame, (575, 435, 130, 75), "center", "center"), "[1-9][0-9,]{1,5}"),
                (_roi(sample.frame, (1050, 606, 221, 110), "right", "bottom"), "继续"),
            ]
            logo_roi = _roi(sample.frame, (530, 290, 220, 145), "center", "center")
            visible = [r for r in rows if compact(r["text"])
                       and not (r.get("confidence", 0) < .2 and inside(center(r, frame=sample.frame), logo_roi))]
            if "图纸" in texts:
                visible = _final_reward_tail(sample, visible)
                if not visible:
                    return None
            if (any(sum(r.get("confidence", 0) >= .8 and bool(re.fullmatch(pattern, compact(r["text"])))
                        and inside(center(r, frame=sample.frame), area) for r in visible) != 1 for area, pattern in expected)
                    or len([r for r in visible if not re.fullmatch("恭喜!?", compact(r["text"]))]) != 4):
                return None
        elif "图纸" in texts:
            # The trade values are passive labels below both earned cards.
            def has(area, value, threshold=.8, anchor="center", v_anchor="center"):
                roi = _roi(sample.frame, area, anchor, v_anchor)
                return any(compact(r["text"]) == value and r.get("confidence", 0) >= threshold
                           for r in _rows(sample, roi))
            def career_cards(dx):
                if texts.count("史诗卡牌") != 2:
                    return False
                # A duplicate has trade value, an incomplete car has a progress
                # fraction. Require a distinct footer on each earned card.
                types = []
                for index, x in enumerate((578-dx, 860-dx), 1):
                    if not has((x-80, 165, 160, 45), "史诗卡牌", .9):
                        return False
                    if has((x-90, 480, 180, 52), "交易价格:", .8 if texts.count("交易价格:") == 2 else .9):
                        types.append("trade")
                    prog_roi = _roi(sample.frame, (x-70, 498, 140, 41), "center", "center")
                    for r in _rows(sample, prog_roi):
                        progress = re.fullmatch(r"(\d{1,3})/([1-9]\d{0,2})", compact(r["text"]))
                        if "/" in compact(r["text"]):
                            if not progress or not credible(r) or int(progress[1]) >= int(progress[2]):
                                return False
                            types.append("progress")
                    if len(types) != index:
                        return False
                return types.count("trade") == texts.count("交易价格:")
            bottom_strip = _roi(sample.frame, (0, 555, 1280, 165), "stretch", "bottom")
            if (not has((510, 65, 260, 58), "你获得了这些奖励", anchor="center", v_anchor="top")
                    or not any((has((230-dx, 300, 180, 110), "进阶", .70)
                                    or (has((230-dx, 300, 180, 110), "职业", .90) and career_cards(dx))
                                    or (has((230-dx, 300, 180, 110), "进价", .70)
                                        and texts.count("史诗卡牌") == 2))
                               and all(has((x-dx, 180, 260, 90), "图纸") for x in (480, 765))
                               for dx in (0, 220))
                    or texts.count("图纸") != 2 or texts.count("继续") != 1
                    or any(compact(r["text"]) != "继续" for r in _rows(sample, bottom_strip))
                    or re.search("兑换|出售|抽取|再来|领取|商店|确认|升级|解锁", title)):
                return None
        elif (not all(re.fullmatch(r"恭喜!?|你获得了这些奖励|金币|[0-9,]+|继续", t) for t in texts)
                or not 1 <= texts.count("金币") <= 2
                or texts.count("金币") != sum(bool(re.fullmatch("[0-9,]+", t)) for t in texts)):
            return None
        label, area = "继续", _roi(sample.frame, (1050, 606, 221, 110), "right", "bottom")
    elif "你已晋升到" in title:
        names = [compact(r["text"]) for r in _rows(sample, _roi(sample.frame, (495, 270, 295, 156), "center", "center")) if credible(r)]
        if (len(names) != 1 or not re.fullmatch("[一-龥]{2,5}", names[0])
                or not any(credible(r) and compact(r["text"]) == "你已晋升到"+names[0]+"联赛"
                           for r in _rows(sample, _roi(sample.frame, (385, 135, 510, 70), "center", "center")))
                or any(compact(r["text"]) not in ("恭喜!", "恭喜", names[0], "你已晋升到"+names[0]+"联赛", "点击继续")
                       for r in rows)):
            return None
        label, area = "点击继续", _roi(sample.frame, (530, 625, 220, 92), "center", "bottom")
    elif "每日挑战奖励" in title and re.search(r"\d+/22", title):
        label, area = "点击继续", _roi(sample.frame, (530, 625, 220, 92), "center", "bottom")
    else:
        return None
    require_clear(sample)
    hits = [r for r in _rows(sample, area) if credible(r) and compact(r["text"]) == label]
    if len(hits) != 1 or _pending_prompt(rows):
        return None
    return label, center(hits[0], frame=sample.frame)


def expand_unread_map(io, sample, obs, classify):
    """Only unfold one missing map on an otherwise stable five-track challenge."""
    def candidate(page, frame):
        snap, layout = page.attack_snapshot or {}, page.layout_result or {}
        tracks = snap.get("tracks", ())
        times = snap.get("opponent_times", ())
        diag = layout.get("diagnostics", {})
        cells = diag.get("cells", ())
        if (layout.get("layout") != "challenge" or len(cells) != 5
                or len(tracks) != 5 or tracks.count(None) not in (1, 2) or len(times) != 5
                or not all(type(v) in (float,int) and 5 <= v <= 180 for v in times)
                or "自动选车" not in page.observed_text or "开始" not in page.observed_text):
            return None
        # Two unreadable small captions are recoverable only before racing.
        # The expanded view must resolve all five, preserving every known name.
        if tracks.count(None) == 2 and (
                diag.get("expanded_slot") not in range(1,6)
                or list(snap.get("slot_outcomes", ())) != ["pending"]*5):
            return None
        i = tracks.index(None)
        if diag.get("expanded_slot") == i+1 or snap["slot_outcomes"][i] != "pending":
            return None
        left, right = cells[i]
        vp = layout_of_frame(frame)
        fw = vp.canvas_width
        tap_y = _pt(frame, (0, 300), "center", "center")[1]
        if 50 <= left < right <= fw - 20 and 0.081 * fw < right - left < 0.096 * fw:
            return i, (round((left + right) / 2), tap_y)

    first = candidate(obs, sample.frame)
    if not first:
        return None
    require_clear(sample)
    io.wait(.25)
    again = io.read("map_expand_check")
    require_clear(again)
    page = classify(again)
    second = candidate(page, again.frame)
    if (not second or second[0] != first[0] or not nearby(first[1], second[1])
            or obs.attack_snapshot != page.attack_snapshot or obs.tickets_cur != page.tickets_cur
            or _pending_prompt(again.words)):
        return again
    io.tap(second[1], "map_expand_failed")
    io.wait(.9)
    after = io.read("map_expanded")
    require_clear(after)
    updated = classify(after)
    snap = updated.attack_snapshot or {}
    old = obs.attack_snapshot
    if (updated.screen != obs.screen or updated.tickets_cur != obs.tickets_cur
            or (updated.layout_result or {}).get("diagnostics", {}).get("expanded_slot") != first[0]+1
            or old["slot_outcomes"] != snap.get("slot_outcomes")
            or old["opponent_times"] != snap.get("opponent_times")
            or not snap.get("complete") or any(a and a!=b for a,b in zip(old["tracks"], snap["tracks"]))):
        raise Halt("map_expand_unverified")
    return after


def challenge_ticket_target(sample, obs, target):
    """Check the ticket counter and all three one-ticket buttons before entry."""
    require_clear(sample)
    counter = _rows(sample, _roi(sample.frame, (465, 134, 169, 37), "center", "top"))
    if (not obs.tickets_cur or len(counter) != 1 or not credible(counter[0])
            or compact(counter[0]["text"]) != f"{obs.tickets_cur}/{obs.tickets_max}"):
        raise Halt("challenge_ticket_unverified")
    points = []
    for base_x in (252, 655, 1058):
        area = _roi(sample.frame, (base_x - 145, 510, 290, 52), "center", "center")
        pt = _pt(sample.frame, (base_x, 536), "center", "center")
        hits = _rows(sample, area)
        if (not hits or not all(credible(r) for r in hits)
                or merged(sorted(hits, key=lambda r: center(r, frame=sample.frame)[0])) != "挑战1"
                or not race_button_lit(sample.frame, pt, start=True)
                or has_blue_token_pixels(sample.frame, area)[0]):
            raise Halt("challenge_cost_unverified")
        points.append(pt)
    if target not in points:
        raise Halt("challenge_index_unverified")
    return target


def _refresh_options(policy, memory):
    return dict(allow_coin_refresh=policy.allow_coin_refresh,
                max_coin_cost=policy.max_coin_refresh_cost,
                daily_coin_refresh_limit=policy.daily_coin_refresh_limit,
                used_coin_refreshes_today=memory.attack_refreshes if policy.refresh_per_attack else memory.coin_refreshes_used_today)


def _same_price(memory, expected, actual):
    if actual.status is SpendDecisionStatus.BLOCKED_BLUE_TOKEN:
        memory.blue_token_refresh_blocked = True
    if not actual.allowed:
        raise Halt(actual.reason)
    if actual.status is not expected.status or actual.detected_cost != expected.detected_cost:
        raise Halt("refresh_price_changed")


def refresh_label(rows, frame):
    """Only decode an OCR @ as coins with the observed black credit glyph."""
    text = " ".join(r["text"] for r in rows)
    match = re.fullmatch(r"立即刷新[:：][@C©Q]?([1-9][0-9]{4,5})", compact(text))
    canvas, layout = try_to_height_720p(frame)
    if not match or canvas is None or layout is None:
        return text
    import cv2
    import numpy as np
    # 22x22 binary mask for the small C before the digits, not a digit OCR.
    bits = (0,8190,32766,131070,262142,258558,508030,491646,1023998,999422,999422,
            999422,999422,1023996,491644,508028,262136,131056,65504,16256,0,0)
    icon = np.array([[int(c) for c in f"{v:022b}"] for v in bits], dtype=np.uint8)
    cx, cy, cw, ch = layout.roi_xywh_to_canvas((1050, 126, 60, 32), "right", v_anchor="top")
    crop = canvas[cy:cy+ch, cx:cx+cw]
    if crop.shape[0] < 22 or crop.shape[1] < 22 or np.max(np.ptp(crop, axis=2)) > 60:
        return text
    binary = (cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) < 135).astype(np.uint8)
    if cv2.matchTemplate(binary, icon, cv2.TM_CCOEFF_NORMED).max() < .91:
        return text
    return "立即刷新" + match[1] + "金币"


def _refresh_confidence(io, sample, rows, text, expected):
    if all(map(credible, rows)):
        return True
    if (io is None or len(rows) != 2 or not credible(rows[0])
            or expected.status is not SpendDecisionStatus.SAFE_COINS
            or text != f"立即刷新{expected.detected_cost}金币"
            or not re.fullmatch(r"[@C©Q][1-9]\d{4,5}", compact(rows[1]["text"]))):
        return False
    # Isolate the digits from the coin icon. The original icon template,
    # full label, two enlarged reads and both frames must all agree.
    import cv2
    dx_right = int(round(layout_of_frame(sample.frame).x_to_canvas(0, "right")))
    x, y, w, h = rows[1]["box"]
    if not (1050 + dx_right <= x <= 1080 + dx_right and 124 <= y <= 135 and 1165 + dx_right <= x+w <= 1195 + dx_right):
        return False
    for scale in (3, 4):
        io.check()
        patch = cv2.resize(sample.frame[121:161, x+25:x+w+7], None, fx=scale, fy=scale,
                           interpolation=cv2.INTER_CUBIC)
        result = io.ocr_fn(io.context, patch, (0, 0, patch.shape[1], patch.shape[0]))
        if len(result) != 1 or not credible(result[0]) or compact(result[0]["text"]) != str(expected.detected_cost):
            return False
    return True


def _button(sample, policy, memory, expected, io=None):
    btn_roi = _roi(sample.frame, REFRESH["refresh_btn"], "right", "top")
    rows = _rows(sample, btn_roi)
    text = refresh_label(rows, sample.frame)
    verdict = inspect_gauntlet_refresh_button(text, frame=sample.frame, **_refresh_options(policy, memory))
    _same_price(memory, expected, verdict)
    require_clear(sample)
    labels = [r for r in rows if re.search("刷新|REFRESH", compact(r["text"]))]
    expected_pt = _pt(sample.frame, (1078, 142), "right", "top")
    if (len(labels) != 1 or _pending_prompt(sample.words)
            or not _refresh_confidence(io, sample, rows, text, expected)
            or not nearby(center(labels[0], frame=sample.frame), expected_pt, margin=135)):
        raise Halt("refresh_button_unverified")
    if expected.status is SpendDecisionStatus.SAFE_COINS:
        # A large number alone is advisory. Do not even open a paid dialog
        # unless the currency is positive, the balance sufficient and the cost exact.
        if not re.search("金币|COINS|CREDITS", compact(text)):
            raise Halt("refresh_currency_unverified")
        if sample.coins is None or sample.coins < expected.detected_cost:
            raise Halt("refresh_coin_balance_unverified")
    return center(labels[0], frame=sample.frame)


def _confirmation(sample, policy, memory, expected):
    modal_roi = _roi(sample.frame, REFRESH["confirm_modal"], "center", "center")
    ok_roi = _roi(sample.frame, REFRESH["confirm_ok"], "center", "center")
    rows = _rows(sample, modal_roi)
    controls = [r for r in rows if (compact(r["text"]) in {"确定", "确认", "OK", "CONFIRM"}
                                   and inside(center(r, frame=sample.frame), ok_roi))]
    body = " ".join(r["text"] for r in rows if r not in controls)
    verdict = inspect_gauntlet_refresh_confirm_modal(
        body, frame=sample.frame, **_refresh_options(policy, memory))
    _same_price(memory, expected, verdict)
    if (len(controls) != 1 or not all(map(credible, rows))
            or not all(r in controls or center(r, frame=sample.frame)[1] < ok_roi[1] for r in rows)):
        raise Halt("refresh_confirmation_unverified")
    # Only the already validated, exact coin-refresh sentence is special.
    # A purchase modal, interruption or second offer elsewhere still vetoes input.
    other = [r for r in sample.words if r not in rows]
    require_clear(sample, words=other, allow_close_x=False)
    if _pending_prompt(other):
        raise Halt("refresh_confirmation_conflict")
    label = controls[0]
    point = center(label, frame=sample.frame)
    x, y = point
    patch = sample.frame[y - 15:y + 15, x - 45:x + 45]
    if (patch[:, :, 1] >= 170).mean() < .45:
        raise Halt("refresh_confirmation_inactive")
    return point, compact(body), compact(label["text"])


def _split_player_label(io, sample, x, labels, *, dy=0):
    """Reproduce a spaced name twice inside one plaque. It still counts as one opponent."""
    import cv2
    from .screen_risk import risk_words

    def read_line(rows, scale, offset, *, frame=None):
        if (not 1 <= len(rows) <= 2 or risk_words(rows) or _pending_prompt(rows)
                or any(not center(r, frame=frame) or not .95 <= r.get("confidence", 0) <= 1
                       or not compact(r.get("text")) for r in rows)):
            return None
        ordered = sorted(rows, key=lambda r: center(r, frame=frame)[0])
        ends = []
        for r in ordered:
            left, top, width, height = (v/scale for v in r["box"])
            left += offset[0]
            top += offset[1]
            if (not 0 <= left < left+width <= 248 or not 19 <= height <= 37
                    or abs(top+height/2-25) > 5 or (ends and not 0 <= left-ends[-1] <= 50)):
                return None
            ends.extend((left, left+width))
        # Anchor the original to its column. The two enlarged reads must
        # reproduce both outer edges even when OCR merges the pieces.
        if scale == 1 and abs((ends[0]+ends[-1])/2-124) > 14:
            return None
        return merged(ordered), ends[0], ends[-1]

    if len(labels) != 2:
        return None
    original = read_line(labels, 1, (124 - x, -(320 + dy)), frame=sample.frame)
    if not original or not any(c.isalpha() for c in original[0]):
        return None
    for scale in (2, 3):
        io.check()
        image = cv2.resize(sample.frame[320+dy:365+dy, x-124:x+124], None, fx=scale, fy=scale,
                           interpolation=cv2.INTER_CUBIC)
        rows = io.ocr_fn(io.context, image, (0, 0, image.shape[1], image.shape[0]))
        io.check()
        seen = read_line(rows, scale, (0, 0), frame=image)
        if (not seen or seen[0] != original[0] or abs(seen[1]-original[1]) > 5
                or abs(seen[2]-original[2]) > 5):
            return None
    return original[0]


def _new_board(before, after, io=None):
    # The displayed price can remain at its cap. Require positive evidence
    # from independent player labels, never an animation or timer alone.
    def names(s, zoom=False):
        layout = layout_of_frame(s.frame)
        dx = int(round(layout.x_to_canvas(0, "center")))
        dy = int(round(layout.y_to_canvas(0, "center")))
        out = {}
        for base_x in (192, 597, 1001):
            x = base_x + dx
            labels = _rows(s, (x - 124, 324 + dy, 248, 42))
            if len(labels) != 1:
                if zoom and (name := _split_player_label(io, s, x, labels, dy=dy)):
                    out[base_x] = name
                continue
            label = labels[0]
            text = compact(label["text"])
            if credible(label):
                out[base_x] = text
            elif (zoom and .75 <= label.get("confidence", 0) < .90
                  and nearby(center(label, frame=s.frame), (x, 345 + dy), 12)):
                # Never change the name. Require two enlarged reads of
                # the same plaque to reproduce the whole original label.
                import cv2
                for factor in (3, 4):
                    io.check()
                    image = cv2.resize(s.frame[320+dy:365+dy, x-124:x+124], None, fx=factor, fy=factor,
                                       interpolation=cv2.INTER_CUBIC)
                    rows = io.ocr_fn(io.context, image, (0, 0, image.shape[1], image.shape[0]))
                    io.check()
                    if (len(rows) != 1 or not credible(rows[0]) or compact(rows[0]["text"]) != text
                            or not center(rows[0], frame=image)
                            or not nearby(tuple(n/factor for n in center(rows[0], frame=image)),
                                          (124, 25), 12)):
                        break
                else:
                    out[base_x] = text
        return out
    a, b = names(before), names(after)
    if io is not None and len(a.keys() & b.keys()) < 2:
        a, b = names(before, True), names(after, True)
    return sum(a[x] != b[x] for x in a.keys() & b.keys()) >= 2


def refresh_opponents(io, sample, obs, decision, policy, memory, classify):
    """One attempt. Never dismiss a failed, unknown or changed price dialog."""
    expected = decision.currency_verdict
    if not expected or not expected.allowed or expected.status not in (
            SpendDecisionStatus.SAFE_COINS, SpendDecisionStatus.SAFE_FREE):
        raise Halt("refresh_decision_unverified")
    io.stage = "refresh_button"
    if sample.blue is None:
        raise Halt("refresh_blue_baseline_missing")
    first = _button(sample, policy, memory, expected, io)
    io.wait(.2)
    again = io.read("refresh_button_recheck")
    point = _button(again, policy, memory, expected, io)
    current_page = classify(again)
    if (current_page.screen is not obs.screen or not nearby(first, point)
            or current_page.tickets_cur != obs.tickets_cur or current_page.gloves_cur != obs.gloves_cur
            or again.blue != sample.blue or again.coins != sample.coins):
        raise Halt("refresh_button_changed")
    budget = getattr(io, "budget", None)
    if budget and expected.status is SpendDecisionStatus.SAFE_COINS:
        if policy.refresh_per_attack:
            if not obs.tickets_cur or obs.gloves_cur is None or obs.gloves_cur >= 19:
                raise Halt("refresh_progress_unverified")
            reservation = budget.reserve_refresh(memory.refresh_day, obs.gloves_cur, memory.attack_refreshes,
                                                 expected.detected_cost, again)
        else:
            reservation = budget.reserve("coin", expected.detected_cost, again)
    io.tap(point, "refresh_click_failed")
    io.wait(.9)
    paid = expected.status is SpendDecisionStatus.SAFE_COINS
    if paid:
        previous = None
        for index in range(2):
            modal = io.read(f"refresh_confirmation_{index + 1}")
            # A direct debit can animate the coin counter over the new board.
            # Once a new board is visible, only a receipt may follow. Never
            # interpret player numbers as a modal price or send another tap.
            if (index == 0 and modal.coins is None and modal.blue == sample.blue
                    and not _pending_prompt(modal.words) and _new_board(again, modal, io)
                    and (page := classify(modal)).screen is obs.screen):
                require_clear(modal)
                if (page.tickets_cur != obs.tickets_cur or page.gloves_cur != obs.gloves_cur
                        or not page.refresh_button_text):
                    raise Halt("refresh_direct_receipt_unverified")
                io.wait(.4)
                modal = io.read("refresh_balance_recheck")
                require_clear(modal)
                if (modal.coins != sample.coins - expected.detected_cost
                        or not _new_board(again, modal, io)):
                    raise Halt("refresh_debit_unverified")
            # CN builds can debit immediately. Never give a second tap to a
            # changed balance, even if a stale confirmation is still visible.
            if index == 0 and modal.coins == sample.coins - expected.detected_cost:
                require_clear(modal)
                page = classify(modal)
                if (modal.blue != sample.blue or page.screen is not obs.screen
                        or page.tickets_cur != obs.tickets_cur or _pending_prompt(modal.words)
                        or page.gloves_cur != obs.gloves_cur or not page.refresh_button_text
                        or (page.refresh_button_text == obs.refresh_button_text
                            and not _new_board(again, modal, io))):
                    raise Halt("refresh_direct_receipt_unverified")
                break
            current = _confirmation(modal, policy, memory, expected)
            if modal.blue != sample.blue or modal.coins != sample.coins:
                raise Halt("refresh_confirmation_balance_unverified")
            if previous and (not nearby(previous[0], current[0]) or previous[1:] != current[1:]):
                raise Halt("refresh_confirmation_changed")
            previous = current
            if index == 0:
                io.wait(.2)
        else:
            io.tap(current[0], "refresh_confirm_click_failed")
            io.wait(.8)
    # Only record a transaction on return to the opponents page. A free
    # refresh never needs a secondary click, including on an unexpected prompt.
    after = io.read("refresh_return")
    require_clear(after)
    returned = classify(after)
    if (returned.screen is not obs.screen or _pending_prompt(after.words)
            or returned.tickets_cur != obs.tickets_cur or returned.gloves_cur != obs.gloves_cur
            or not returned.refresh_button_text or after.blue != sample.blue):
        raise Halt("refresh_return_unverified")
    if paid:
        if after.coins != sample.coins - expected.detected_cost:
            raise Halt("refresh_debit_unverified")
        if budget:
            budget.verify(reservation, after)
        if policy.refresh_per_attack:
            memory.attack_refreshes += 1
        memory.coin_refreshes_used_today += 1
    elif returned.refresh_button_text == obs.refresh_button_text or after.coins != sample.coins:
        raise Halt("free_refresh_unverified")
    if hasattr(memory, "previous_opponents"):
        memory.previous_opponents.update(o.ranks for o in memory.inspected_opponents.values())
    memory.reset_opponent_scan()


_CHEST_LABELS = {"领取": False, "可领取": False, "CLAIM": False,
                 "已领取": True, "已领": True, "CLAIMED": True}


def _chest_control(sample, target):
    x, y = target
    roi = (x - 39, y - 34, 78, 68)
    rows = _rows(sample, roi)
    labels = [r for r in rows if compact(r["text"]) in _CHEST_LABELS]
    if (len(labels) != 1 or not credible(labels[0]) or _pending_prompt(sample.words)
            or has_blue_token_pixels(sample.frame, roi)[0]):
        raise Halt("chest_control_unverified")
    return center(labels[0], frame=sample.frame), _CHEST_LABELS[compact(labels[0]["text"])]


def claim_chest(io, sample, obs, decision, memory, classify):
    """Stable target tier, at most one tap, then two same-tier collected labels."""
    tier = decision.metadata["tier"]
    io.stage = "chest_button"
    if not decision.target or not obs.gloves_cur or obs.gloves_cur < tier:
        raise Halt("chest_tier_unverified")
    require_clear(sample)
    first, collected = _chest_control(sample, decision.target)
    io.wait(.2)
    second = io.read("chest_recheck")
    require_clear(second)
    fresh = classify(second)
    point, already = _chest_control(second, decision.target)
    if (fresh.screen is not obs.screen or fresh.gloves_cur != obs.gloves_cur
            or collected != already or not nearby(first, point)):
        raise Halt("chest_control_changed")
    if not already:
        io.tap(point, "chest_click_failed")
        io.wait(.9)
        for index in range(2):
            current = io.read(f"chest_return_{index + 1}")
            require_clear(current)
            receipt = classify(current)
            _, claimed = _chest_control(current, decision.target)
            if (not claimed or receipt.screen is not obs.screen
                    or receipt.gloves_cur != obs.gloves_cur):
                raise Halt("chest_claim_unverified")
            if not index:
                io.wait(.2)
    io.check()
    memory.claimed_chest_tiers.add(tier)
    return "already_claimed" if already else "claim_verified"


def handle_guide(io, sample, *, kind=CommonPopupKind.GAMEPLAY_MECHANIC_TIP):
    """Acknowledge a verified duel tutorial or completed reward reminder."""
    from .common_popups import classify_common_popup, guide_controls, is_checkbox_guide, stable_guide_controls

    def read(current):
        text = merged(current.words)
        popup = None
        if kind in (CommonPopupKind.ALL_REWARDS_COMPLETED, CommonPopupKind.GAUNTLET_WELCOME_GUIDE,
                    CommonPopupKind.WELCOME_CLUB):
            popup = classify_common_popup(current.words, frame=current.frame, inspect_loading_overlay=True)
        reject_risk(current, popup=popup)
        if kind != CommonPopupKind.GAMEPLAY_MECHANIC_TIP:
            if not is_checkbox_guide(popup) or popup.kind != kind:
                raise Halt("guide_changed")
        if kind == CommonPopupKind.ALL_REWARDS_COMPLETED:
            # The past tense in the heading must not authorize any Claim action.
            text, count = re.subn("全部奖励已(?:领取|完成)|ALLREWARDS(?:CLAIMED|COMPLETED)", "", text)
            if count != 1:
                raise Halt("guide_content_unverified")
        elif kind == CommonPopupKind.GAUNTLET_WELCOME_GUIDE:
            if not re.search("欢迎来到(?:擂台|对决)(?:赛)?|WELCOMETO(?:THE)?GAUNTLET", text):
                raise Halt("guide_content_unverified")
        elif kind == CommonPopupKind.WELCOME_CLUB:
            if not re.search("欢迎加入俱乐部|WELCOMETO(?:THE)?CLUB", text):
                raise Halt("guide_content_unverified")
        elif kind != CommonPopupKind.GAMEPLAY_MECHANIC_TIP or not re.search(
                "资格赛说明|资格赛规则|对决说明|擂台规则|防御说明|挑战说明|玩法介绍", text):
            raise Halt("guide_content_unverified")
        if re.search("升级|解锁|提升|重开|重新开始|取消|是否|金币|兑换|刷新|提交|领取|购买|CLAIM", text):
            raise Halt("guide_content_unverified")
        controls = guide_controls(kind, current.frame, current.words)
        if not controls or (kind == CommonPopupKind.GAMEPLAY_MECHANIC_TIP
                            and controls[3] not in ("继续", "下一步", "确定", "确认", "知道了")):
            raise Halt("guide_controls_unverified")
        return controls

    def resample():
        io.wait(.2)
        return read(io.read("guide_recheck"))

    stable = stable_guide_controls(read(sample), resample(), resample)
    if not stable:
        raise Halt("guide_changed")
    box, checked, point, label = stable
    if not checked:
        io.tap(box, "guide_checkbox_failed")
        for _ in range(3):
            io.wait(.4)
            fresh = read(io.read("guide_checked"))
            if fresh[3] != label or not nearby(box, fresh[0]) or not nearby(point, fresh[2]):
                raise Halt("guide_check_unverified")
            if fresh[1]:
                point = fresh[2]
                break
        else:
            raise Halt("guide_check_unverified")
    io.tap(point, "guide_confirm_failed")
    io.wait(.8)
    return io.read("guide_return")


def same_opponent_cards(a,b):
    # Scrolling captions affect MEA coverage without changing the five cars.
    return bool(a and b and len(a.ranks)==5 and a.ranks==b.ranks and a.grades==b.grades)


def recheck_profile_art(io, sample, page, classify):
    """Wait through a blue glint on a profile. A blocked frame never authorizes a tap."""
    from .gauntlet_daily_fsm import card_profile, GauntletScreenState
    from .screen_risk import clean_pair, review_wallet, risk_words

    def glint(popup):
        if not popup or popup.kind is not CommonPopupKind.FORBIDDEN_PURCHASE:
            return False
        verdict = popup.currency_verdict
        if (popup.reason != "forbidden_purchase_close_x" or not verdict
                or verdict.status is not SpendDecisionStatus.BLOCKED_BLUE_TOKEN
                or verdict.detected_cost is not None):
            return False
        proof = verdict.evidence
        return (proof.get("right_blue_token_hit") and 0 < proof.get("right_blue_token_px", 0) <= 18
                and not any(proof.get(k) for k in ("visual_hit", "matched_keywords",
                                                  "has_currency_symbol", "right_looks_like_price")))

    def identity(current):
        text = merged(current.words)
        close_pt = _pt(current.frame, (1159, 153), "center", "center")
        if ("对手信息" not in text or "用户ID" not in text or _pending_prompt(current.words)
                or risk_words(current.words) or re.search("价格|挑战失败|挑战获胜|领取|兑换|购买|充值|补充", text)
                or not nearby(find_modal_pink_close_x(current.frame), close_pt, 12)):
            return None
        return card_profile(current.words, current.frame, current.words)

    if not glint(page.popup):
        return sample, page
    original = identity(sample)
    if not original:
        return sample, page
    reject_risk(sample)
    io.evidence("profile_recheck", page.reason)
    unchanged = review_wallet(sample.blue, sample.coins)
    def probe(delay):
        io.wait(delay)
        fresh = io.read("profile_static")
        current = classify(fresh)
        if not unchanged(fresh.blue, fresh.coins) or not same_opponent_cards(original, identity(fresh)):
            raise Halt("modal_close_changed")
        if glint(current.popup):
            reject_risk(fresh)
            return None
        reject_risk(fresh, popup=current.popup)
        if (current.popup or current.screen is not GauntletScreenState.OPPONENT_INFO_MODAL
                or not same_opponent_cards(original, current.opponent_profile)):
            raise Halt("modal_close_changed")
        return fresh, current

    confirmed = clean_pair(probe, interval=.35)
    if confirmed is None:
        raise Halt("popup:forbidden_purchase")
    return confirmed


def close_verified_modal(io, sample, obs, classify):
    """Only a known non-spending close-X or the inspected opponent's profile."""
    popup = obs.popup
    if popup and (popup.category is not PopupCategory.PROMO_GUIDE
                  or popup.action is not PopupActionKind.CLICK_CLOSE_X
                  or popup.kind is CommonPopupKind.GENERIC_MODAL_CLOSE_X):
        raise Halt("unsupported_popup:" + popup.kind.value)
    first = find_modal_pink_close_x(sample.frame)
    close_roi = _roi(sample.frame, (1050, 75, 190, 200), "center", "center")
    if (not first or (popup and not nearby(first, popup.target))
            or not popup and not inside(first, close_roi)):
        raise Halt("modal_close_unverified")
    io.wait(.2)
    fresh = io.read("close_recheck")
    current = classify(fresh)
    if not popup and obs.opponent_profile:
        fresh, current = recheck_profile_art(io, fresh, current, classify)
    reject_risk(fresh, popup=current.popup)
    point = find_modal_pink_close_x(fresh.frame)
    if not popup and obs.opponent_profile and getattr(io, "budget", None):
        for _ in range(3):
            if (current.screen != obs.screen or current.popup or not nearby(first, point)
                    or _pending_prompt(fresh.words) or current.opponent_profile is not None):
                break
            # Never close from the weak reading. Wait for the full original
            # five ratings and grades to reappear at the same close button.
            io.wait(.35)
            fresh = io.read("profile_close_retry")
            current = classify(fresh)
            fresh, current = recheck_profile_art(io, fresh, current, classify)
            reject_risk(fresh, popup=current.popup)
            point = find_modal_pink_close_x(fresh.frame)
    if (current.screen is not obs.screen or not nearby(first, point)
            or _pending_prompt(fresh.words)
            or popup and (not current.popup or current.popup.kind is not popup.kind
                          or current.popup.action is not popup.action or not nearby(point, current.popup.target))
            or not popup and not same_opponent_cards(current.opponent_profile, obs.opponent_profile)):
        raise Halt("modal_close_changed")
    io.tap(point, "modal_close_click_failed")
    io.wait(.6)
    after = io.read("close_return")
    if not popup and getattr(io, "budget", None):
        for _ in range(5):
            pending = classify(after)
            if pending.screen is not obs.screen:
                break
            reject_risk(after, popup=pending.popup)
            if _pending_prompt(after.words) or not same_opponent_cards(pending.opponent_profile, obs.opponent_profile):
                raise Halt("profile_changed_during_close")
            io.wait(.65)
            after = io.read("close_return")
    require_clear(after)
    returned = classify(after)
    if (returned.screen is obs.screen or returned.screen.value == "unknown"
            or not popup and returned.screen.value != "challenge_opponents"):
        raise Halt("modal_close_return_unverified")
    return after
