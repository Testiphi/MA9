"""Navigate to a verified MP starting page without treating a prior result as a new race."""
from __future__ import annotations

import time
import re
import json
import hashlib

import cv2
import numpy as np

from . import huawei_overlay as hms
from .common_popups import (CommonPopupKind, PopupActionKind, navigation_wait, classify_common_popup, dismiss_common_popups,
                            hub_reference, same_hub_glint, is_checkbox_guide, DAILY_AD_CHECK, PASS_UNLOCK_CHECK)
from .gauntlet_guard import DailyGuard, Halt, Sample, reject_risk
from .mp_classic_screen import read_mp_lobby_status
from .mp_event_pool import Event, canonical_goal
from .mp_hub import home_neighbor_count, read_hub, upper_entry
from .mp_event_rewards import settlement_button, rating_offer, reward_badge_wait
from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, hub_price_recheck, reminder_conflict, review_delay, risk_words
from .screen_evidence import Evidence, merged, only
from .mp_event_runtime import verify_anchors
from .mp_event_screen import _back_arrow, locate_entry, read_event_lobby, words_in
from .mp_result_screen import ResultObservation, weak_rating_price
from .mp_workflows import milestone_events
from .mp_control import stopping
from .selection_runtime import frame_of, ocr_roi
from .td_hud_reader import is_race_hud_alive
from .track_recognizer import mp_navigation_blocked
from .viewport import action_layout, full_frame_roi, layout_of_frame, snapshot_canvas, template_scales, try_to_height_720p
from .vision import best_template_peak, changed_fraction, control_pixels, stable_control as _stable_control


def _home_point(frame) -> tuple[int, int]:
    return layout_of_frame(frame).point_to_canvas((1250, 30), "right", v_anchor="top")


def _back_point(frame, ref=(40, 30)) -> tuple[int, int]:
    return layout_of_frame(frame).point_to_canvas(ref, "left", v_anchor="top")


def _home_icon(frame, template, *, discovery=False):
    """Verify the house at its top-right anchor. The looser index is read-only."""
    canvas, layout = try_to_height_720p(frame)
    if (canvas is None or getattr(template, "shape", ()) != (46, 47, 3)
            or not cv2.meanStdDev(template)[1].any()):
        return False
    x, y = layout.point_to_canvas((1250, 30), "right", v_anchor="top")
    left = x - (42 if discovery else 30)
    samples = {1.0: template}
    for scale in template_scales(canvas.shape[0], rounded=True)[1:]:
        samples[scale] = cv2.resize(template, (round(47 * scale), round(46 * scale)),
                                    interpolation=cv2.INTER_LINEAR)
    bounds = (left, 0, x + 30, 60)
    peak = best_template_peak(canvas, bounds, template, samples.items(), fixed_centers=True)
    if peak is None:
        return False
    cx, cy = peak.center
    if discovery:
        if peak.score < .90 or not left + 23 <= cx <= x + 6 or abs(cy - y) > 5:
            return False
    elif peak.score < .94 or abs(cx - x) > 2 or abs(cy - y) > 2:
        return False
    l, t, w, h = peak.box
    # Keep the raw spatial match. Only the final colour comparison needs
    # the same measured white as the back arrow and the other tab controls.
    patch = control_pixels(canvas, canvas[t:t+h, l:l+w])
    diff = cv2.absdiff(patch, samples[peak.scale]).mean()
    return bool(diff < (20 if discovery else 14))


def navigation_template(root):
    path = root / "resource/image/navigation/home.png"
    if not path.is_file():
        path = root / "assets/resource/image/navigation/home.png"
    home = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), 1) if path.is_file() else None
    return home if home is not None and home.shape == (46, 47, 3) else None


def _menu_hint(frame, words, home):
    # Only fixed labels are safe to copy to a player-facing log.
    layout = layout_of_frame(frame)
    ev = Evidence.for_frame(words, frame)
    tabs_area = layout.bounds_ltrb_to_canvas((0, 610, 1280, 720), "stretch", v_anchor="bottom")
    title_area = layout.bounds_ltrb_to_canvas((0, 60, 490, 148), "left", v_anchor="top")
    cont_area = layout.bounds_ltrb_to_canvas((930, 600, 1264, 704), "right", v_anchor="bottom")
    tabs = {t for t, _, _ in words_in(ev, tabs_area, .8)}
    title = {t for t, _, _ in words_in(ev, title_area, .75)}
    if tabs & {"多人", "多人游戏"} and len(tabs & {"每日","赛事","俱乐部","单人","通行证"}) >= 2:
        page = "游戏主页"
    elif "练习" in title or "你的最佳用时" in merged(words):
        page = "练习选图页"
    else:
        page = next((t for t in ("每日车辆战利品","每日赛事","车库","擂台","对决","车辆详情","车辆选择","挑战日志")
                     if t in title), "未知页面")
    controls = [label for label, found in (
        ("左上返回", _back_arrow(frame)), ("右上主页", _home_icon(frame, home)),
        ("右下继续", any(t == "继续" for t, _, _ in words_in(ev, cont_area, .8)))
    ) if found]
    if page == "游戏主页" and not controls:
        return page + "（已识别底部导航）"
    return page + "（" + ("、".join(controls) or "未识别到导航按钮") + "）"


