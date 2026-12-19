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
                            hub_reference, is_checkbox_guide, DAILY_AD_CHECK, PASS_UNLOCK_CHECK)
from .gauntlet_guard import DailyGuard, Halt, Sample, reject_risk
from .mp_classic_screen import read_mp_lobby_status
from .mp_event_pool import Event, canonical_goal
from .mp_hub import upper_entry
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


def _home_icon(frame, template):
    if template is None or frame.shape != (720, 1280, 3):
        return False
    region = frame[:60, 1220:]
    _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED))
    h, w = template.shape[:2]
    return (score >= .94 and abs(x-7) <= 2 and abs(y-7) <= 2
            and cv2.absdiff(region[y:y+h, x:x+w], template).mean() < 14)


def navigation_template(root):
    path = root / "resource/image/navigation/home.png"
    if not path.is_file():
        path = root / "assets/resource/image/navigation/home.png"
    home = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), 1) if path.is_file() else None
    return home if home is not None and home.shape == (46, 47, 3) else None


def _menu_hint(frame, words, home):
    # Only fixed labels are safe to copy to a player-facing log.
    tabs = {t for t, _, _ in words_in(words, (0, 610, 1280, 720), .8)}
    title = {t for t, _, _ in words_in(words, (0, 60, 490, 148), .75)}
    if tabs & {"多人", "多人游戏"} and len(tabs & {"每日","赛事","俱乐部","单人","通行证"}) >= 2:
        page = "游戏主页"
    elif "练习" in title or "你的最佳用时" in merged(words):
        page = "练习选图页"
    else:
        page = next((t for t in ("每日车辆战利品","每日赛事","车库","擂台","对决","车辆详情","车辆选择","挑战日志")
                     if t in title), "未知页面")
    controls = [label for label, found in (
        ("左上返回", _back_arrow(frame)), ("右上主页", _home_icon(frame, home)),
        ("右下继续", any(t == "继续" for t, _, _ in words_in(words, (930,600,1264,704), .8)))
    ) if found]
    if page == "游戏主页" and not controls:
        return page + "（已识别底部导航）"
    return page + "（" + ("、".join(controls) or "未识别到导航按钮") + "）"


def _home_symbol_recheck(frame, words, *, waking=False):
    from .screen_risk import weak_receipt_symbol
    single_tab = (
        {"练习", "生涯"} <= {t for t, _, _ in words_in(words, (0, 465, 1280, 580), .85)}
        and {"多人", "俱乐部"} <= {t for t, _, _ in words_in(words, (660, 610, 1160, 720), .8)}
    )
    tabs = {t for t, _, _ in words_in(words, (0, 610, 1280, 720), .8)}
    other_home_tab = (
        not waking
        and bool(tabs & {"多人", "多人游戏"})
        and len(tabs & {"每日", "赛事", "俱乐部", "单人", "单人模式", "通行证", "赛季"}) >= 2
    )
    if not ((single_tab or other_home_tab) and weak_receipt_symbol(frame, words)):
        return None
    if waking and single_tab:
        stars = [t for t, _, _ in words_in(words, (150, 78, 365, 124), 0)]
        if stars.count("★") >= 2 and any(t in ("¥", "￥") for t in stars):
            return "recheck_star"
    for t, x, y in words_in(words, (480, 8, 850, 48), 0):
        if t in ("¥", "￥", "€", "$", "£") and abs(y - 28) <= 6 and min(abs(x - u) for u in (497, 650, 826)) <= 7:
            return "recheck_wallet"
    return None


