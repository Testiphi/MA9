"""Local evidence for the weekend qualifier. This module never sends input."""
from __future__ import annotations

from dataclasses import replace
import re

from .currency_guard import has_blue_token_pixels
from .gauntlet_controls import center, credible, inside, race_button_lit
from .gauntlet_daily_fsm import GauntletScreenState as Screen
from .gauntlet_drive_resume import qualifier_board
from .gauntlet_guard import Halt, compact, merged, require_clear
from .gauntlet_mobile_qualifier import qualification_scoreboard
from .screen_risk import PRICE_OR_CONFIRMATION
from .viewport import layout_of_frame


def _roi(sample, box, anchor="center", vertical="center"):
    return layout_of_frame(sample.frame).roi_xywh_to_canvas(box, anchor, v_anchor=vertical)


def _one(sample, text, area, *, isolated=False):
    found = [row for row in sample.words if compact(row.get("text")) == text]
    if len(found) == 1 and credible(found[0]):
        point = center(found[0], frame=sample.frame)
        if inside(point, area) and not (isolated and any(
                row is not found[0] and compact(row.get("text")) and inside(center(row, frame=sample.frame), area)
                for row in sample.words)):
            return point
    raise Halt("未能确认擂台页面上的唯一控件")


def _white_button(sample, point, area):
    x, y = point
    patch = sample.frame[y-20:y+20, x-95:x+95]
    return (patch.shape == (40, 190, 3) and (patch.min(axis=2) > 214).mean() >= .62
            and not has_blue_token_pixels(sample.frame, area)[0])


def defense_scoreboard(sample):
    """The left retry quote may coexist with five scores. It is never an authorized target."""
    require_clear(sample)
    text = merged(sample.words)
    if PRICE_OR_CONFIRMATION.search(text) or re.search("重开|重试|继续比赛|刷新|提交时间|重新挑战|RESTART", text):
        raise Halt("资格赛结果页存在其他操作提示")
    finish_area = _roi(sample, (935, 600, 310, 108), "right", "bottom")
    finish = _one(sample, "完成资格赛", finish_area, isolated=True)
    if (not race_button_lit(sample.frame, finish, start=False)
            or has_blue_token_pixels(sample.frame, finish_area)[0]):
        raise Halt("资格赛结果页未稳定")
    if "重新开始" not in text:
        return qualification_scoreboard(sample)
    left = _roi(sample, (45, 610, 300, 105), "left", "bottom")
    labels = [r for r in sample.words if compact(r.get("text")) and inside(center(r, frame=sample.frame), left)]
    labels.sort(key=lambda r: center(r, frame=sample.frame)[0])
    if [compact(r["text"]) for r in labels] not in (["重新开始1"], ["重新开始"], ["重新开始", "1"]):
        raise Halt("资格赛重开提示位置异常")
    point = _one(sample, compact(labels[0]["text"]), left)
    if len(labels) == 2 and abs(point[1] - center(labels[1], frame=sample.frame)[1]) > 20:
        raise Halt("资格赛重开提示位置异常")
    if (not _white_button(sample, point, left) or text.count("重新开始") != 1
            or finish[0] - point[0] < sample.frame.shape[1] * .5):
        raise Halt("资格赛重开提示位置异常")
    rows = [r for r in sample.words if r not in labels]
    return qualification_scoreboard(replace(sample, words=rows))


def menu_safe(sample):
    require_clear(sample)
    text = merged(sample.words)
    if PRICE_OR_CONFIRMATION.search(text) or re.search(
            "重开|重新开始|重试|失利|未完赛|未完成|放弃|退出|重置进度|立即刷新|提交时间|提升1|RESTART|DNF|"
            "并行存取|切换账号|切换帐号|更换账号|登出", text):
        raise Halt("当前擂台存在未确认的操作，请先在游戏内核对")


def multiplayer_tab(sample):
    """Navigate only from the observed home tabs, never back out of an unknown match."""
    from .engine.common_pages import home
    from .engine.evidence import Observation

    menu_safe(sample)
    # “挑战限时” and “挑战结束于” are ordinary daily and seasonal home captions.
    if (re.search("资格赛|对决|防御|下一场|车辆选择|更换车辆|完成比赛|TOUCHDRIVE", merged(sample.words))
            or any(compact(row.get("text")) in ("挑战", "挑战1", "挑战对手") for row in sample.words)):
        raise Halt("无法排除已有擂台进度")
    page = home(Observation(1, 0., sample.frame, tuple(sample.words)))
    control = page and page.controls.get("多人")
    if not control or page.facts.get("active_tab") in (None, "home.multiplayer"):
        raise Halt("请从游戏首页、擂台入口或资格赛结果页开始")
    return control.point


def lobby_identity(sample, page):
    menu_safe(sample)
    if (page.screen is not Screen.RANKED_LOBBY or page.popup or page.tickets_max != 5
            or type(page.tickets_cur) is not int or not 0 <= page.tickets_cur <= 5
            or re.search("未取得排名|资格赛|UNRANKED|QUALIFICATION", merged(sample.words))):
        raise Halt("未能确认当前擂台排名")
    defense = _one(sample, "防御", _roi(sample, (610, 565, 365, 155), "right", "bottom"))
    challenge = _one(sample, "挑战", _roi(sample, (940, 565, 340, 155), "right", "bottom"))
    ticket_area = _roi(sample, (640, 60, 600, 110), "right", "top")
    tickets = [row for row in sample.words if re.fullmatch(r"[0-5]/5[+]?", compact(row.get("text")))]
    if (defense[0] >= challenge[0] or len(tickets) != 1
            or compact(tickets[0]["text"])[0] != str(page.tickets_cur)
            or not .80 <= tickets[0].get("confidence", 0) <= 1
            or not inside(center(tickets[0], frame=sample.frame), ticket_area)):
        raise Halt("擂台大厅的操作位置不一致")
    return page.tickets_cur, page.selected_zone