def _home_symbol_recheck(frame, words, *, waking=False):
    from .screen_risk import weak_receipt_symbol
    layout = layout_of_frame(frame)
    ev = Evidence.for_frame(words, frame)
    tab_pad = 45 if layout.is_ultrawide else 0
    single_area = layout.bounds_ltrb_to_canvas((0, 465, 1280, 580), "stretch", v_anchor="center")
    mp_club_area = layout.bounds_ltrb_to_canvas((660 - tab_pad, 610, 1160 + tab_pad, 720), "center", v_anchor="bottom")
    tabs_area = layout.bounds_ltrb_to_canvas((0, 610, 1280, 720), "stretch", v_anchor="bottom")
    single_tab = (
        {"练习", "生涯"} <= {t for t, _, _ in words_in(ev, single_area, .85)}
        and {"多人", "俱乐部"} <= {t for t, _, _ in words_in(ev, mp_club_area, .8)}
    )
    tabs = {t for t, _, _ in words_in(ev, tabs_area, .8)}
    other_home_tab = (
        not waking
        and bool(tabs & {"多人", "多人游戏"})
        and len(tabs & {"每日", "赛事", "俱乐部", "单人", "单人模式", "通行证", "赛季"}) >= 2
    )
    full_bar = home_neighbor_count(tabs) == 5
    if not ((single_tab or other_home_tab or full_bar) and weak_receipt_symbol(frame, words)):
        return None
    if full_bar:
        # Carousel artwork can cross-fade while the MP label is obscured.
        # Verify the other five tabs and both balances. An isolated symbol
        # on the artwork can only suspend input and discard this frame.
        from .mp_stats import parse_top_bar_currencies
        poster = layout.bounds_ltrb_to_canvas((80, 130, 775, 560), "left", v_anchor="center")
        if (any(t in ("¥", "￥", "€", "$", "£") for t, _, _ in words_in(ev, poster, 0))
                and None not in parse_top_bar_currencies(words, frame=frame).values()):
            return "recheck_price"
    if not (single_tab or other_home_tab):
        return None
    if waking and single_tab:
        stars_area = layout.bounds_ltrb_to_canvas((150, 78, 365, 124), "left", v_anchor="top")
        stars = [t for t, _, _ in words_in(ev, stars_area, 0)]
        if stars.count("★") >= 2 and any(t in ("¥", "￥") for t in stars):
            return "recheck_star"
    wallet_area = layout.bounds_ltrb_to_canvas((480, 8, 850, 48), "right", v_anchor="top")
    bal_xs = tuple(layout.x_to_canvas(u, "right") for u in (497, 650, 826))
    for t, x, y in words_in(ev, wallet_area, 0):
        if t in ("¥", "￥", "€", "$", "£") and abs(y - 28) <= 6 and min(abs(x - u) for u in bal_xs) <= 7:
            return "recheck_wallet"
    return None


def _n74_stage_claim(frame, words, home, target):
    # A chapter tile's yellow Claim button can resemble a race settlement.
    # The only navigation target here is the independently matched Home icon.
    layout = layout_of_frame(frame)
    ev = Evidence.for_frame(words, frame)
    x, y = target
    cl, ct, cr, cb = layout.bounds_ltrb_to_canvas((915, 577, 1240, 633), "center", v_anchor="center")
    if not (cl <= x <= cr and ct <= y <= cb and _home_icon(frame, home) and _back_arrow(frame)):
        return False
    hdr_area = layout.bounds_ltrb_to_canvas((173, 66, 463, 151), "left", v_anchor="top")
    chap_area = layout.bounds_ltrb_to_canvas((70, 205, 249, 624), "left", v_anchor="center")
    sy0 = int(round(layout.y_to_canvas(205, "center")))
    sy1 = int(round(layout.y_to_canvas(266, "center")))
    header = {t.replace("0", "O") for t, _, _ in words_in(ev, hdr_area, .75)}
    chapters = {t for t, _, _ in words_in(ev, chap_area, .76)}
    return ({"HYUNDAI", "NVISION74"} <= header
            and {"章节1", "章节2", "章节3", "章节4"} <= chapters
            and any(re.fullmatch(r"阶段(?:[1-9]|1[0-9]|20)", t)
                    for t, _, _ in words_in(ev, (x-100, sy0, x+100, sy1), .75))
            and any(t == "领取" for t, _, _ in words_in(ev, (x-40, y-22, x+40, y+22), .86))
            and not re.search("确定|确认|取消|是否|放弃|恭喜|比赛结果|广告|售价|燃油|试驾|支付|礼包|CONFIRM|CANCEL", merged(words)))


def _season_pack_close(frame, words, popup):
    """Only the live X of a verified Special Event drop table can close it."""
    if (not popup or popup.kind != CommonPopupKind.GENERIC_MODAL_CLOSE_X
            or popup.action != PopupActionKind.CLICK_CLOSE_X or not popup.target):
        return
    from .nav_index import control_allowed
    from .popup_vision import find_modal_pink_close_x
    from .screen_risk import store_grid

    ev = Evidence.for_frame(words, frame)
    if (risk_words(words) or PRICE_OR_CONFIRMATION.search(ev.all_text) or store_grid(words, frame=frame)
            or re.search("免费|购买|领取|放弃|刷新|支付|消耗|再开|再抽|跳过|BUY|CLAIM", ev.all_text)
            or not control_allowed(frame, words, popup.target)):
        return
    layout = layout_of_frame(frame)
    for name, bounds in (("特殊赛事包", (85, 138, 225, 196)),
                         ("此包内可能包含的物品", (95, 190, 265, 237)),
                         ("掉落几率", (980, 208, 1140, 265))):
        word = only(w for w in ev.words if w.text == name)
        region = layout.bounds_ltrb_to_canvas(bounds, "center", v_anchor="center")
        if not word or word.score < .90 or not word.inside(region):
            return
    x, y = popup.target
    l, t, r, b = layout.bounds_ltrb_to_canvas((1140, 143, 1218, 202), "center", v_anchor="center")
    if l <= x < r and t <= y < b and find_modal_pink_close_x(frame) == popup.target:
        return popup.target