def _n74_stage_claim(frame, words, home, target):
    # A chapter tile's yellow Claim button can resemble a race settlement.
    # The only navigation target here is the independently matched Home icon.
    x, y = target
    if not (915 <= x <= 1240 and 577 <= y <= 633 and _home_icon(frame, home) and _back_arrow(frame)):
        return False
    header = {t.replace("0", "O") for t, _, _ in words_in(words, (173, 66, 463, 151), .75)}
    chapters = {t for t, _, _ in words_in(words, (70, 205, 249, 624), .76)}
    return ({"HYUNDAI", "NVISION74"} <= header
            and {"章节1", "章节2", "章节3", "章节4"} <= chapters
            and any(re.fullmatch(r"阶段(?:[1-9]|1[0-9]|20)", t)
                    for t, _, _ in words_in(words, (x-100, 205, x+100, 266), .75))
            and any(t == "领取" for t, _, _ in words_in(words, (x-40, y-22, x+40, y+22), .86))
            and not re.search("确定|确认|取消|是否|放弃|恭喜|比赛结果|广告|售价|燃油|试驾|支付|礼包|CONFIRM|CANCEL", merged(words)))


def _event_unlock_later(frame, words, popup):
    """Only the white defer button on the full-page Special Events unlock."""
    if (not popup or popup.kind != CommonPopupKind.CHECK_IT_LATER_UNLOCK
            or popup.action != PopupActionKind.CLICK_TARGET or frame.shape != (720, 1280, 3)):
        return
    evidence = Evidence.read(words)
    if (risk_words(words) or reminder_conflict(evidence) or PRICE_OR_CONFIRMATION.search(evidence.all_text)
            or re.search("不再提示|更新|领取|升星", evidence.all_text)):
        return

    def unique(text, left, top, right, bottom):
        word = only(w for w in evidence.words if w.text.rstrip("!") == text)
        if word and word.score >= .90 and word.inside((left, top, right, bottom)):
            return word.point

    later = unique("稍后查看", 732, 628, 780, 660)
    if (not later or later != popup.target or not unique("带我去", 1050, 628, 1120, 660)
            or not unique("恭喜", 75, 42, 188, 110) or not unique("你已解锁", 70, 110, 185, 155)
            or not unique("特殊赛事", 110, 161, 265, 226)):
        return
    white = frame[618:673, 625:893]
    green = frame[618:673, 970:1190]
    if (np.mean(white.min(axis=2) > 228) >= .78
            and np.mean((green[:, :, 1] > 210) & (green[:, :, 0] < 145) & (green[:, :, 2] > 105)) >= .60):
        return later