def confirm_intro(sample):
    menu_safe(sample)
    text = merged(sample.words)
    if text.count("资格赛") != 1 or re.search("自动选车|更换车辆|完成资格赛|资格赛结果|防御|挑战|进度", text):
        raise Halt("只能从未取得排名的资格赛入口开始")
    _one(sample, "未取得排名", _roi(sample, (75, 305, 530, 190), "left"))
    _one(sample, "对决", _roi(sample, (80, 70, 530, 190), "left", "top"))


def _blank_clock(frame, slot):
    """Require the --:--.--- print under each map. Missing OCR alone does not prove a fresh series."""
    import cv2
    import numpy as np

    first = slot["slot"] == 1
    boxes = slot.get("boxes")
    if not boxes:
        return False
    x = round(sum(b[0]+b[2]/2 for b in boxes) / len(boxes))
    left, right = slot["cell"]
    if not left < x < right:
        return False
    y = round(layout_of_frame(frame).y_to_canvas(292 if first else 370, "center"))
    radius = min(round((right-left)*.46), 70 if first else 58)
    crop = frame[y-18:y+19, x-radius:x+radius]
    if radius < 28 or crop.shape != (37, radius*2, 3):
        return False
    dots = (crop.min(axis=2) > 165).astype(np.uint8)
    parts = cv2.connectedComponentsWithStats(dots)[2][1:]
    parts = [tuple(int(d) for d in part) for part in parts if part[4] >= 4]
    bars = sorted((x0+w/2, y0+h/2, w) for x0, y0, w, h, _ in parts
                  if 4 <= w <= 14 and 1 <= h <= 5 and w >= 1.8*h)
    if len(bars) != 7 or len(parts) != 10:
        return False
    xs, ys, widths = zip(*bars)
    pitch = (xs[-1]-xs[0])/7.5
    if (not 5 <= pitch <= 15 or max(ys)-min(ys) > 2 or abs(sum(ys)/7-18) > 8
            or max(widths)-min(widths) > 3 or abs((xs[0]+xs[-1])/2-radius) > 12):
        return False
    return all(abs((cx-xs[0])/pitch-expected) < .25
               for cx, expected in zip(xs, (0, 1, 2.65, 3.65, 5.5, 6.5, 7.5)))


def defense_setup(sample, page):
    """Return exact map order and a free auto-pick point only for five positively empty slots."""
    menu_safe(sample)
    layout = page.layout_result or {}
    slots = layout.get("slots") or []
    if (page.screen is not Screen.QUALIFICATION_SETUP or page.popup or layout.get("layout") != "qualifier"
            or layout.get("status") != "complete" or layout.get("diagnostics", {}).get("expanded_slot") != 1
            or [s.get("slot") for s in slots] != [1, 2, 3, 4, 5]):
        raise Halt("未确认资格赛首场和完整五图，未改动阵容")
    _one(sample, "资格赛", _roi(sample, (45, 65, 215, 90), "left", "top"))
    tracks = tuple((s.get("big"), s.get("small")) for s in slots)
    if (len(set(tracks)) != 5 or not all(big and small for big, small in tracks)
            or not all(_blank_clock(sample.frame, s) for s in slots)):
        raise Halt("无法确认五场均未跑，已保留原进度")
    if page.ready_to_start:
        board = qualifier_board(page, sample.words, frame=sample.frame)
        if not board or board["times"] or "选择车辆" in merged(sample.words):
            raise Halt("资格赛已有成绩或阵容不完整")
        _one(sample, "更换车辆", _roi(sample, (425, 444, 350, 110)))
        return tracks, None
    if re.search(r"更换车辆|TOUCHDRIVE|[0-9][:;][0-9]|[0-9][.·][0-9]{3}", merged(sample.words)):
        raise Halt("检测到已配车辆或已有成绩，未改动阵容")
    selects = [r for r in sample.words if compact(r.get("text")) == "选择车辆"
               and inside(center(r, frame=sample.frame), _roi(sample, (0, 465, 1280, 116), "stretch"))]
    points = sorted(center(r, frame=sample.frame) for r in selects if credible(r))
    if len(points) != 5 or len(selects) != 5 or any(
            not slot["cell"][0]+4 < point[0] < slot["cell"][1]-4 for point, slot in zip(points, slots)):
        raise Halt("五个空车位未全部确认，不覆盖原阵容")
    _one(sample, "会选择你性能分最高的五辆车", _roi(sample, (335, 608, 520, 102), "center", "bottom"))
    area = _roi(sample, (42, 605, 300, 110), "left", "bottom")
    auto = _one(sample, "自动选车", area, isolated=True)
    start = _one(sample, "开始", _roi(sample, (956, 606, 314, 110), "right", "bottom"), isolated=True)
    if not _white_button(sample, auto, area) or race_button_lit(sample.frame, start, start=True):
        raise Halt("未确认免费自动选车或开始按钮状态")
    return tracks, auto