def _event_unlock_later(frame, words, popup):
    """Only the white defer button on the full-page Special Events unlock."""
    canvas, layout = try_to_height_720p(frame)
    if (not popup or popup.kind != CommonPopupKind.CHECK_IT_LATER_UNLOCK
            or popup.action != PopupActionKind.CLICK_TARGET or canvas is None):
        return
    evidence = Evidence.for_frame(words, canvas)
    if (risk_words(words) or reminder_conflict(evidence) or PRICE_OR_CONFIRMATION.search(evidence.all_text)
            or re.search("不再提示|更新|领取|升星", evidence.all_text)):
        return

    def unique(text, left, top, right, bottom, *, anchor="left", v_anchor="top"):
        bounds = layout.bounds_ltrb_to_canvas((left, top, right, bottom), anchor, v_anchor=v_anchor)
        word = only(w for w in evidence.words if w.text.rstrip("!") == text)
        if word and word.score >= .90 and word.inside(bounds):
            return word.point

    later = unique("稍后查看", 732, 628, 780, 660, anchor="right", v_anchor="bottom")
    if (not later or later != popup.target
            or not unique("带我去", 1050, 628, 1120, 660, anchor="right", v_anchor="bottom")
            or not unique("恭喜", 75, 42, 188, 110, anchor="left", v_anchor="top")
            or not unique("你已解锁", 70, 110, 185, 155, anchor="left", v_anchor="top")
            or not unique("特殊赛事", 110, 161, 265, 226, anchor="left", v_anchor="top")):
        return
    wx, wy, ww, wh = layout.roi_xywh_to_canvas((625, 618, 268, 55), "right", v_anchor="bottom")
    gx, gy, gw, gh = layout.roi_xywh_to_canvas((970, 618, 220, 55), "right", v_anchor="bottom")
    white = canvas[wy:wy + wh, wx:wx + ww]
    green = canvas[gy:gy + gh, gx:gx + gw]
    if (np.mean(white.min(axis=2) > 228) >= .78
            and np.mean((green[:, :, 1] > 210) & (green[:, :, 0] < 145) & (green[:, :, 2] > 105)) >= .60):
        return later