def route(frame, words, goal, home, *, waking=False):
    goal = canonical_goal(goal)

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
    if reward_badge_wait(words, popup) or weak_rating_price(frame, words, popup) is not None:
        return "recheck_price", None
    wait = navigation_wait(frame, words, popup)
    if wait:
        return wait, None
    if not popup and rating_offer(words):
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
            return "home", (1250, 30)
        key = settlement_button(frame, words, popup.target)
        obs = ResultObservation.read(words)
        if key == "standings" and not (obs.standings and obs.values.get("race_time")):
            return None
        if key in ("standings", "rewards", "skip_ad", "showcase"):
            return key, popup.target
        # Practice and other menus also have a green Continue. Never press it.
        if (not waking or not (_home_icon(frame, home) or _back_arrow(frame))
                or not any(t == "继续" for t, _, _ in words_in(words, (930, 600, 1264, 704), .89))
                or re.search("比赛结果|比赛奖励|你的用时|你的排名|总金币|评级分|结算|观看广告|领取|恭喜", merged(words))):
            return None
        popup = None
    if popup and popup.reason in (DAILY_AD_CHECK, PASS_UNLOCK_CHECK):
        return "dismiss", popup.kind
    if goal == "gauntlet":
        from .gauntlet_controls import winning_dialog
        if winning_dialog(words):
            # The daily loop verifies the previous series and both time columns.
            return "ready", "winning_finish_dialog"
        if (not popup and _back_arrow(frame)
                and any(t == "车辆选择" for t, _, _ in words_in(words, (40, 60, 235, 105), .93))
                and any(re.fullmatch(r"为.{3,28}赛道选择车辆", t)
                        for t, _, _ in words_in(words, (40, 100, 600, 140), .90))
                and any(t == "自动选择" for t, _, _ in words_in(words, (913, 630, 1180, 710), .93))):
            reject_risk(Sample(frame, words, None, None))
            if re.search("确认|确定|是否|取消|放弃|CONFIRM|CANCEL", merged(words)):
                raise Halt("擂台选车页存在未确认的提示")
            return "back_duel_selection", (38, 30)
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
    # Use navigation's three-frame control check. A generic "later" OCR
    # detection or a fallback coordinate alone never grants this action.
    if later := _event_unlock_later(frame, words, popup):
        return "event_unlock_later", later
    if popup and (is_checkbox_guide(popup) or
                  (popup.action == PopupActionKind.CLICK_CLOSE_X
                   and popup.kind != CommonPopupKind.GENERIC_MODAL_CLOSE_X)):
        return "dismiss", popup.kind
    if popup:
        return None

    if re.search("确定|确认|取消|是否|放弃|退出挑战|CONFIRM|CANCEL|AREYOUSURE", merged(words)):
        raise Halt("未确认的操作提示")
    if re.search("重新开始|自动选车|对手信息|资格赛|本轮挑战|放弃挑战", merged(words)):
        raise Halt("请先处理当前对决进度")
    if waking:
        if _home_icon(frame, home):
            return "home", (1250, 30)
        if _back_arrow(frame):
            return "back_menu", (40, 30)
    hub = milestone_events(words)
    if hub is not None and (goal == "classic" or isinstance(goal, Event)):
        from .mp_closed import closed_cards
        if (None if goal == "classic" else goal) in closed_cards(words):
            return "ready", "event_ended"
    if goal == "classic" and upper_entry(words) and any(
            t in ("多人", "多人游戏") for t, _, _ in words_in(words, (660, 610, 908, 720), .85)):
        return "ready", "hub"
    if goal not in ("garage", "daily", "classic") and (hub is not None or any(locate_entry(words, e) for e in (Event.TRIAL, Event.WEEKEND))):
        if goal in ("all", "main") and hub is None:
            return None
        if isinstance(goal, Event) and not locate_entry(words, goal):
            return None
        return "ready", "hub"
    classic = read_mp_lobby_status(words, frame=frame).on_intro_screen
    lobby = next((e for e in (Event.TRIAL, Event.WEEKEND) if read_event_lobby(words, frame, e)), None)
    if (goal == "classic" and classic) or (lobby is not None and lobby == goal):
        return "ready", "lobby"
    if goal == "daily" and any(t in ("每日", "赛事", "每日赛事") for t, _, _ in
                                words_in(words, (440, 605, 680, 720), .8)) and any(
            t in ("多人", "多人游戏") for t, _, _ in words_in(words, (660, 605, 908, 720), .85)):
        return "ready", "daily_tab"
    if _home_icon(frame, home):
        return "home", (1250, 30)
    tab = [(x, y) for t, x, y in words_in(words, (668, 608, 908, 720), .85)
           if t in ("多人", "多人游戏", "MULTIPLAYER")]
    others = {t for t, _, _ in words_in(words, (0, 610, 1280, 720), .8)}
    distinct_home_slots = sum((
        bool(others & {"通行证", "传奇通行证"}),
        bool(others & {"赛季", "赛季赛事"}),
        bool(others & {"每日", "每日赛事"}),
        bool(others & {"俱乐部", "我的俱乐部"}),
        bool(others & {"单人", "单人模式"}),
    ))
    if (len(tab) == 1 and len(others & {"每日", "赛事", "通行证", "俱乐部", "单人", "单人模式", "赛季"}) >= 2) or (
        len(tab) == 0 and goal in ("main", "daily") and distinct_home_slots >= 3
    ):
        if goal == "main":
            return "ready", "main_tabs"
        if goal == "daily":
            return "ready", "daily_tab"
        if goal == "garage":
            links = [(x,y) for t,x,y in words_in(words, (0,0,460,135), .93) if t in ("车库", "我的车库", "GARAGE")]
            if len(links) == 1:
                return "garage_tab", links[0]
            raise Halt("未确认车库入口，请在车库列表启动")
        if any("系列赛" in t for t, _, _ in words_in(words, (0, 330, 1280, 510), .7)):
            return None  # A partial hub read is not permission to reselect the tab.
        return "tab", tab[0]
    if _back_arrow(frame):
        if classic or lobby:
            return "back_lobby", (40, 30)
        if re.search("车辆详情|TOUCHDRIVE", merged(words)):
            return "back_detail", (40, 30)
        if re.search("车库|只看我的车|仅拥有", merged(words)):
            return "back_list", (40, 30)
        if "每日车辆战利品" in merged(words) and "俱乐部奖励" in merged(words):
            return "back_loot", (40, 30)
        if re.search("每日赛事|赛季通行证", merged(words)):
            return "back_event", (40, 30)
    return None


