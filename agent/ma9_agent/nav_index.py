"""Unified Game Navigation Graph & Random-Walk Discovery Index for MA9.

Provides:
1. Canonical screen taxonomy (``CANONICAL_NODES``) and multi-cue, occlusion-tolerant,
   ultrawide-aware screen identification (``identify_screen``).
2. Capability-aware shortest-path route planner (``NavGraph.plan_route``) over strictly
   zero-spend navigation edges (bottom tabs, top-bar icons, Home/Back buttons, verified
   modal pink-X dismissals, and dynamic sidebar/gallery locators).
3. Persistent discovery catalog (``NavIndexStore`` -> ``debug/nav_index/latest_index.json``)
   recording open rotating events (Season sidebar cards, Daily gallery cards, Shop free-pack
   yellow-badge tabs, Club status) and verified transition latencies without personal data.
4. Bounded, zero-spend guided/random game explorer (``NavExplorer``) that walks the UI
   safely with two-frame stationary confirmation and strict balance non-decrease checks.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import heapq
import json
from pathlib import Path
import random
import re
import time
from typing import Any, Iterable

import cv2
import numpy as np

from . import daily_event_screen as daily_screen
from .daily_loot import read_balances
from .mp_event_screen import _back_arrow
from .navigation import _home_icon, navigation_template
from .popup_vision import find_modal_pink_close_x, is_modal_top_bar_dimmed, season_hero_art
from .screen_evidence import center, compact, confidence, merged
from .screen_risk import CRITICAL, SPEND, spend_text
from .season_entry import is_mp_weekend_showdown, match_catalog_car
from .viewport import ViewportLayout, to_height_720p


@dataclass(frozen=True, slots=True)
class NavNode:
    node_id: str
    title_zh: str
    category: str  # "home" | "top_bar" | "modal" | "season" | "daily" | "mp" | "duel" | "pass" | "garage" | "single"
    is_home_tab: bool = False


CANONICAL_NODES: dict[str, NavNode] = {
    n.node_id: n
    for n in (
        NavNode("home.pass", "主页·传奇通行证", "home", is_home_tab=True),
        NavNode("home.season", "主页·赛季赛事", "home", is_home_tab=True),
        NavNode("home.daily", "主页·每日赛事", "home", is_home_tab=True),
        NavNode("home.multiplayer", "主页·多人游戏", "home", is_home_tab=True),
        NavNode("home.club", "主页·我的俱乐部", "home", is_home_tab=True),
        NavNode("home.single", "主页·单人模式", "home", is_home_tab=True),
        NavNode("home.unknown_tab", "主页·通用底栏", "home", is_home_tab=True),
        NavNode("shop.packs", "商城·免费包与卡包", "top_bar"),
        NavNode("shop.pack_detail", "商城·卡包内容预览弹窗", "modal"),
        NavNode("garage.list", "车库·车辆列表", "garage"),
        NavNode("profile.hall_of_fame", "玩家档案·狂野之星", "top_bar"),
        NavNode("missions.daily_goals", "任务面板·每日目标", "modal"),
        NavNode("missions.achievements", "任务面板·成就", "modal"),
        NavNode("missions.season", "任务面板·赛季任务", "modal"),
        NavNode("missions.treasure", "任务面板·狂飙寻宝", "modal"),
        NavNode("pass.rewards", "传奇通行证·奖励页", "pass"),
        NavNode("daily.gallery", "每日赛事·赛事列表", "daily"),
        NavNode("daily.event_hub", "每日赛事·单项详情", "daily"),
        NavNode("season.special_overview", "特殊赛事·阶段总览", "season"),
        NavNode("season.special_stage", "特殊赛事·阶段条件页", "season"),
        NavNode("season.weekend_rampage", "周末爆冲·条件页", "season"),
        NavNode("season.domination_overview", "称霸模式·章节总览", "season"),
        NavNode("season.treasure_hunt", "狂飙寻宝·棋盘主界面", "season"),
        NavNode("season.syndicate", "车联·主界面", "season"),
        NavNode("mp.classic_lobby", "多人上·世界系列赛大厅", "mp"),
        NavNode("mp.trial_lobby", "多人中·试驾挑战大厅", "mp"),
        NavNode("mp.weekend_lobby", "多人右·周末对决大厅", "mp"),
        NavNode("duel.lobby", "擂台·对决大厅", "duel"),
        NavNode("car.list", "选车·车辆选择页", "garage"),
        NavNode("car.detail", "选车·车辆详情页", "garage"),
        NavNode("modal.promo", "弹窗·促销或通知", "modal"),
        NavNode("reward.reveal", "结算·卡包奖励展示", "modal"),
        NavNode("unknown", "未索引页面", "unknown"),
    )
}

# Canonical 1280x720 coordinates for the 6 Home bottom tabs (center-anchored on ultrawide)
HOME_TAB_COORDS_720P: dict[str, tuple[int, int]] = {
    "home.pass": (115, 666),
    "home.season": (325, 666),
    "home.daily": (535, 666),
    "home.multiplayer": (750, 666),
    "home.club": (960, 666),
    "home.single": (1170, 666),
}

# Canonical 1280x720 coordinates for safe global top-bar entries
TOP_BAR_COORDS_720P: dict[str, tuple[int, int]] = {
    "garage.list": (95, 27),
    "profile.hall_of_fame": (335, 27),
    "missions.daily_goals": (430, 27),
    "shop.packs": (1106, 27),
}


@dataclass(frozen=True, slots=True)
class NavEdge:
    edge_id: str
    src: str  # concrete node_id, "home.*", "@has_top_bar", "@has_home_icon", "@has_back_arrow", "@has_modal_close"
    dst: str
    kind: str  # "tap" | "home_icon" | "back_arrow" | "close_modal"
    target_720p: tuple[int, int] | None = None
    anchor: str = "center"
    cost: float = 1.0
    note: str = ""


@dataclass
class ScreenObservation:
    node_id: str
    confidence: float = 0.0
    has_top_bar: bool = False
    has_bottom_tabs: bool = False
    has_home_icon: bool = False
    has_back_arrow: bool = False
    modal_close_x: tuple[int, int] | None = None
    balances: tuple[int, int] | None = None
    badges: dict[str, bool] = field(default_factory=dict)
    discovered: dict[str, Any] = field(default_factory=dict)

    @property
    def is_home(self) -> bool:
        return self.node_id.startswith("home.")


def is_gold_yellow_button(frame: np.ndarray, box_xyxy: tuple[float, float, float, float]) -> bool:
    """Physical palette invariant: Asphalt 9 free/claim buttons are gold-yellow (R > G + 6, R - B >= 80),
    whereas paid/action buttons are lime-green (G > R + 20) and ad buttons are white (B > 175).
    """
    x0, y0, x1, y1 = (int(round(v)) for v in box_xyxy)
    h, w = frame.shape[:2]
    x0, x1 = max(0, min(w - 1, x0)), max(1, min(w, x1))
    y0, y1 = max(0, min(h - 1, y0)), max(1, min(h, y1))
    if x1 <= x0 or y1 <= y0:
        return False
    patch = frame[y0:y1, x0:x1]
    b, g, r = patch.mean(axis=(0, 1))
    if b >= 170 and g >= 170 and r >= 170:
        return False  # White ad/info button
    if g > r + 4:
        return False  # Lime-green paid/go button
    return bool(r >= 140 and (r - g) >= 5 and (r - b) >= 75)


def has_yellow_exclamation_badge(frame: np.ndarray, x0: float, y0: float, x1: float, y1: float) -> bool:
    """Detect a yellow ``[!]`` notification badge (excluding pink/red paid promo badges)."""
    h, w = frame.shape[:2]
    ix0, iy0, ix1, iy1 = int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1))
    ix0, ix1 = max(0, min(w - 1, ix0)), max(1, min(w, ix1))
    iy0, iy1 = max(0, min(h - 1, iy0)), max(1, min(h, iy1))
    if ix1 <= ix0 or iy1 <= iy0:
        return False
    roi = frame[iy0:iy1, ix0:ix1]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    # Yellow/lime-yellow badge: H in 18..42, high saturation & value (pink/red badges have H < 12 or H > 160)
    yellow = cv2.inRange(hsv, (18, 135, 165), (44, 255, 255))
    return int(cv2.countNonZero(yellow)) >= 36


def _normalize_720p(frame: np.ndarray) -> tuple[np.ndarray, ViewportLayout]:
    scaled, vp = to_height_720p(frame)
    if scaled.shape[1] == 1280:
        return scaled, vp
    # Extract center-anchored 1280x720 view for canonical recognizers while preserving vp
    x_off = max(0, (scaled.shape[1] - 1280) // 2)
    if scaled.shape[1] >= 1280:
        canvas = scaled[:, x_off : x_off + 1280]
    else:
        canvas = cv2.resize(scaled, (1280, 720), interpolation=cv2.INTER_LINEAR)
    return canvas, vp


def _bottom_tab_hits(rows: list[dict]) -> set[str]:
    found: set[str] = set()
    for r in rows:
        if confidence(r) < 0.78:
            continue
        pt = center(r.get("box"))
        if not pt or not (608 <= pt[1] <= 720):
            continue
        t = compact(r.get("text", ""))
        if any(k in t for k in ("通行证", "传奇")):
            found.add("home.pass")
        if "赛季" in t:
            found.add("home.season")
        if "每日" in t:
            found.add("home.daily")
        if "多人" in t or "游戏" == t and 650 <= pt[0] <= 870:
            found.add("home.multiplayer")
        if "俱乐部" in t:
            found.add("home.club")
        if "单人" in t or ("模式" == t and pt[0] >= 1070):
            found.add("home.single")
    return found


def _active_home_tab_by_brightness(canvas_720p: np.ndarray) -> str | None:
    """In Asphalt 9 Home, the active bottom tab tile has a bright white fill (mean > 195)."""
    best_tab, best_score = None, 0.0
    for tab_id, (cx, _cy) in HOME_TAB_COORDS_720P.items():
        patch = canvas_720p[642:706, max(0, cx - 70) : min(1280, cx + 70)]
        white_ratio = float((patch.min(axis=2) >= 210).mean())
        if white_ratio >= 0.32 and white_ratio > best_score:
            best_score = white_ratio
            best_tab = tab_id
    return best_tab


def _discover_shop_state(canvas: np.ndarray, rows: list[dict]) -> dict[str, Any]:
    tabs: list[dict[str, Any]] = []
    free_buttons: list[dict[str, Any]] = []
    for r in rows:
        if confidence(r) < 0.80:
            continue
        box = r.get("box")
        if not box or len(box) != 4:
            continue
        x, y, w, h = box
        cx, cy = x + w // 2, y + h // 2
        txt = compact(r.get("text", ""))
        if 45 <= cx <= 205 and 75 <= cy <= 705 and len(txt) >= 2:
            y_top = max(62, y - 34)
            yellow_badge = has_yellow_exclamation_badge(canvas, 225, y_top, 268, min(715, y + 18))
            tabs.append({"title": txt, "center": [cx, cy], "yellow_badge": yellow_badge})
        elif txt == "免费" and cx >= 240 and 280 <= cy <= 670:
            btn_box = (max(220, cx - 70), max(260, cy - 18), min(1265, cx + 70), min(685, cy + 18))
            if is_gold_yellow_button(canvas, btn_box):
                free_buttons.append({"center": [cx, cy], "box": list(btn_box)})
    tabs.sort(key=lambda item: item["center"][1])
    free_buttons.sort(key=lambda item: (item["center"][0], item["center"][1]))
    return {"shop_tabs": tabs, "free_buttons": free_buttons}


def _discover_season_sidebar(rows: list[dict], vehicles: Iterable[dict]) -> list[dict[str, Any]]:
    veh_tuple = tuple(vehicles)
    events: list[dict[str, Any]] = []
    for r in rows:
        if confidence(r) < 0.78:
            continue
        box = r.get("box")
        if not box or len(box) != 4:
            continue
        x, y, w, h = box
        cx, cy = x + w // 2, y + h // 2
        if not (35 <= cx <= 405 and 85 <= cy <= 595):
            continue
        txt = compact(r.get("text", ""))
        if txt in ("周末爆冲", "特殊赛事", "称霸模式", "狂飙寻宝", "寻宝"):
            raw_title = daily_screen.text_in(rows, (38, max(58, cy - 100), 408, cy - 8), 0.72)
            car = match_catalog_car(raw_title, veh_tuple) if veh_tuple else (raw_title or None)
            events.append({"kind": txt, "car": car or raw_title, "y": cy})
        elif "SP600" in txt.upper() or "车联" in txt:
            norm_car = txt.upper().replace("0WL", "OWL")
            events.append({"kind": "车联", "car": norm_car, "y": cy})
    return events


def _discover_missions_modal(canvas: np.ndarray, rows: list[dict]) -> tuple[str, dict[str, Any]]:
    text = merged(rows)
    if "章节0" in text or "完成任务以获得该奖励" in text or "距赛季结束剩余" in text:
        sub_id = "missions.season"
    elif "成就" in daily_screen.text_in(rows, (50, 165, 250, 235), 0.80):
        sub_id = "missions.achievements"
    elif "狂飙寻宝" in daily_screen.text_in(rows, (50, 165, 280, 235), 0.80):
        sub_id = "missions.treasure"
    else:
        sub_id = "missions.daily_goals"

    claim_rows: list[dict[str, Any]] = []
    toss_progress: list[int] | None = None
    go_event_pt: list[int] | None = None
    for r in rows:
        if confidence(r) < 0.80:
            continue
        box = r.get("box")
        if not box or len(box) != 4:
            continue
        x, y, w, h = box
        cx, cy = x + w // 2, y + h // 2
        txt = compact(r.get("text", ""))
        if txt == "领取" and confidence(r) >= 0.85 and 1020 <= cx <= 1215 and 170 <= cy <= 695:
            # Verify full-row or right-box gold-yellow highlight (never lime-green 前往 or white 跳过50/观看广告)
            btn_box = (max(960, cx - 75), max(155, cy - 22), min(1220, cx + 45), min(708, cy + 22))
            row_box = (430, max(155, cy - 28), 920, min(708, cy + 28))
            if is_gold_yellow_button(canvas, btn_box) or is_gold_yellow_button(canvas, row_box):
                label = daily_screen.text_in(rows, (415, max(155, cy - 45), 860, min(710, cy + 25)), 0.75)
                claim_rows.append({"center": [cx, cy], "label": label})
        elif txt == "投币" and 410 <= cx <= 580 and 180 <= cy <= 670:
            prog_txt = daily_screen.text_in(rows, (410, cy, 580, min(710, cy + 85)), 0.75)
            m_prog = re.search(r"(\d+)\s*/\s*(\d+)", prog_txt)
            if m_prog:
                toss_progress = [int(m_prog.group(1)), int(m_prog.group(2))]
        elif "立即前往赛事" in txt and 95 <= cx <= 390 and 590 <= cy <= 695:
            go_event_pt = [cx, cy]
    claim_rows.sort(key=lambda item: item["center"][1])
    disc: dict[str, Any] = {"claimable_missions": claim_rows}
    if sub_id == "missions.treasure":
        disc["toss_progress"] = toss_progress
        disc["go_event_point"] = go_event_pt
    return sub_id, disc


def identify_screen(
    frame: np.ndarray,
    rows: list[dict],
    *,
    root: Path | None = None,
    vehicles: Iterable[dict] | None = None,
) -> ScreenObservation:
    """Classify any 720p/1080p/ultrawide game frame into a canonical ``NavNode`` + discovery metadata."""
    if frame is None or getattr(frame, "shape", ())[:2] < (360, 640):
        return ScreenObservation("unknown")

    canvas, _vp = _normalize_720p(frame)
    home_tpl = navigation_template(Path(root)) if root is not None else None
    has_home = bool(home_tpl is not None and _home_icon(canvas, home_tpl)) or (
        # Fallback house icon check if root template not loaded
        float((canvas[14:46, 1236:1268].min(axis=2) >= 185).mean()) >= 0.22
        and not has_yellow_exclamation_badge(canvas, 1230, 5, 1275, 55)
        and daily_screen.text_in(rows, (1010, 4, 1205, 52), 0.75) != ""
        and float(canvas[14:46, 1236:1268].std()) >= 45.0
    )
    has_back = bool(_back_arrow(canvas))
    balances = read_balances(canvas, rows)
    text = merged(rows)

    raw_cross = find_modal_pink_close_x(canvas)
    # On Home tabs there is no back arrow at x=38 or Home icon at x=1249, so check actual top-bar highlight brightness
    top_bar_truly_dimmed = float(np.percentile(canvas[8:48, 50:1200], 99)) < 160.0
    modal_cross = (
        raw_cross
        if (raw_cross is not None and top_bar_truly_dimmed and not season_hero_art(canvas, rows, raw_cross))
        else None
    )

    badges = {
        "shop_free_pack": bool(
            "免费包" in daily_screen.text_in(rows, (995, 2, 1218, 56), 0.75)
            and is_gold_yellow_button(canvas, (1005, 8, 1205, 48))
        ),
        "daily_goals": is_gold_yellow_button(canvas, (392, 6, 468, 48)),
    }
    has_top_bar = balances is not None and not top_bar_truly_dimmed

    # 1. Pack / reward reveal screen (including Trade Coins conversion reveal)
    if (
        "你获得了这些奖励" in text
        or "点击任意位置跳过" in text
        or ("多余的卡牌将被兑换为红币" in text and not has_top_bar)
    ):
        return ScreenObservation(
            "reward.reveal",
            confidence=0.96,
            balances=balances,
            badges=badges,
        )

    # 2. Clipboard Missions modal (成就 / 每日目标 / 赛季任务 / 狂飙寻宝)
    top_tabs_txt = daily_screen.text_in(rows, (80, 82, 760, 152), 0.75)
    if ("每日目标" in top_tabs_txt or "赛季任务" in top_tabs_txt) and ("成就" in top_tabs_txt or "连环目标" in text or "章节01" in text):
        sub_id, disc = _discover_missions_modal(canvas, rows)
        close_pt = modal_cross or (1208, 150)
        return ScreenObservation(
            sub_id,
            confidence=0.95,
            modal_close_x=close_pt,
            balances=balances,
            badges=badges,
            discovered=disc,
        )

    # 2b. Shop Card Pack Preview / Claim Modal ("此包内可能包含的物品" + "掉落几率")
    if "此包内可能包含的物品" in text and "掉落几率" in text:
        close_pt = modal_cross or (1176, 114)
        modal_btn_txt = compact(daily_screen.text_in(rows, (465, 595, 785, 685), 0.72))
        modal_free_pt = None
        if modal_btn_txt == "免费":
            for r in rows:
                if confidence(r) >= 0.90 and compact(r.get("text", "")) == "免费":
                    pt = center(r.get("box"))
                    if pt and 470 <= pt[0] <= 780 and 595 <= pt[1] <= 685:
                        modal_free_pt = [int(round(pt[0])), int(round(pt[1]))]
                        break
        return ScreenObservation(
            "shop.pack_detail",
            confidence=0.96,
            modal_close_x=close_pt,
            balances=balances,
            badges=badges,
            discovered={
                "pack_title": daily_screen.text_in(rows, (40, 75, 420, 142), 0.80),
                "modal_free_point": modal_free_pt,
            },
        )

    # 3. Other dimmed promo / info modal with verified pink X
    if modal_cross is not None and 980 <= modal_cross[0] <= 1245 and 60 <= modal_cross[1] <= 265:
        return ScreenObservation(
            "modal.promo",
            confidence=0.90,
            modal_close_x=modal_cross,
            balances=balances,
            badges=badges,
        )

    # 4. Shop screen (左侧分类栏 + 卡牌包详情 / 免费福利 / 高级通行证 / 传奇商店)
    left_shop_txt = daily_screen.text_in(rows, (45, 70, 215, 705), 0.78)
    if (has_back or has_home) and sum(
        k in left_shop_txt for k in ("卡牌包", "每日超能包", "限时商品包", "狂飙寻宝", "传奇商店", "高级通行证", "专享特惠")
    ) >= 2:
        disc = _discover_shop_state(canvas, rows)
        return ScreenObservation(
            "shop.packs",
            confidence=0.96,
            has_top_bar=has_top_bar,
            has_home_icon=True,
            has_back_arrow=has_back,
            balances=balances,
            badges=badges,
            discovered=disc,
        )

    # 5. Legend Pass inner rewards track
    if (has_back or has_home) and (
        "使用传奇通行证解锁专属奖励" in text
        or ("传奇点数" in text and ("全部领取" in text or "购买级别" in text))
    ):
        claim_all_pt = None
        for r in rows:
            if confidence(r) >= 0.85 and compact(r.get("text", "")) == "全部领取":
                pt = center(r.get("box"))
                if pt and pt[0] >= 975 and pt[1] >= 625:
                    btn_box = (pt[0] - 80, pt[1] - 22, min(1260, pt[0] + 80), min(710, pt[1] + 22))
                    if is_gold_yellow_button(canvas, btn_box):
                        claim_all_pt = (int(round(pt[0])), int(round(pt[1])))
                        break
        return ScreenObservation(
            "pass.rewards",
            confidence=0.95,
            has_top_bar=has_top_bar,
            has_home_icon=True,
            has_back_arrow=has_back,
            balances=balances,
            badges=badges,
            discovered={"claim_all_point": list(claim_all_pt) if claim_all_pt else None},
        )

    # 6. Hall of Fame / Player Profile
    if (has_back or has_home) and "狂野之星" in text and ("玩家ID" in text or "每日比赛上限" in text):
        return ScreenObservation(
            "profile.hall_of_fame",
            confidence=0.94,
            has_top_bar=has_top_bar,
            has_home_icon=True,
            has_back_arrow=has_back,
            balances=balances,
            badges=badges,
        )

    # 7. Garage vehicle list / selection / detail
    if (has_back or has_home) and "车库等级" in text and "仓库" in text:
        return ScreenObservation(
            "garage.list",
            confidence=0.95,
            has_top_bar=has_top_bar,
            has_home_icon=True,
            has_back_arrow=has_back,
            balances=balances,
            badges=badges,
        )
    if has_back and "车辆选择" in daily_screen.text_in(rows, (35, 55, 260, 120), 0.80):
        return ScreenObservation(
            "car.list",
            confidence=0.93,
            has_top_bar=has_top_bar,
            has_home_icon=has_home,
            has_back_arrow=True,
            balances=balances,
            badges=badges,
        )
    if has_back and "TOUCHDRIVE" in text.upper() and any(k in text for k in ("开始", "继续", "升级", "性能分")):
        return ScreenObservation(
            "car.detail",
            confidence=0.92,
            has_top_bar=has_top_bar,
            has_home_icon=has_home,
            has_back_arrow=True,
            balances=balances,
            badges=badges,
        )

    # 8. Season Special Event / Domination / Weekend Rampage inner pages
    if has_back and "进程" in daily_screen.text_in(rows, (55, 75, 185, 138), 0.78):
        if "章节1" in text and "章节2" in text:
            return ScreenObservation(
                "season.domination_overview",
                confidence=0.95,
                has_top_bar=has_top_bar,
                has_home_icon=True,
                has_back_arrow=True,
                balances=balances,
                badges=badges,
            )
        if re.search(r"\d{1,3}/\d{2,4}条件", text):
            return ScreenObservation(
                "season.special_overview",
                confidence=0.95,
                has_top_bar=has_top_bar,
                has_home_icon=True,
                has_back_arrow=True,
                balances=balances,
                badges=badges,
            )
    if has_back and "俱乐部奖励" in text and "单人奖励" in text and "继续" in daily_screen.text_in(rows, (960, 615, 1250, 710), 0.80):
        return ScreenObservation(
            "season.special_stage",
            confidence=0.92,
            has_top_bar=has_top_bar,
            has_home_icon=True,
            has_back_arrow=True,
            balances=balances,
            badges=badges,
        )

    # 8b. Season Treasure Hunt ("狂飙寻宝" Monopoly-style board screen)
    if (has_back or has_home or has_top_bar) and (
        "获得特殊奖励还需" in text
        or ("准备就绪" in text and "完成的圈数" in text)
        or (re.search(r"\d{1,2}/\d{2}圈", text) and ("随机" in text or "准备就绪" in text or "任务" in text))
    ):
        ready = "准备就绪" in daily_screen.text_in(rows, (950, 340, 1270, 465), 0.75)
        rand_cnt_txt = daily_screen.text_in(rows, (1018, 238, 1122, 306), 0.72)
        sel_cnt_txt = daily_screen.text_in(rows, (1188, 238, 1275, 306), 0.72)
        m_rc = re.search(r"(\d+)", rand_cnt_txt)
        m_sc = re.search(r"(\d+)", sel_cnt_txt)
        rand_coins = int(m_rc.group(1)) if m_rc else None
        sel_coins = int(m_sc.group(1)) if m_sc else None

        lap_m = re.search(r"(\d{1,2}/\d{2})圈", text)
        toss_pt: list[int] | None = None
        left_btn_txt = compact(daily_screen.text_in(rows, (965, 485, 1122, 568), 0.65))
        if (
            "随机" in left_btn_txt
            and "获取" not in left_btn_txt
            and (rand_coins is None or rand_coins >= 1)
        ):
            for r in rows:
                if confidence(r) >= 0.72 and "随机" in compact(r.get("text", "")):
                    pt = center(r.get("box"))
                    if pt and 968 <= pt[0] <= 1120 and 485 <= pt[1] <= 568:
                        toss_pt = [int(round(pt[0])), int(round(pt[1]))]
                        break
        tasks_pt: list[int] | None = None
        for r in rows:
            if confidence(r) >= 0.80 and compact(r.get("text", "")) == "任务":
                pt = center(r.get("box"))
                if pt and 1030 <= pt[0] <= 1230 and 570 <= pt[1] <= 665:
                    tasks_pt = [int(round(pt[0])), int(round(pt[1]))]
                    break
        return ScreenObservation(
            "season.treasure_hunt",
            confidence=0.95,
            has_top_bar=has_top_bar,
            has_home_icon=True,
            has_back_arrow=has_back,
            balances=balances,
            badges=badges,
            discovered={
                "ready": ready,
                "random_coins": rand_coins,
                "select_coins": sel_coins,
                "lap_progress": lap_m.group(1) if lap_m else None,
                "random_toss_point": toss_pt,
                "tasks_button_point": tasks_pt or [1121, 610],
                "tasks_yellow_badge": has_yellow_exclamation_badge(canvas, 1210, 560, 1266, 612),
            },
        )

    # 9. Daily Events horizontal gallery strip
    if (has_back or has_home) and "精选奖励" in text and any(
        re.search(r"\d+天\d+小时|\d+小时\d+分", compact(r.get("text", "")))
        for r in rows
        if (pt := center(r.get("box"))) and pt[1] >= 450
    ):
        tiles = [
            compact(r.get("text", ""))
            for r in rows
            if confidence(r) >= 0.78 and (pt := center(r.get("box"))) and pt[1] >= 455
        ]
        return ScreenObservation(
            "daily.gallery",
            confidence=0.94,
            has_top_bar=has_top_bar,
            has_home_icon=True,
            has_back_arrow=has_back,
            balances=balances,
            badges=badges,
            discovered={"header_title": daily_screen.text_in(rows, (55, 195, 520, 275), 0.80), "tile_tokens": tiles[:12]},
        )

    # 10. Multiplayer & Duel inner lobbies
    if has_back and ("赛区" in text or "手套" in text or "对手" in text) and ("对决" in text or "挑战" in text or "资格赛" in text):
        return ScreenObservation(
            "duel.lobby",
            confidence=0.90,
            has_top_bar=has_top_bar,
            has_home_icon=has_home,
            has_back_arrow=True,
            balances=balances,
            badges=badges,
        )
    if has_back and is_mp_weekend_showdown(rows):
        return ScreenObservation(
            "mp.weekend_lobby",
            confidence=0.93,
            has_top_bar=has_top_bar,
            has_home_icon=has_home,
            has_back_arrow=True,
            balances=balances,
            badges=badges,
        )
    if has_back and "系列赛分数" in text and "我的排名" in text:
        node = "mp.trial_lobby" if "试驾挑战" in text else "mp.classic_lobby"
        return ScreenObservation(
            node,
            confidence=0.92,
            has_top_bar=has_top_bar,
            has_home_icon=has_home,
            has_back_arrow=True,
            balances=balances,
            badges=badges,
        )

    # 11. Home screen with 6 bottom tabs (occlusion-tolerant quorum >= 3 tabs!)
    tab_hits = _bottom_tab_hits(rows)
    if not has_back and len(tab_hits) >= 3:
        active = _active_home_tab_by_brightness(canvas)
        disc: dict[str, Any] = {"visible_bottom_tabs": sorted(tab_hits)}
        if active is None:
            if {"练习", "生涯"} <= {compact(r.get("text", "")) for r in rows if confidence(r) >= 0.80}:
                active = "home.single"
            elif "探索赛事" in text:
                active = "home.daily"
            elif "俱乐部赛季经验" in text or "达成里程碑" in text or "创建俱乐部" in text:
                active = "home.club"
            elif "世界系列赛" in text and "大师系列赛" in text:
                active = "home.multiplayer"
            elif any(k in text for k in ("周末爆冲", "特殊赛事", "称霸模式", "更多赛事")):
                active = "home.season"
            elif "查看" in daily_screen.text_in(rows, (950, 470, 1220, 565), 0.80):
                active = "home.pass"
            else:
                active = "home.unknown_tab"

        if active == "home.season":
            vehs = vehicles if vehicles is not None else (daily_screen.catalog(Path(root)) if root else ())
            disc["season_sidebar"] = _discover_season_sidebar(rows, vehs)
            disc["hero_title"] = daily_screen.text_in(rows, (440, 82, 920, 238), 0.78)
        elif active == "home.club":
            joined = ("俱乐部赛季经验" in text or "达成里程碑" in text) and not re.search(
                r"搜索俱乐部|创建俱乐部|加入俱乐部", text
            )
            claim_pt = None
            if joined and "达成里程碑" in text:
                for r in rows:
                    if confidence(r) >= 0.85 and compact(r.get("text", "")) == "领取":
                        pt = center(r.get("box"))
                        if pt and 955 <= pt[0] <= 1185 and 490 <= pt[1] <= 585:
                            if is_gold_yellow_button(canvas, (pt[0] - 80, pt[1] - 24, pt[0] + 80, pt[1] + 24)):
                                claim_pt = (int(round(pt[0])), int(round(pt[1])))
                                break
            disc["club_joined"] = joined
            disc["club_milestone_point"] = list(claim_pt) if claim_pt else None

        return ScreenObservation(
            active,
            confidence=0.96,
            has_top_bar=has_top_bar,
            has_bottom_tabs=True,
            has_home_icon=False,
            has_back_arrow=False,
            balances=balances,
            badges=badges,
            discovered=disc,
        )

    return ScreenObservation(
        "unknown",
        confidence=0.0,
        has_top_bar=has_top_bar,
        has_home_icon=has_home,
        has_back_arrow=has_back,
        modal_close_x=modal_cross,
        balances=balances,
        badges=badges,
    )


class NavGraph:
    """Shortest-path router over verified, zero-spend Asphalt 9 UI transitions."""

    def __init__(self) -> None:
        self.edges: list[NavEdge] = self._default_edges()

    @staticmethod
    def _default_edges() -> list[NavEdge]:
        edges: list[NavEdge] = []
        # 1. Home bottom-tab switching between all 6 Home tabs
        for dst_tab, pt in HOME_TAB_COORDS_720P.items():
            edges.append(
                NavEdge(
                    edge_id=f"switch_tab:{dst_tab}",
                    src="home.*",
                    dst=dst_tab,
                    kind="tap",
                    target_720p=pt,
                    anchor="center",
                    cost=1.0,
                    note=f"切换主页底栏至 {CANONICAL_NODES[dst_tab].title_zh}",
                )
            )
        # 2. Global top-bar shortcuts from any unobstructed screen with top bar
        for dst_node, pt in TOP_BAR_COORDS_720P.items():
            anchor = "left" if pt[0] < 480 else "right"
            edges.append(
                NavEdge(
                    edge_id=f"top_bar:{dst_node}",
                    src="@has_top_bar",
                    dst=dst_node,
                    kind="tap",
                    target_720p=pt,
                    anchor=anchor,
                    cost=1.4,
                    note=f"顶栏进入 {CANONICAL_NODES[dst_node].title_zh}",
                )
            )
        # 3. Universal return to Home via top-right Home house icon
        edges.append(
            NavEdge(
                edge_id="escape:home_icon",
                src="@has_home_icon",
                dst="home.unknown_tab",
                kind="home_icon",
                target_720p=(1255, 34),
                anchor="right",
                cost=1.5,
                note="右上角主页按钮返回大厅",
            )
        )
        # 4. Modal pink close X returns to underlying Home / screen
        edges.append(
            NavEdge(
                edge_id="escape:close_modal",
                src="@has_modal_close",
                dst="home.unknown_tab",
                kind="close_modal",
                target_720p=None,
                anchor="center",
                cost=0.9,
                note="关闭弹窗右上角粉色 X",
            )
        )
        # 5. Sub-page entries from specific Home tabs / modals
        edges.extend(
            [
                NavEdge(
                    edge_id="enter:pass.rewards",
                    src="home.pass",
                    dst="pass.rewards",
                    kind="tap",
                    target_720p=(1060, 512),
                    anchor="center",
                    cost=1.6,
                    note="传奇通行证主页点击查看",
                ),
                NavEdge(
                    edge_id="enter:daily.gallery",
                    src="home.daily",
                    dst="daily.gallery",
                    kind="tap",
                    target_720p=(1018, 535),
                    anchor="center",
                    cost=1.6,
                    note="每日赛事点击探索赛事",
                ),
                NavEdge(
                    edge_id="missions_tab:achievements",
                    src="missions.*",
                    dst="missions.achievements",
                    kind="tap",
                    target_720p=(144, 110),
                    anchor="center",
                    cost=0.8,
                ),
                NavEdge(
                    edge_id="missions_tab:daily_goals",
                    src="missions.*",
                    dst="missions.daily_goals",
                    kind="tap",
                    target_720p=(311, 110),
                    anchor="center",
                    cost=0.8,
                ),
                NavEdge(
                    edge_id="missions_tab:season",
                    src="missions.*",
                    dst="missions.season",
                    kind="tap",
                    target_720p=(478, 110),
                    anchor="center",
                    cost=0.8,
                ),
                NavEdge(
                    edge_id="missions_tab:treasure",
                    src="missions.*",
                    dst="missions.treasure",
                    kind="tap",
                    target_720p=(647, 110),
                    anchor="center",
                    cost=0.8,
                ),
                NavEdge(
                    edge_id="enter:season.treasure_hunt",
                    src="missions.treasure",
                    dst="season.treasure_hunt",
                    kind="tap",
                    target_720p=(253, 646),
                    anchor="center",
                    cost=1.2,
                    note="狂飙寻宝任务页点击立即前往赛事",
                ),
                NavEdge(
                    edge_id="open:missions.treasure_from_board",
                    src="season.treasure_hunt",
                    dst="missions.treasure",
                    kind="tap",
                    target_720p=(1121, 610),
                    anchor="center",
                    cost=1.0,
                    note="狂飙寻宝棋盘页点击任务",
                ),
            ]
        )
        return edges

    def _applicable_edges(self, state_id: str, obs: ScreenObservation | None = None) -> list[NavEdge]:
        is_initial = obs is not None and state_id == obs.node_id
        is_home = state_id.startswith("home.")
        is_missions = state_id.startswith("missions.")
        has_top = (
            obs.has_top_bar
            if is_initial
            else (
                is_home
                or state_id
                in (
                    "shop.packs",
                    "garage.list",
                    "daily.gallery",
                    "pass.rewards",
                    "profile.hall_of_fame",
                    "season.treasure_hunt",
                )
            )
        )
        has_home_btn = (
            obs.has_home_icon
            if is_initial
            else state_id in (
                "shop.packs",
                "garage.list",
                "profile.hall_of_fame",
                "pass.rewards",
                "daily.gallery",
                "season.special_overview",
                "season.special_stage",
                "season.domination_overview",
                "season.treasure_hunt",
            )
        )
        has_modal_x = (
            (obs.modal_close_x is not None)
            if is_initial
            else (is_missions or state_id in ("modal.promo", "shop.pack_detail"))
        )

        out: list[NavEdge] = []
        for e in self.edges:
            if e.dst == state_id:
                continue
            if e.src == state_id:
                out.append(e)
            elif e.src == "home.*" and is_home:
                out.append(e)
            elif e.src == "missions.*" and is_missions:
                out.append(e)
            elif e.src == "@has_top_bar" and has_top:
                out.append(e)
            elif e.src == "@has_home_icon" and has_home_btn:
                out.append(e)
            elif e.src == "@has_modal_close" and has_modal_x:
                out.append(e)
        return out

    def plan_route(
        self,
        current: ScreenObservation | str,
        target_node: str,
    ) -> list[NavEdge] | None:
        """Compute minimum-cost zero-spend navigation path from ``current`` to ``target_node``."""
        obs = current if isinstance(current, ScreenObservation) else None
        start_id = current.node_id if isinstance(current, ScreenObservation) else str(current)
        if start_id == target_node or (target_node == "home.*" and start_id.startswith("home.")):
            return []

        pq: list[tuple[float, int, str, list[NavEdge]]] = [(0.0, 0, start_id, [])]
        best_cost: dict[str, float] = {start_id: 0.0}
        seq = 0
        while pq:
            cost, _tie, node, path = heapq.heappop(pq)
            if node == target_node or (target_node == "home.*" and node.startswith("home.")):
                return path
            if cost > best_cost.get(node, float("inf")) + 1e-6:
                continue
            for edge in self._applicable_edges(node, obs if not path else None):
                nxt = edge.dst
                ncost = cost + edge.cost
                if ncost + 1e-6 < best_cost.get(nxt, float("inf")):
                    best_cost[nxt] = ncost
                    seq += 1
                    heapq.heappush(pq, (ncost, seq, nxt, [*path, edge]))
        return None


class NavIndexStore:
    """Persists sanitized navigation topology and discovered rotating events to ``debug/nav_index/``."""

    REL_PATH = "debug/nav_index/latest_index.json"

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.path = self.root / self.REL_PATH
        self.doc: dict[str, Any] = self._load_or_init()

    def _load_or_init(self) -> dict[str, Any]:
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and loaded.get("schema_version") == 1:
                    return loaded
            except (OSError, ValueError):
                pass
        return {
            "schema_version": 1,
            "updated_at": None,
            "canonical_node_count": len(CANONICAL_NODES),
            "visited_nodes": {},
            "verified_transitions": {},
            "rotating_catalog": {
                "season_events": [],
                "daily_gallery_headers": [],
                "shop_tabs": [],
                "club_joined": None,
                "active_badges": {},
            },
        }

    def record_observation(self, obs: ScreenObservation) -> None:
        now_iso = datetime.now().isoformat(timespec="seconds")
        self.doc["updated_at"] = now_iso
        if obs.node_id != "unknown":
            meta = CANONICAL_NODES.get(obs.node_id)
            entry = self.doc["visited_nodes"].setdefault(
                obs.node_id,
                {
                    "title_zh": meta.title_zh if meta else obs.node_id,
                    "category": meta.category if meta else "unknown",
                    "visits": 0,
                    "has_top_bar": obs.has_top_bar,
                    "has_home_icon": obs.has_home_icon,
                    "has_back_arrow": obs.has_back_arrow,
                },
            )
            entry["visits"] = int(entry.get("visits", 0)) + 1
            entry["last_seen"] = now_iso
            entry["has_top_bar"] = bool(entry.get("has_top_bar") or obs.has_top_bar)
            entry["has_home_icon"] = bool(entry.get("has_home_icon") or obs.has_home_icon)
            entry["has_back_arrow"] = bool(entry.get("has_back_arrow") or obs.has_back_arrow)

        cat = self.doc["rotating_catalog"]
        if obs.badges:
            cat["active_badges"].update({k: bool(v) for k, v in obs.badges.items()})
        if "season_sidebar" in obs.discovered:
            existing = {(e.get("kind"), e.get("car")) for e in cat["season_events"]}
            for item in obs.discovered["season_sidebar"]:
                key = (item.get("kind"), item.get("car"))
                if key not in existing and item.get("car"):
                    cat["season_events"].append({"kind": item["kind"], "car": item["car"]})
                    existing.add(key)
        if "shop_tabs" in obs.discovered:
            by_title = {t["title"]: t for t in cat["shop_tabs"] if isinstance(t, dict) and "title" in t}
            for t in obs.discovered["shop_tabs"]:
                by_title[t["title"]] = {"title": t["title"], "yellow_badge": bool(t.get("yellow_badge"))}
            cat["shop_tabs"] = list(by_title.values())
        if "header_title" in obs.discovered and obs.discovered["header_title"]:
            hdr = obs.discovered["header_title"]
            if hdr not in cat["daily_gallery_headers"]:
                cat["daily_gallery_headers"].append(hdr)
        if "club_joined" in obs.discovered:
            cat["club_joined"] = bool(obs.discovered["club_joined"])

    def record_transition(self, src_id: str, edge_id: str, dst_id: str, elapsed_ms: int) -> None:
        key = f"{src_id}--[{edge_id}]-->{dst_id}"
        rec = self.doc["verified_transitions"].setdefault(
            key, {"from": src_id, "edge": edge_id, "to": dst_id, "count": 0, "avg_ms": elapsed_ms}
        )
        cnt = int(rec.get("count", 0)) + 1
        prev_avg = float(rec.get("avg_ms", elapsed_ms))
        rec["count"] = cnt
        rec["avg_ms"] = int(round(prev_avg + (elapsed_ms - prev_avg) / cnt))
        rec["last_verified"] = datetime.now().isoformat(timespec="seconds")

    def save(self) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return self.path


class NavExplorer:
    """Safe, two-frame-confirmed, zero-spend random/guided navigation walker."""

    SAFE_WALK_TARGETS: tuple[str, ...] = (
        "home.season",
        "home.daily",
        "daily.gallery",
        "home.multiplayer",
        "home.club",
        "home.single",
        "home.pass",
        "pass.rewards",
        "missions.daily_goals",
        "shop.packs",
        "garage.list",
    )

    def __init__(
        self,
        port,
        root: Path,
        *,
        ocr_fn=None,
        sleep_fn=None,
        stop_check=None,
    ) -> None:
        self.port = port
        self.ocr_fn = ocr_fn or (lambda img: port.ocr(img, (0, 0, 1280, 720)))
        self.root = Path(root)
        self.sleep = sleep_fn or port.sleep
        self.stop_check = stop_check or port.stopping
        self.graph = NavGraph()
        self.store = NavIndexStore(self.root)
        self.vehicles = daily_screen.catalog(self.root)
        self.floor_balances: tuple[int, int] | None = None

    def observe(self) -> tuple[np.ndarray, list[dict], ScreenObservation]:
        frame = self.port.capture()
        canvas, _vp = _normalize_720p(frame)
        rows = self.ocr_fn(canvas)
        obs = identify_screen(frame, rows, root=self.root, vehicles=self.vehicles)
        if obs.balances is not None:
            if self.floor_balances is None:
                self.floor_balances = obs.balances
            else:
                if obs.balances[0] < self.floor_balances[0] or obs.balances[1] < self.floor_balances[1]:
                    raise RuntimeError(
                        f"nav_balance_decreased: {self.floor_balances} -> {obs.balances}"
                    )
                self.floor_balances = (
                    max(self.floor_balances[0], obs.balances[0]),
                    max(self.floor_balances[1], obs.balances[1]),
                )
        self.store.record_observation(obs)
        return frame, rows, obs

    def execute_edge(self, edge: NavEdge) -> ScreenObservation:
        if self.stop_check():
            raise RuntimeError("stopped")
        frame1, rows1, obs1 = self.observe()
        if CRITICAL.search(merged(rows1)):
            raise RuntimeError("critical_popup_blocked")
        self.sleep(0.32)
        _frame2, _rows2, obs2 = self.observe()
        if obs1.node_id != obs2.node_id:
            return obs2

        if edge.kind == "close_modal":
            if obs2.modal_close_x is None:
                return obs2
            tx, ty = obs2.modal_close_x
            anchor = "center"
        elif edge.target_720p is not None:
            tx, ty = edge.target_720p
            anchor = edge.anchor
        else:
            return obs2

        t0 = time.monotonic()
        self.port.tap(tx, ty, anchor=anchor)
        self.sleep(1.8)
        for _ in range(6):
            frame_after, _rows_after, obs_after = self.observe()
            if frame_after.mean() > 12 and obs_after.node_id != "unknown":
                break
            self.sleep(0.45)
        elapsed_ms = int(round((time.monotonic() - t0) * 1000))
        self.store.record_transition(obs2.node_id, edge.edge_id, obs_after.node_id, elapsed_ms)
        self.store.save()
        return obs_after

    def navigate_to(self, target_node: str, *, max_hops: int = 5) -> ScreenObservation:
        for _ in range(max_hops):
            if self.stop_check():
                raise RuntimeError("stopped")
            _f, _r, obs = self.observe()
            if obs.node_id == target_node or (target_node == "home.*" and obs.is_home):
                self.store.save()
                return obs
            if (
                obs.node_id in ("modal.promo", "shop.pack_detail")
                and target_node != obs.node_id
                and obs.modal_close_x is not None
            ):
                self.execute_edge(
                    NavEdge("escape:close_modal", "@has_modal_close", "home.unknown_tab", "close_modal")
                )
                continue
            plan = self.graph.plan_route(obs, target_node)
            if not plan:
                break
            self.execute_edge(plan[0])
        _f, _r, final_obs = self.observe()
        self.store.save()
        return final_obs

    def random_walk(self, *, steps: int = 6, seed: int | None = None) -> dict[str, Any]:
        """Perform a bounded, zero-spend random walk prioritizing unvisited canonical screens."""
        rng = random.Random(seed)
        visited_sequence: list[str] = []
        _f, _r, obs = self.observe()
        visited_sequence.append(obs.node_id)

        for _ in range(max(1, steps)):
            if self.stop_check():
                break
            seen_counts = {
                nid: int(self.store.doc["visited_nodes"].get(nid, {}).get("visits", 0))
                for nid in self.SAFE_WALK_TARGETS
            }
            candidates = [nid for nid in self.SAFE_WALK_TARGETS if nid != obs.node_id]
            min_v = min(seen_counts[nid] for nid in candidates)
            least_visited = [nid for nid in candidates if seen_counts[nid] == min_v]
            goal = rng.choice(least_visited)
            obs = self.navigate_to(goal, max_hops=4)
            visited_sequence.append(obs.node_id)
            if obs.node_id == "home.season":
                # Index both top and bottom of the Season left sidebar safely
                self.port.swipe(210, 200, 210, 540, 420, anchor="center")
                self.sleep(1.0)
                _f, _r, obs = self.observe()
                self.port.swipe(210, 520, 210, 180, 480, anchor="center")
                self.sleep(1.1)
                _f, _r, obs = self.observe()

        # Park cleanly back on Home at the end of a walk
        obs = self.navigate_to("home.*", max_hops=3)
        visited_sequence.append(obs.node_id)
        self.store.save()
        return {
            "visited_sequence": visited_sequence,
            "indexed_node_count": len(self.store.doc["visited_nodes"]),
            "verified_transition_count": len(self.store.doc["verified_transitions"]),
            "rotating_catalog": self.store.doc["rotating_catalog"],
            "index_path": str(self.store.path),
        }