def route(frame, words, goal, home, *, waking=False, skip_unlisted=False):
    goal = canonical_goal(goal)
    layout = layout_of_frame(frame)
    ev = Evidence.for_frame(words, frame)
    home_pt = _home_point(frame)
    back_pt = _back_point(frame, (40, 30))
    back_duel_pt = _back_point(frame, (38, 30))
    tab_pad = 45 if layout.is_ultrawide else 0
    cont_area = layout.bounds_ltrb_to_canvas((930, 600, 1264, 704), "right", v_anchor="bottom")

    if CRITICAL.search(merged(words)):
        raise Halt("请先处理账号或网络提示")
    if mp_navigation_blocked(frame, words) or is_race_hud_alive(frame, bgr=True).alive:
        raise Halt("正在比赛或匹配，请等待结算")
    ad = hms.observe(frame, words)
    if ad:
        return "huawei", ad
    popup = classify_common_popup(words, frame=frame, allow_settlement=True)
    if "现已解锁" in merged(words):
        from .common_popups import pass_toast
        if pass_toast(frame, words):
            return "animation", None
    if (popup and popup.kind == CommonPopupKind.FORBIDDEN_PURCHASE
            and popup.reason == "unverified_spend"):
        clue = _home_symbol_recheck(frame, words, waking=waking)
        if clue:
            return clue, None
    if reward_badge_wait(words, popup, frame=frame) or weak_rating_price(frame, words, popup) is not None:
        return "recheck_price", None
    wait = navigation_wait(frame, words, popup)
    if wait:
        return wait, None
    if not popup and rating_offer(words, frame=frame):
        return "animation", None
    if "点击任意位置跳过" in merged(words):
        from .passive_screen import reward_reveal, reveal_symbol_wait
        if reveal_symbol_wait(frame, words, popup):
            return "recheck_price", None
        if not popup and reward_reveal(frame, words):
            return "animation", "pack_reveal"
    if popup and popup.kind == CommonPopupKind.REWARD_ANIMATION:
        return "animation", None
    if popup and popup.kind == CommonPopupKind.SETTLEMENT_CONTINUE and popup.target:
        if goal == "daily" and _n74_stage_claim(frame, words, home, popup.target):
            reject_risk(Sample(frame, words, None, None), popup=popup)
            return "home", home_pt
        key = settlement_button(frame, words, popup.target)
        obs = ResultObservation.read(words)
        if key == "standings" and not (obs.standings and obs.values.get("race_time")):
            return None
        if key in ("standings", "rewards", "skip_ad", "showcase"):
            return key, popup.target
        # Practice and other menus also have a green Continue. Never press it.
        if (not waking or not (_home_icon(frame, home) or _back_arrow(frame))
                or not any(t == "继续" for t, _, _ in words_in(ev, cont_area, .89))
                or re.search("比赛结果|比赛奖励|你的用时|你的排名|总金币|评级分|结算|观看广告|领取|恭喜", merged(words))):
            return None
        popup = None
    if popup and popup.reason in (DAILY_AD_CHECK, PASS_UNLOCK_CHECK):
        return "dismiss", popup.kind
    if goal == "gauntlet":
        from .gauntlet_controls import winning_dialog
        from .mp_closed import ended_right_card
        if skip_unlisted and not popup and ended_right_card(frame, words):
            return "ready", "right_card_ended"
        if winning_dialog(words):
            # The daily loop verifies the previous series and both time columns.
            return "ready", "winning_finish_dialog"
        sel_title_area = layout.bounds_ltrb_to_canvas((40, 60, 235, 105), "left", v_anchor="top")
        sel_sub_area = layout.bounds_ltrb_to_canvas((40, 100, 600, 140), "left", v_anchor="top")
        sel_auto_area = layout.bounds_ltrb_to_canvas((913, 630, 1180, 710), "right", v_anchor="bottom")
        if (not popup and _back_arrow(frame)
                and any(t == "车辆选择" for t, _, _ in words_in(ev, sel_title_area, .93))
                and any(re.fullmatch(r"为.{3,28}赛道选择车辆", t)
                        for t, _, _ in words_in(ev, sel_sub_area, .90))
                and any(t == "自动选择" for t, _, _ in words_in(ev, sel_auto_area, .93))):
            reject_risk(Sample(frame, words, None, None))
            if re.search("确认|确定|是否|取消|放弃|CONFIRM|CANCEL", merged(words)):
                raise Halt("擂台选车页存在未确认的提示")
            return "back_duel_selection", back_duel_pt
        from .gauntlet_daily_fsm import observe_gauntlet_screen, GauntletScreenState
        page = observe_gauntlet_screen(words, frame=frame)
        if page.screen == GauntletScreenState.OPPONENT_INFO_MODAL:
            reject_risk(Sample(frame, words, None, None), popup=popup)
            if risk_words(words) or PRICE_OR_CONFIRMATION.search(merged(words)) or "立即刷新" in merged(words):
                raise Halt("popup:unverified_spend")
        if page.screen not in (GauntletScreenState.UNKNOWN, GauntletScreenState.POPUP_INTERRUPT):
            return "ready", page.screen.value  # Only the duel FSM owns an existing series.
    if goal == "garage" and not popup:
        from .global_garage_screen import classify_page, PAGE_GARAGE_LIST
        if classify_page(frame)["page"] == PAGE_GARAGE_LIST:
            return "ready", "garage_list"  # Original owned-filter guard must verify independently.
    reject_risk(Sample(frame, words, None, None), popup=popup)
    if popup and popup.kind == CommonPopupKind.CLUB_MILESTONE:
        from .common_popups import club_later
        point = club_later(frame, words, popup)
        return ("club_later", point) if point else ("animation", None)
    if popup and popup.reason == "season_welcome_notice":
        if popup.action == PopupActionKind.CLICK_TARGET and popup.target:
            return "event_unlock_later", popup.target
        return "animation", None
    # Use navigation's three-frame control check. A generic "later" OCR
    # detection or a fallback coordinate alone never grants this action.
    if goal == "main" and (close := _season_pack_close(frame, words, popup)):
        return "season_pack_close", close
    if later := _event_unlock_later(frame, words, popup):
        return "event_unlock_later", later
    if popup and (is_checkbox_guide(popup) or
                  (popup.action == PopupActionKind.CLICK_CLOSE_X
                   and popup.kind != CommonPopupKind.GENERIC_MODAL_CLOSE_X)):
        return "dismiss", popup.kind
    if popup:
        return None

    # Plain menu navigation also needs the shared price veto when the
    # overlay has no recognizable purchase dialog or currency symbol.
    text = merged(words)
    if PRICE_OR_CONFIRMATION.search(text) or re.search("放弃|退出挑战|AREYOUSURE", text):
        raise Halt("未确认的操作提示")
    if re.search("重新开始|自动选车|对手信息|资格赛|本轮挑战|放弃挑战", merged(words)):
        raise Halt("请先处理当前对决进度")
    if waking:
        if _home_icon(frame, home):
            return "home", home_pt
        if _back_arrow(frame):
            return "back_menu", back_pt
    hub = milestone_events(words, frame=frame)
    if skip_unlisted and isinstance(goal, Event) and hub is None and not popup:
        from .mp_hub import world_with_closed_neighbor
        if world_with_closed_neighbor(words, frame):
            return "ready", "event_absent"
    if hub is not None and (goal == "classic" or isinstance(goal, Event)):
        from .mp_closed import closed_cards
        if (None if goal == "classic" else goal) in closed_cards(words, frame=frame):
            return "ready", "event_ended"
        if skip_unlisted and isinstance(goal, Event) and goal not in hub:
            layout_hub = read_hub(words, frame=frame)
            if layout_hub and goal not in layout_hub.centers:
                return "ready", "event_absent"
    mp_tab_area = layout.bounds_ltrb_to_canvas((660 - tab_pad, 605, 908 + tab_pad, 720), "center", v_anchor="bottom")
    daily_tab_area = layout.bounds_ltrb_to_canvas((440 - tab_pad, 605, 680 + tab_pad, 720), "center", v_anchor="bottom")
    if goal == "classic" and upper_entry(words, frame=frame) and any(
            t in ("多人", "多人游戏") for t, _, _ in words_in(ev, mp_tab_area, .85)):
        return "ready", "hub"
    if goal not in ("garage", "daily", "classic") and (
            hub is not None or any(locate_entry(words, e, frame=frame) for e in (Event.TRIAL, Event.WEEKEND))):
        if goal in ("all", "main") and hub is None:
            return None
        if isinstance(goal, Event) and not locate_entry(words, goal, frame=frame):
            return None
        return "ready", "hub"
    classic = read_mp_lobby_status(words, frame=frame).on_intro_screen
    lobby = next((e for e in (Event.TRIAL, Event.WEEKEND) if read_event_lobby(words, frame, e)), None)
    if (goal == "classic" and classic) or (lobby is not None and lobby == goal):
        return "ready", "lobby"
    if goal == "daily" and any(t in ("每日", "赛事", "每日赛事") for t, _, _ in
                                words_in(ev, daily_tab_area, .8)) and any(
            t in ("多人", "多人游戏") for t, _, _ in words_in(ev, mp_tab_area, .85)):
        return "ready", "daily_tab"
    if _home_icon(frame, home):
        return "home", home_pt
    mp_click_area = layout.bounds_ltrb_to_canvas((668 - tab_pad, 608, 908 + tab_pad, 720), "center", v_anchor="bottom")
    all_tabs_area = layout.bounds_ltrb_to_canvas((0, 610, 1280, 720), "stretch", v_anchor="bottom")
    tab = [(x, y) for t, x, y in words_in(ev, mp_click_area, .85)
           if t in ("多人", "多人游戏", "MULTIPLAYER")]
    others = {t for t, _, _ in words_in(ev, all_tabs_area, .8)}
    distinct_home_slots = home_neighbor_count(others)
    if (len(tab) == 1 and len(others & {"每日", "赛事", "通行证", "俱乐部", "单人", "单人模式", "赛季"}) >= 2) or (
        len(tab) == 0 and goal in ("main", "daily") and distinct_home_slots >= 3
    ):
        if goal == "main":
            return "ready", "main_tabs"
        if goal == "daily":
            return "ready", "daily_tab"
        if goal == "garage":
            garage_area = layout.bounds_ltrb_to_canvas((0, 0, 460, 135), "left", v_anchor="top")
            links = [(x, y) for t, x, y in words_in(ev, garage_area, .93) if t in ("车库", "我的车库", "GARAGE")]
            if len(links) == 1:
                return "garage_tab", links[0]
            raise Halt("未确认车库入口，请在车库列表启动")
        series_area = layout.bounds_ltrb_to_canvas((0, 330, 1280, 510), "stretch", v_anchor="center")
        if any("系列赛" in t for t, _, _ in words_in(ev, series_area, .7)):
            return None  # A partial hub read is not permission to reselect the tab.
        return "tab", tab[0]
    if _back_arrow(frame):
        if classic or lobby:
            return "back_lobby", back_pt
        if re.search("车辆详情|TOUCHDRIVE", merged(words)):
            return "back_detail", back_pt
        if re.search("车库|只看我的车|仅拥有", merged(words)):
            return "back_list", back_pt
        if "每日车辆战利品" in merged(words) and "俱乐部奖励" in merged(words):
            return "back_loot", back_pt
        if re.search("每日赛事|赛季通行证", merged(words)):
            return "back_event", back_pt
    return None