def _stable_control(images, box):
    y, x, width, height = box
    samples = [image[y:y+height, x:x+width] for image in images]
    return all((cv2.absdiff(a, b).mean(axis=2) > 40).mean() <= .08
               for a, b in zip(samples, samples[1:]))


def recover_navigation(context, root, goal, *, capture=frame_of, ocr=ocr_roi, sleep=time.sleep,
                       monotonic=time.monotonic, report=None, interrupted=False, startup=None, huawei=False,
                       checkpoint=None, menu_only=False, collect_ended=False):
    """Own only free transitions before a new task. No Start, account or wallet action."""
    from .mp_runtime import _emit_mp_gui_log

    goal = canonical_goal(goal)
    native = capture is frame_of
    from .mp_closed import SeasonCollection
    claims = SeasonCollection() if collect_ended and not menu_only else None
    folder = root / "debug/navigation"
    guard = DailyGuard(context, capture, ocr, sleep, folder if native else None, checkpoint=checkpoint)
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
    price_reference = None
    season_reference = None
    banner_wallet = None
    reveal_seconds = 0.
    last_reveal = None
    reported_clues = set()
    cup_home = None
    notice_started = None
    labels = dict(back="返回上一级", home="返回游戏首页", tab="进入多人游戏", garage_tab="进入车库",
                  standings="继续上一局结算", rewards="继续比赛奖励", skip_ad="跳过广告", showcase="继续免费奖励页")

    labels.update(cup_home="已核对杯赛单人奖励，返回游戏首页",
                  solo_result="继续单人结算", solo_decline="跳过广告", solo_reward="继续单人奖励",
                  solo_prize="继续免费奖励页")

    def hold_for_price(key):
        nonlocal previous, ready_since, price_rechecks
        if key not in ("recheck_price", "recheck_star", "recheck_wallet"):
            return False
        previous = ready_since = None
        price_rechecks += 1
        step.update(page_risk="unverified_spend", retry=price_rechecks)
        if key not in reported_clues:
            reported_clues.add(key)
            clue = {"recheck_star":"车辆星级处疑似货币符号","recheck_wallet":"顶部余额图标疑似货币符号"}.get(key,"疑似价格提示")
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
        nonlocal hint, cup_home, price_reference, season_reference, banner_wallet
        words = ocr(context, frame, (0, 0, 1280, 720))
        check()
        if (goal == "gauntlet" and "对手信息" in merged(words) and "用户ID" in merged(words)
                and not risk_words(words)):
            words = guard.profile_labels(frame, words)
            check()
        hint = _menu_hint(frame, words, home)
        step["screen"] = hint
        # Keep this binding through the final pre-input capture. A different
        # clean page cannot settle a suspicion about an earlier hub.
        if price_reference and hub_reference(frame, words) != price_reference:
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
        # A completed cup can be followed by the zero-ticket task. Never
        # strip reward captions in generic navigation or for any other tap.
        if (not result and (not join or not join.pending) and goal in ("main", "daily", "all")
                and "级杯" in merged(words) and "蓝币" in merged(words) and _home_icon(frame, home)):
            from .daily_events import cup_home_evidence
            proof = cup_home_evidence(root, frame, words)
            if proof:
                hub, checked = proof
                if cup_home and cup_home != hub:
                    raise Halt("杯赛返回前胜场、票数或余额发生变化")
                if route(frame, checked, goal, home, waking=bool(join)) == ("home", (1250, 30)):
                    cup_home = hub
                    step["screen"] = f"{hub.title} 级杯 · 已核实三栏单人奖励"
                    return "cup_home", (1250, 30)
        cup_home = None
        result = result or route(frame, words, goal, home, waking=bool(join and not join.pending)) or ("unknown", None)
        if menu_only and result[0] in ("standings", "rewards", "skip_ad", "showcase"):
            raise Halt("daily_recovery_unverified")
        if result[0] == "recheck_price" and hub_price_recheck(words, frame):
            price_reference = hub_reference(frame, words)
            if not price_reference:
                raise Halt("popup:unverified_spend")
        elif price_reference and (risk_words(words) or result[0] in ("dismiss", "huawei", "event_unlock_later", "club_later")):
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
            frame = guard.capture("navigation")
            signature = hashlib.sha256(cv2.resize(frame, (32,18), interpolation=cv2.INTER_AREA)).hexdigest()[:12]
            step = dict(attempt=attempt+1, elapsed=round(monotonic()-started, 2), frame=signature,
                        page_risk="unverified", action_risk="no_input")
            steps.append(step)
            key, target = inspect(frame, first=True)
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
                hms.dismiss_one(guard, frame, target, lambda f: ocr(context,f,(0,0,1280,720)), check, steps)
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
            if claims and key in ("league_claim", "showcase"):
                identity = key, str(len(claims.collected))
            menu = join is not None and key in ("home", "back_menu")
            if menu:
                sample = cv2.resize(frame[64:610], (64, 28), interpolation=cv2.INTER_AREA)
                page_id = next((i for i, old in enumerate(menu_pages)
                                if (cv2.absdiff(old, sample).mean(axis=2) > 28).mean() < .12),
                               len(menu_pages))
                identity = key, str(page_id)
                if (identity == last and key == "home" and unchanged >= 2
                        and _back_arrow(frame)):
                    key, target = "back_menu", (40, 30)
                    identity = key, str(page_id)
                    step.update(page=key, target=target)
            if identity == last:
                unchanged += 1
                if unchanged >= 7:
                    raise Halt("导航操作后页面未变化")
                continue
            if identity in sent:
                raise Halt("导航页面循环")
            if len(sent) >= 8:
                raise Halt("导航操作次数已达上限")
            def agrees(old):
                return (old and old[0] == key and (old[1] == target or (
                    isinstance(target, tuple) and isinstance(old[1], tuple)
                    and max(abs(a-b) for a,b in zip(old[1], target)) <= 4)))

            if not agrees(previous):
                previous = key, target, frame
                continue
            fresh = guard.capture("navigation_verify")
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
                if outcome.aborted or outcome.handoff_kind or not outcome.handled_count:
                    raise Halt("提示页已变化，请检查当前画面")
            else:
                x, y = target
                box = (max(0, y-18), max(0, x-28), 56, 36)
                if key == "season_claim":
                    box = (486, 492, 294, 75)
                if key in ("standings","rewards","skip_ad","showcase"):
                    verify_anchors(fresh, frame, [box], settlement=key)
                if not _stable_control((previous[2], frame, fresh), box):
                    previous = None
                    continue
                check()
                if menu and page_id == len(menu_pages):
                    menu_pages.append(sample)
                guard.tap(target, "navigation_"+key)
                if key in ("season_upper", "season_trial", "league_claim"):
                    claims.sent(key)
                if join and join.pending and key in ("standings", "rewards", "skip_ad", "solo_result"):
                    join.pending = False
                    trace["prior_settlement"] = key
            step.update(action=key, action_risk="verified_free")
            price_reference = None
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
        trace.update(elapsed_s=round(monotonic()-started, 2), huawei_closed=len(ads),
                     actions=len(sent)+sum(s.get("action") in ("hms_today","hms_close") for s in steps))
        if native:
            try:
                folder.mkdir(parents=True, exist_ok=True)
                (folder / f"route-{time.time_ns()}.json").write_text(
                    json.dumps(trace, ensure_ascii=False, default=str), encoding="utf-8")
            except OSError:
                pass