def recover_navigation(context, root, goal, *, capture=frame_of, ocr=ocr_roi, sleep=time.sleep,
                       monotonic=time.monotonic, report=None, interrupted=False, startup=None, huawei=False,
                       checkpoint=None, menu_only=False, collect_ended=False):
    """Own only free transitions before a new task. No Start, account or wallet action."""
    from .mp_runtime import _emit_mp_gui_log

    from .device_port import CaptureOverlay
    from .popup_vision import daily_offer_layout

    goal = canonical_goal(goal)
    native = capture is frame_of
    from .mp_closed import SeasonCollection
    claims = SeasonCollection() if collect_ended and not menu_only else None
    folder = getattr(getattr(context, "storage", None), "data_root", root) / "debug/navigation"
    guard = DailyGuard(context, capture, ocr, sleep, folder if native else None, checkpoint=checkpoint)
    def navigation_frame(stage):
        from .mp_hub import settled_hub_capture
        # The visible hub animates even when leaving it for a different task.
        # Only the current screen determines when to acquire the OCR frame.
        def capture():
            return guard.capture(stage)
        image = settled_hub_capture(capture(), capture, guard.wait)
        if image is None:
            raise Halt("多人大厅高光未稳定，未操作")
        return image

    offer_overlay = CaptureOverlay(context, guard.wait)
    home = navigation_template(root)
    started = monotonic()
    trace = report if report is not None else {}
    steps = []
    trace.update(goal=str(goal), steps=steps, reason="interrupted")
    join = None
    if startup is not None:
        from .startup import JoinRace
        join = JoinRace(context, root, startup, ocr, trace)
    ready_since = None
    previous = last = None
    sent = set()
    menu_pages = []
    prefix = "开始唤醒" if join else "模式导航"
    unknown_count = 0
    last_action = "尚未点击"
    hint = "等待识别"
    unchanged = 0
    ads = []
    repeated_ad = 0
    price_rechecks = 0
    price_reference = grid_review = None
    season_reference = None
    reward_reference = None
    banner_wallet = None
    reveal_seconds = 0.
    last_reveal = None
    reported_clues = set()
    cup_home = gallery_reference = None
    gallery_index = 0
    notice_started = None
    labels = dict(back="返回上一级", home="返回游戏首页", tab="进入多人游戏", garage_tab="进入车库",
                  standings="继续上一局结算", rewards="继续比赛奖励", skip_ad="跳过广告", showcase="继续免费奖励页")

    labels.update(cup_home="已核对杯赛单人奖励，返回游戏首页",
                  solo_result="继续单人结算", solo_decline="跳过广告", solo_reward="继续单人奖励",
                  solo_prize="继续免费奖励页")

    def hold_for_price(key):
        nonlocal previous, ready_since, price_rechecks
        if key not in ("recheck_price", "recheck_star", "recheck_wallet", "recheck_token"):
            return False
        previous = ready_since = None
        price_rechecks += 1
        step.update(page_risk="unverified_spend", retry=price_rechecks)
        if key not in reported_clues:
            reported_clues.add(key)
            clue = {"recheck_token":"单人条件奖励含蓝币字样", "recheck_star":"车辆星级处疑似货币符号","recheck_wallet":"顶部余额图标疑似货币符号"}.get(key,"疑似价格提示")
            _emit_mp_gui_log(context, f"{prefix} · {hint} · {clue}，暂停点击并重新识别")
        if price_rechecks > 6:
            raise Halt("popup:unverified_price_persisted")
        return True

    def check():
        guard.check()
        limit = 60
        if join:
            limit = 420 if trace.get("race_seen") else 120 + min(300., reveal_seconds)
        elif claims and (claims.pending or claims.collected):
            limit += 60 + min(300., reveal_seconds)
        if monotonic() - started >= limit:
            raise Halt("导航超时")

    def inspect(frame, *, first=False):
        nonlocal gallery_reference, gallery_index
        nonlocal hint, cup_home, price_reference, season_reference, banner_wallet, reward_reference, grid_review
        words = ocr(context, frame, full_frame_roi(frame))
        check()
        if (goal == "gauntlet" and "对手信息" in merged(words) and "用户ID" in merged(words)
                and not risk_words(words)):
            words = guard.profile_labels(frame, words)
            check()
        hint = _menu_hint(frame, words, home)
        step["screen"] = hint
        if (goal == "classic" and menu_only and not price_reference and not (join and join.pending)
                and (grid_review or "车辆选择" in merged(words) and risk_words(words))):
            from .car_slots import stationary_with_wallet
            from .mp_slot_screen import grid_reference
            popup = classify_common_popup(words, frame=frame, allow_settlement=True)
            suspect = bool(popup and popup.kind == CommonPopupKind.FORBIDDEN_PURCHASE
                           and popup.reason == "unverified_spend")
            reference = grid_reference(frame, words, suspect=suspect) if _home_icon(frame, home) else None
            if grid_review and (not reference or reference != grid_review[0]
                                or not stationary_with_wallet(grid_review[1], frame)):
                raise Halt("popup:unverified_spend")
            if suspect and reference:
                if not grid_review:
                    frozen = snapshot_canvas(frame)
                    if frozen is None:
                        raise Halt("popup:unverified_spend")
                    grid_review = reference, frozen
                return "recheck_price", None
            if grid_review and (popup or risk_words(words)):
                raise Halt("popup:unverified_spend")
        # Keep this binding through the final pre-input capture. A different
        # clean page cannot settle a suspicion about an earlier hub.
        if price_reference:
            observed = hub_reference(frame, words)
            if observed is None and same_hub_glint(frame, words, price_reference):
                return "recheck_price", None
            if observed != price_reference:
                raise Halt("popup:unverified_spend")
        if huawei and join and not join.pending and (hms.candidate(frame) or hms.LABEL in merged(words)):
            if price_reference:
                raise Halt("popup:unverified_spend")
            return "huawei", hms.observe(frame, words)
        if join and first and join.observe(frame, words):
            return "in_race", None
        if join and join.pending:
            from .startup import check_risk
            check_risk(frame, words)
        result = join.solo_receipt(frame, words, sent) if join else None
        if menu_only and result:
            raise Halt("daily_recovery_unverified")
        if (not result and not price_reference and (not join or not join.pending)
                and (banner_wallet or "山道宗师:第二赛季" in merged(words))):
            from .season_reward import banner_reference, pack_notice
            from .popup_vision import season_banner_art
            wallet = banner_reference(frame, words)
            if banner_wallet and wallet != banner_wallet:
                raise Halt("popup:unverified_spend")
            if not wallet and season_banner_art(frame, words):
                return "recheck_price", None
            if wallet and pack_notice(frame, words, classify_common_popup(words, frame=frame, allow_settlement=True)):
                banner_wallet = wallet
                return "recheck_price", None
        if (not result and not menu_only and not price_reference and (not join or not join.pending)
                and "欢迎来到新赛季" in merged(words)):
            from .season_reward import season_claim
            proof = season_claim(frame, words)
            if not proof or (season_reference and proof[1] != season_reference):
                raise Halt("popup:unverified_spend")
            point, season_reference = proof
            return "season_claim", point
        # A stage may be left on screen between queue items. A positive
        # token caption can only reset the clean-frame count, never grant a tap.
        if reward_reference or (menu_only and not result and not price_reference
                                and "单人奖励" in merged(words) and "蓝币" in merged(words)):
            from .season_special import return_reward_reference
            reference = (return_reward_reference(root, frame, words, reward_reference)
                         if not result and _home_icon(frame, home) else None)
            if reward_reference and reference != reward_reference:
                raise Halt("赛季奖励卡、票数或余额发生变化，未操作")
            if reference:
                reward_reference = reference
                if risk_words(words):
                    return "recheck_token", None
                result = route(frame, words, goal, home, waking=bool(join))
                if result != ("home", _home_point(frame)):
                    raise Halt("未连续确认赛季条件页的主页图标")
        if gallery_reference or (menu_only and not result and join and not join.pending
                and (goal == "classic" or isinstance(goal, Event)) and "精选奖励" in merged(words)
                and "级杯" in merged(words) and _home_icon(frame, home)):
            from .daily_loot import cup_gallery_home
            try:
                gallery = cup_gallery_home(root, frame, words, lambda g: ocr(context, g, full_frame_roi(g)),
                                           previous=gallery_reference, index=gallery_index)
            except RuntimeError as exc:
                raise Halt("杯赛卡包或价格未确认，未操作") from exc
            if gallery_reference and (not gallery or result or not _home_icon(frame, home)):
                raise Halt("杯赛页面、票数或余额变化，未操作")
            if gallery:
                gallery_reference, clean = gallery
                if not clean:
                    return "recheck_price", None
                gallery_index += 1
                # A gallery's 领取 can resemble a settlement control. Neither
                # page may send that input here. All route vetoes still apply.
                checked = route(frame, clean, goal, home, waking=True, skip_unlisted=True)
                if checked not in (None, ("home", _home_point(frame))):
                    raise Halt("杯赛返回入口未确认，未操作")
                step["screen"] = "每日赛事 · 已核实杯赛列表"
                return "cup_home", _home_point(frame)
        # A completed cup can precede another task in either queue. Never
        # strip reward captions in generic navigation or for any other tap.
        if (not result and (not join or not join.pending)
                and (goal in ("main", "daily", "all", "gauntlet", "classic", "garage") or isinstance(goal, Event))
                and "级杯" in merged(words) and "蓝币" in merged(words) and _home_icon(frame, home)):
            from .daily_events import cup_home_evidence
            proof = cup_home_evidence(root, frame, words, reread=lambda roi: ocr(context, frame, roi))
            if proof:
                hub, checked = proof
                if cup_home and cup_home != hub:
                    raise Halt("杯赛返回前胜场、票数或余额发生变化")
                home_pt = _home_point(frame)
                if route(frame, checked, goal, home, waking=bool(join)) == ("home", home_pt):
                    cup_home = hub
                    step["screen"] = f"{hub.title} 级杯 · 已核实三栏单人奖励"
                    return "cup_home", home_pt
        cup_home = None
        result = result or route(frame, words, goal, home, waking=bool(join and not join.pending),
                                 skip_unlisted=menu_only) or ("unknown", None)
        if grid_review and result != ("home", _home_point(frame)):
            raise Halt("popup:unverified_spend")
        if menu_only and result[0] in ("standings", "rewards", "skip_ad", "showcase"):
            raise Halt("daily_recovery_unverified")
        if result[0] == "recheck_price" and hub_price_recheck(words, frame):
            price_reference = hub_reference(frame, words)
            if not price_reference:
                raise Halt("popup:unverified_spend")
        elif price_reference and (risk_words(words) or result[0] in ("dismiss", "huawei", "event_unlock_later", "club_later", "season_pack_close")):
            raise Halt("popup:unverified_spend")
        if claims and not (join and join.pending):
            result = claims.observe(frame, words, result)
        if join and join.pending and result[0] not in (
                "standings", "rewards", "skip_ad", "solo_result", "animation", "unknown", "recheck_price"):
            raise Halt("未确认上一局结算，已停止")
        return result

    try:
        for attempt in range(650 if join or claims else 48):
            if attempt:
                guard.wait(review_delay(.35, price_rechecks) if price_reference else .35)
            check()
            frame = navigation_frame("navigation")
            frame = offer_overlay.clean_panel(frame, lambda: guard.capture("offer_clean"), daily_offer_layout)
            if frame is None:
                raise Halt("登录礼包画面变化，未操作")
            if offer_overlay.hidden:
                trace["clean_offer"] = True
            signature = hashlib.sha256(cv2.resize(frame, (32,18), interpolation=cv2.INTER_AREA)).hexdigest()[:12]
            step = dict(attempt=attempt+1, elapsed=round(monotonic()-started, 2), frame=signature,
                        page_risk="unverified", action_risk="no_input")
            steps.append(step)
            key, target = inspect(frame, first=True)
            if offer_overlay.hidden and key != "dismiss":
                raise Halt("登录礼包未确认，未操作")
            if (join or (claims and claims.pending)) and (key, target) == ("animation", "pack_reveal"):
                now = monotonic()
                if last_reveal is not None:
                    reveal_seconds += min(2., now - last_reveal)
                    trace["pack_wait_s"] = round(reveal_seconds, 2)
                last_reveal = now
            else:
                last_reveal = None
            if key != "ready" or not previous or previous[:2] != (key, target):
                ready_since = None
            if key == "in_race":
                step.update(page=key, page_risk="navigation_blocked")
                previous = None
                continue
            step.update(page=key, target=target if isinstance(target, tuple) else str(target),
                        page_risk="guarded_offer" if key in ("dismiss","skip_ad") else
                        "unverified" if key in ("unknown","animation","recheck_price","bottom_notice") else "checked")
            if key == "huawei":
                step.update(page_risk="huawei_overlay")
                previous = None
                if any(hms.same_ad(old,frame) for old in ads):
                    repeated_ad += 1
                    if repeated_ad >= 5:
                        raise Halt("hms_close_unconfirmed")
                    continue
                if len(ads) >= 5:
                    raise Halt("hms_limit")
                repeated_ad = 0
                hms.dismiss_one(guard, frame, target, lambda f: ocr(context, f, full_frame_roi(f)), check, steps)
                ads.append(frame.copy())
                _emit_mp_gui_log(context, f"华为端 · 已核对今日不再展示并点击关闭，第 {len(ads)} 张")
                continue
            if interrupted and not ads:
                raise Halt("hms_overlay_not_reconfirmed")
            if hold_for_price(key):
                continue
            if key == "bottom_notice":
                previous = None
                if notice_started is None:
                    notice_started = monotonic()
                if monotonic() - notice_started >= 12:
                    raise Halt("底部提示持续遮挡导航")
                continue
            notice_started = None
            unknown_count = unknown_count + 1 if key == "unknown" else 0
            if unknown_count in (2, 8):
                _emit_mp_gui_log(context, f"{prefix} · {hint} · 连续 {unknown_count} 次未确认安全路径，等待画面稳定。此前{last_action}")
            if key in ("unknown", "animation"):
                previous = None
                continue
            if key == "ready":
                if interrupted and target == "lobby":
                    raise Halt("hms_main_not_confirmed")
                if huawei:
                    if target not in ("hub", "main_tabs"):
                        raise Halt("华为端未确认游戏主界面")
                    if ready_since is None:
                        ready_since = monotonic()
                        previous = key, target, frame
                        continue
                    if monotonic() - ready_since < 4:
                        continue
                    # An HMS activity can overlay the main menu after the first clean frames.
                    from .game_client import wake
                    active = wake(context, "华为", inspect_only=True)
                    check()
                    if active.get("huawei_overlay"):
                        previous = ready_since = None
                        continue
                    if active.get("status") != "inspected" or active.get("foreground") != "华为":
                        raise Halt("华为端未确认游戏前台")
                    fresh = guard.capture("huawei_main_verify")
                    step.update(verify_stage="before_handoff", initial_screen=hint)
                    verified = inspect(fresh)
                    step["verify_page"] = verified[0]
                    if hold_for_price(verified[0]):
                        continue
                    if verified != ("ready", target):
                        previous = ready_since = None
                        continue
                    trace["huawei_main_confirmed"] = True
                if previous and previous[:2] == (key, target):
                    trace["reason"] = "ready"
                    trace["destination"] = target
                    return True
                previous = key, target, frame
                continue
            # Only navigation controls may repeat on distinct menu pages.
            identity = (key, str(target) if key == "dismiss" else "")
            if claims and key in ("league_claim", "rank_claim", "showcase"):
                identity = key, f"{len(claims.collected)}:{claims.stage}"
            menu = join is not None and key in ("home", "back_menu")
            if menu:
                y_bot = int(round(layout_of_frame(frame).y_to_canvas(610, "bottom")))
                sample = cv2.resize(frame[64:y_bot], (64, 28), interpolation=cv2.INTER_AREA)
                page_id = next((i for i, old in enumerate(menu_pages)
                                if changed_fraction(old, sample, 28) < .12),
                               len(menu_pages))
                identity = key, str(page_id)
                if (identity == last and key == "home" and unchanged >= 2
                        and _back_arrow(frame)):
                    key, target = "back_menu", _back_point(frame, (40, 30))
                    identity = key, str(page_id)
                    step.update(page=key, target=target)
            if identity == last:
                unchanged += 1
                if unchanged >= 7:
                    raise Halt("导航操作后页面未变化")
                continue
            if identity in sent:
                raise Halt("导航页面循环")
            action_cap = 14 if (claims and (claims.pending or claims.collected)) else 8
            if len(sent) >= action_cap:
                raise Halt("导航操作次数已达上限")
            def agrees(old):
                return (old and old[0] == key and (old[1] == target or (
                    isinstance(target, tuple) and isinstance(old[1], tuple)
                    and max(abs(a-b) for a,b in zip(old[1], target)) <= 4)))

            # Preserve each proof before the next capture can recycle its buffer.
            frame = snapshot_canvas(frame)
            if frame is None:
                raise Halt("导航画面尺寸无效")
            if not agrees(previous) or action_layout(previous[2]) != action_layout(frame):
                previous = key, target, frame
                continue
            fresh = navigation_frame("navigation_verify")
            if action_layout(fresh) != action_layout(frame):
                previous = None
                continue
            step.update(verify_stage="before_input", initial_screen=hint)
            verified = inspect(fresh)
            step["verify_page"] = verified[0]
            if hold_for_price(verified[0]):
                continue
            if (menu and key == "back_menu" and verified[0] == "home" and _back_arrow(fresh)
                    and ("home", str(page_id)) in sent):
                verified = key, target
            if not agrees(verified):
                previous = None
                continue
            check()
            if key == "dismiss":
                outcome = dismiss_common_popups(context, max_rounds=1, expected_kind=target,
                                                allow_generic_close_x=False, stop_on_spend=True, allow_settlement=True,
                                                capture_fn=capture, ocr_fn=ocr, sleep=sleep)
                offer_overlay.restore()
                if outcome.aborted or outcome.handoff_kind or not outcome.handled_count:
                    if trace.get("clean_offer"):
                        step["offer_stop"] = outcome.stop_reason
                    raise Halt("提示页已变化，请检查当前画面")
            else:
                x, y = target
                fh, fw = fresh.shape[:2]
                by0 = max(0, min(fh - 36, y - 18))
                bx0 = max(0, min(fw - 56, x - 28))
                box = (by0, bx0, min(56, fw - bx0), min(36, fh - by0))
                if key == "season_claim":
                    sx, sy, sw, sh = layout_of_frame(fresh).roi_xywh_to_canvas((492, 486, 294, 75), "center", v_anchor="bottom")
                    box = (sy, sx, sw, sh)
                if key in ("standings","rewards","skip_ad","showcase"):
                    verify_anchors(fresh, frame, [box], settlement=key)
                if not _stable_control((previous[2], frame, fresh), box):
                    previous = None
                    continue
                check()
                if menu and page_id == len(menu_pages):
                    menu_pages.append(sample)
                guard.tap(target, "navigation_"+key)
                if key in ("season_upper", "season_trial", "league_claim", "rank_claim"):
                    claims.sent(key)
                if join and join.pending and key in ("standings", "rewards", "skip_ad", "solo_result"):
                    join.pending = False
                    trace["prior_settlement"] = key
            step.update(action=key, action_risk="verified_free")
            price_reference = reward_reference = grid_review = gallery_reference = None
            gallery_index = 0
            banner_wallet = None
            last_action = labels.get("back" if key.startswith("back_") else key, "关闭已核实提示")
            _emit_mp_gui_log(context, f"{prefix} · {hint} · {last_action}")
            sent.add(identity)
            last, previous, unchanged = identity, None, 0
            guard.wait(1.3)
        raise Halt("未找到可安全操作的页面")
    except Halt as exc:
        trace["reason"] = exc.reason
        if not stopping(context):
            reason = exc.reason
            if reason == "popup:unverified_price_persisted":
                reason = "已重新识别 6 次，仍无法排除消费提示"
            elif reason.startswith(("popup:", "spend_or_refill_prompt", "event_settlement_risk")):
                reason = "检测到费用或中断提示，请先检查画面"
            msg = f"{prefix}已停止 · {hint} · {reason} · 此前{last_action}。请核对提示，回到游戏主页后重试"
            trace["message"] = msg
            _emit_mp_gui_log(context, msg)
            if native:
                trace["failure"] = guard.evidence(exc.status, exc.reason)
        return False
    finally:
        offer_overlay.restore()
        trace.update(elapsed_s=round(monotonic()-started, 2), huawei_closed=len(ads),
                     actions=len(sent)+sum(s.get("action") in ("hms_today","hms_close") for s in steps))
        if native:
            try:
                folder.mkdir(parents=True, exist_ok=True)
                (folder / f"route-{time.time_ns()}.json").write_text(
                    json.dumps(trace, ensure_ascii=False, default=str), encoding="utf-8")
            except OSError:
                pass
