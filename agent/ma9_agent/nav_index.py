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
        NavNode("modal.account_conflict", "系统弹窗·异地登录顶号", "modal"),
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
    "missions.daily_goals": (440, 27),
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
    v_anchor: str = "top"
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
    # Live screen-space [x, y] anchors extracted via OCR / template / icon-cluster detection
    # (preferred over fallback 720p coordinates during navigation execution).
    anchors: dict[str, list[int]] = field(default_factory=dict)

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


def _box_center(box, canvas: np.ndarray | None = None) -> tuple[float, float] | None:
    if canvas is not None and getattr(canvas, "ndim", 0) >= 2:
        ch, cw = int(canvas.shape[0]), int(canvas.shape[1])
        return center(box, max_width=max(1280, cw), max_height=max(720, ch))
    return center(box, max_width=2560, max_height=1440)


def _bottom_tab_anchors(rows: list[dict], canvas_height: int = 720, canvas_width: int = 1280) -> dict[str, list[int]]:
    """Extract live OCR centers for all visible Home bottom tabs (handles two-line Chinese labels)."""
    buckets: dict[str, list[tuple[float, float]]] = {}
    y_min = max(595, int(canvas_height) - 116)
    y_max = int(canvas_height) + 4
    mw, mh = max(1280, int(canvas_width)), max(720, int(canvas_height))
    for r in rows:
        if confidence(r) < 0.78:
            continue
        pt = center(r.get("box"), max_width=mw, max_height=mh)
        if not pt or not (y_min <= pt[1] <= y_max):
            continue
        t = compact(r.get("text", ""))
        if any(k in t for k in ("通行证", "传奇")):
            buckets.setdefault("home.pass", []).append(pt)
        if "赛季" in t:
            buckets.setdefault("home.season", []).append(pt)
        if "每日" in t:
            buckets.setdefault("home.daily", []).append(pt)
        if "多人" in t or ("游戏" == t and 650 <= pt[0] <= 870):
            buckets.setdefault("home.multiplayer", []).append(pt)
        if "俱乐部" in t:
            buckets.setdefault("home.club", []).append(pt)
        if "单人" in t or ("模式" == t and pt[0] >= 1070):
            buckets.setdefault("home.single", []).append(pt)
    out: dict[str, list[int]] = {}
    for tab_id, pts in buckets.items():
        cx = int(round(sum(p[0] for p in pts) / len(pts)))
        cy = int(round(sum(p[1] for p in pts) / len(pts)))
        out[tab_id] = [cx, cy]
    return out


def _bottom_tab_hits(rows: list[dict], canvas_height: int = 720, canvas_width: int = 1280) -> set[str]:
    return set(_bottom_tab_anchors(rows, canvas_height=canvas_height, canvas_width=canvas_width).keys())


# Canonical CN Asphalt 9 Shop left-sidebar category labels (excluding Home bottom tabs)
SHOP_EXCLUSIVE_TABS: tuple[str, ...] = (
    "高级通行证",
    "新手专属",
    "限时钜惠",
    "热销",
    "每日超能包",
    "限时商品包",
    "卡牌包",
    "多人游戏",
    "对决",
    "专享特惠",
    "传奇商店",
    "外观自定义",
    "货币",
    "每日特惠",
    "免费福利",
    "精选特惠",
    "超值特惠",
    "点券",
    "车库包",
    "特惠包",
)
SHOP_SHARED_TABS: tuple[str, ...] = (
    "狂飙寻宝",
    "特殊赛事",
    "车手联会",
)


def _detect_back_arrow(canvas: np.ndarray) -> bool:
    """Detect top-left ``<`` back arrow, tolerating minor 1-8px SurfaceFlinger pillarbox/cutout shifts."""
    if _back_arrow(canvas):
        return True
    ch, cw = int(canvas.shape[0]), int(canvas.shape[1])
    if ch < 56 or cw < 80:
        return False
    # Check small horizontal shifts (e.g. 1-8px black pillarbox when mirroring 3040x1904 into 1280x800)
    for dx in (1, 2, 3, 4, 6, 8):
        corner = canvas[:48, dx : dx + 58]
        if corner.shape[0] < 48 or corner.shape[1] < 58:
            continue
        if (corner.min(axis=2) > 210).mean() > 0.84 and all(
            (corner[y : y + 5, x : x + 5].max(axis=2) < 115).mean() > 0.16
            for x, y in ((31, 27), (41, 15), (41, 39))
        ):
            return True
    return False


def _detect_home_icon(
    canvas: np.ndarray,
    rows: list[dict],
    home_tpl: np.ndarray | None,
    *,
    has_balances: bool = False,
) -> bool:
    """Detect top-right Home house icon, tolerating minor pillarbox/safe-inset shifts."""
    if home_tpl is not None and _home_icon(canvas, home_tpl):
        return True
    ch, cw = int(canvas.shape[0]), int(canvas.shape[1])
    if ch < 60 or cw < 100:
        return False
    if home_tpl is not None:
        x0 = max(0, cw - 72)
        region = canvas[:60, x0:cw]
        th, tw = home_tpl.shape[:2]
        if region.shape[0] >= th and region.shape[1] >= tw:
            _, score, _, (mx, my) = cv2.minMaxLoc(cv2.matchTemplate(region, home_tpl, cv2.TM_CCOEFF_NORMED))
            if (
                score >= 0.90
                and 0 <= mx <= max(18, region.shape[1] - tw)
                and 2 <= my <= 12
                and float(cv2.absdiff(region[my : my + th, mx : mx + tw], home_tpl).mean()) < 20.0
            ):
                return True
    patch = canvas[14:46, max(0, cw - 46) : max(1, cw - 10)]
    if patch.size == 0:
        return False
    has_top_right_cue = has_balances or daily_screen.text_in(rows, (cw - 280, 2, cw - 65, 56), 0.72) != ""
    return bool(
        float((patch.min(axis=2) >= 185).mean()) >= 0.22
        and not has_yellow_exclamation_badge(canvas, cw - 52, 5, cw - 4, 55)
        and has_top_right_cue
        and float(patch.std()) >= 42.0
    )


def _locate_top_bar_anchors(
    canvas: np.ndarray,
    rows: list[dict],
    *,
    has_home: bool,
    has_back: bool,
    top_bar_dimmed: bool,
) -> dict[str, list[int]]:
    """Dynamically locate live top-bar targets without hardcoded pixel assumptions."""
    anchors: dict[str, list[int]] = {}
    if top_bar_dimmed:
        return anchors
    ch, cw = int(canvas.shape[0]), int(canvas.shape[1])

    # 1. Shop button from live OCR ("免费包" / "全新促销" / "商店" / "商城")
    for r in rows:
        if confidence(r) < 0.72:
            continue
        pt = _box_center(r.get("box"), canvas)
        if not pt or not (cw - 320 <= pt[0] <= cw - 55 and 2 <= pt[1] <= 58):
            continue
        t = compact(r.get("text", ""))
        if any(k in t for k in ("免费包", "全新促销", "商店", "商城")):
            anchors["shop.packs"] = [int(round(pt[0])), int(round(pt[1]))]
            break

    # 2. Garage counter from live OCR ("295" / "222" in top-left)
    for r in rows:
        if confidence(r) < 0.80:
            continue
        pt = _box_center(r.get("box"), canvas)
        if not pt or not (50 <= pt[0] <= 230 and 4 <= pt[1] <= 52):
            continue
        if re.fullmatch(r"\d{1,4}", compact(r.get("text", ""))):
            anchors["garage.list"] = [int(round(pt[0])), int(round(pt[1]))]
            break

    # 3. Missions clipboard & Profile icons via live bright-icon cluster scan in top bar.
    #    Use max-channel luma (>=190) OR pure-white (>=175) so glowing gold-yellow icons
    #    (where B channel is ~0 when notification glow is active) are ALWAYS located!
    bar = canvas[8:48, :, :]
    bright = ((bar.min(axis=2) >= 175) | (bar.max(axis=2) >= 190)).mean(axis=0)
    clusters: list[tuple[int, int, int]] = []
    in_s, s0 = False, 0
    for x, v in enumerate(bright):
        if v > 0.08 and not in_s:
            in_s, s0 = True, x
        elif v <= 0.08 and in_s:
            in_s = False
            if x - s0 >= 8:
                clusters.append((s0, x, (s0 + x) // 2))
    if in_s and len(bright) - s0 >= 8:
        clusters.append((s0, len(bright), (s0 + len(bright)) // 2))

    # Rightmost icon cluster in [385..495] is the Missions clipboard icon (428 on Home, 440-448 on sub-pages)
    mission_cands = [c for c in clusters if 385 <= c[2] <= 495 and (c[1] - c[0]) <= 95]
    if mission_cands:
        anchors["missions.daily_goals"] = [int(mission_cands[-1][2]), 27]

    # Hall of Fame / Profile icon sits immediately left of Missions (around x in [295..384])
    profile_cands = [c for c in clusters if 295 <= c[2] <= 384 and (c[1] - c[0]) <= 85]
    if profile_cands:
        anchors["profile.hall_of_fame"] = [int(profile_cands[-1][2]), 27]

    # 4. Home house icon center when visible inside canvas at top-right
    if has_home:
        home_cands = [c for c in clusters if c[2] >= cw - 65]
        if home_cands:
            anchors["escape:home_icon"] = [int(home_cands[-1][2]), 28]

    # 5. Top-left `<` back arrow anchor when detected
    if has_back:
        anchors["escape:back_arrow"] = [38, 28]
    return anchors


def _active_home_tab_by_brightness(
    canvas_720p: np.ndarray,
    bottom_anchors: dict[str, list[int]] | None = None,
) -> str | None:
    """In Asphalt 9 Home, the active bottom tab tile has a bright white fill (mean > 195)."""
    ch, cw = int(canvas_720p.shape[0]), int(canvas_720p.shape[1])
    y0, y1 = max(0, ch - 78), max(1, ch - 14)
    best_tab, best_score = None, 0.0
    for tab_id, (fallback_cx, _cy) in HOME_TAB_COORDS_720P.items():
        cx = int(bottom_anchors[tab_id][0]) if (bottom_anchors and tab_id in bottom_anchors) else fallback_cx
        patch = canvas_720p[y0:y1, max(0, cx - 70) : min(cw, cx + 70)]
        if patch.size == 0:
            continue
        white_ratio = float((patch.min(axis=2) >= 210).mean())
        if white_ratio >= 0.32 and white_ratio > best_score:
            best_score = white_ratio
            best_tab = tab_id
    return best_tab


def _is_active_shop_tab_glyph(canvas: np.ndarray, x: int, y: int, w: int, h: int) -> tuple[bool, float]:
    """Detect active Shop left-sidebar tab by its physical gold-yellow glyph color (R-B >= 45, G-B >= 35)."""
    ch, cw = int(canvas.shape[0]), int(canvas.shape[1])
    x0, y0 = max(0, int(x)), max(0, int(y))
    x1, y1 = min(cw, int(x + w)), min(ch, int(y + h))
    if x1 <= x0 + 2 or y1 <= y0 + 2:
        return False, 0.0
    patch = canvas[y0:y1, x0:x1]
    flat = patch.reshape(-1, 3)
    k = min(30, flat.shape[0])
    top_k = flat[np.argsort(flat.max(axis=1))[-k:]]
    b, g, r = top_k.mean(axis=0)
    rb = float(r - b)
    gb = float(g - b)
    return bool(rb >= 45.0 and gb >= 35.0 and r >= 150.0), rb


def _discover_shop_state(canvas: np.ndarray, rows: list[dict]) -> dict[str, Any]:
    ch, cw = int(canvas.shape[0]), int(canvas.shape[1])
    eh = max(0, ch - 720)
    tabs: list[dict[str, Any]] = []
    free_buttons: list[dict[str, Any]] = []
    best_active_title: str | None = None
    best_active_score = 0.0
    for r in rows:
        conf = confidence(r)
        if conf < 0.68:
            continue
        box = r.get("box")
        if not box or len(box) != 4:
            continue
        x, y, w, h = (int(round(v)) for v in box)
        cx, cy = x + w // 2, y + h // 2
        txt = compact(r.get("text", ""))
        if 25 <= cx <= 235 and 60 <= cy <= ch - 6 and len(txt) >= 2:
            y_top = max(56, y - 42)
            yellow_badge = has_yellow_exclamation_badge(canvas, 205, y_top, min(cw - 4, 275), min(ch - 2, y + 22))
            is_active, act_score = _is_active_shop_tab_glyph(canvas, x, y, w, h)
            if is_active and act_score > best_active_score:
                best_active_score = act_score
                best_active_title = txt
            tabs.append(
                {
                    "title": txt,
                    "center": [cx, cy],
                    "yellow_badge": yellow_badge,
                    "active": is_active,
                }
            )
        elif conf >= 0.78 and txt == "免费" and cx >= 230 and 240 <= cy <= ch - 12:
            # Tight +/-40px box clamped right of left sidebar (x>=250) so partially visible edge cards never sample dark navy
            x_left = max(250, cx - 40)
            x_right = min(cw - 10, max(x_left + 12, cx + 40))
            btn_box = (x_left, max(225, cy - 16), x_right, min(ch - 10, cy + 16))
            if is_gold_yellow_button(canvas, btn_box):
                free_buttons.append({"center": [cx, cy], "box": list(btn_box)})
    tabs.sort(key=lambda item: item["center"][1])
    if best_active_title is not None:
        for item in tabs:
            item["active"] = item["title"] == best_active_title
    free_buttons.sort(key=lambda item: (item["center"][0], item["center"][1]))
    return {
        "shop_tabs": tabs,
        "active_tab": best_active_title,
        "free_buttons": free_buttons,
    }


def _discover_season_sidebar(rows: list[dict], vehicles: Iterable[dict], *, extra_h: int = 0) -> list[dict[str, Any]]:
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
        if not (35 <= cx <= 405 and 85 <= cy <= 595 + extra_h):
            continue
        txt = compact(r.get("text", ""))
        if txt in ("周末爆冲", "特殊赛事", "称霸模式", "狂飙寻宝", "寻宝"):
            norm_kind = "狂飙寻宝" if txt == "寻宝" else txt
            y_top_offset = 125 if txt == "寻宝" else 100
            raw_title = daily_screen.text_in(rows, (38, max(58, cy - y_top_offset), 408, cy - (26 if txt == "寻宝" else 8)), 0.72)
            car = match_catalog_car(raw_title, veh_tuple) if veh_tuple else (raw_title or None)
            events.append({"kind": norm_kind, "car": car or raw_title, "y": cy})
        elif "SP600" in txt.upper() or "车联" in txt:
            norm_car = txt.upper().replace("0WL", "OWL")
            events.append({"kind": "车联", "car": norm_car, "y": cy})
    return events


def _extract_mission_tabs(canvas: np.ndarray, rows: list[dict]) -> dict[str, list[int]]:
    """Locate live OCR centers of the 4 Missions modal top tabs (成就 / 每日目标 / 赛季任务 / 狂飙寻宝)."""
    ch = int(canvas.shape[0])
    eh = max(0, ch - 720)
    y_max = 185 + eh // 2
    tabs: dict[str, list[int]] = {}
    for r in rows:
        if confidence(r) < 0.65:
            continue
        pt = _box_center(r.get("box"), canvas)
        if not pt or not (40 <= pt[0] <= 840 and 60 <= pt[1] <= y_max):
            continue
        txt = compact(r.get("text", ""))
        if txt == "成就" or ("成就" in txt and len(txt) <= 4):
            tabs.setdefault("missions.achievements", [int(round(pt[0])), int(round(pt[1]))])
        elif txt == "每日目标" or ("每日目标" in txt and len(txt) <= 6):
            tabs.setdefault("missions.daily_goals", [int(round(pt[0])), int(round(pt[1]))])
        elif txt == "赛季任务" or ("赛季任务" in txt and len(txt) <= 6):
            tabs.setdefault("missions.season", [int(round(pt[0])), int(round(pt[1]))])
        elif txt in ("狂飙寻宝", "寻宝") or ("狂飙寻宝" in txt and len(txt) <= 6):
            tabs.setdefault("missions.treasure", [int(round(pt[0])), int(round(pt[1]))])
    return tabs


def _active_mission_tab_by_brightness(canvas: np.ndarray, mission_tabs: dict[str, list[int]]) -> str | None:
    """Tie-breaker: active tab in the Missions modal header has higher bright fill than inactive dark tabs."""
    ch, cw = int(canvas.shape[0]), int(canvas.shape[1])
    best_id: str | None = None
    best_score = 0.0
    for tab_id, (cx, cy) in mission_tabs.items():
        x0, x1 = max(0, cx - 55), min(cw, cx + 55)
        y0, y1 = max(0, cy - 16), min(ch, cy + 16)
        if x1 <= x0 or y1 <= y0:
            continue
        patch = canvas[y0:y1, x0:x1]
        bright_ratio = float((patch.min(axis=2) >= 190).mean())
        if bright_ratio > best_score:
            best_score = bright_ratio
            best_id = tab_id
    return best_id if best_score >= 0.25 else None


def _discover_missions_modal(
    canvas: np.ndarray,
    rows: list[dict],
    *,
    mission_tabs: dict[str, list[int]] | None = None,
) -> tuple[str, dict[str, Any]]:
    ch = int(canvas.shape[0])
    eh = max(0, ch - 720)
    dy = eh // 2
    tabs = mission_tabs if mission_tabs is not None else _extract_mission_tabs(canvas, rows)
    text = merged(rows)
    left_heading = daily_screen.text_in(rows, (40, 155, 360, 255 + eh), 0.72)

    if (
        re.search(r"章节\s*0?\d", text)
        or "完成任务以获得该奖励" in text
        or "距赛季结束剩余" in text
        or "赛季任务" in left_heading
    ):
        sub_id = "missions.season"
    elif "狂飙寻宝" in left_heading or "完成狂飙寻宝任务" in text:
        sub_id = "missions.treasure"
    elif "每日目标" in left_heading or "完成每日目标" in text:
        sub_id = "missions.daily_goals"
    elif "成就" in left_heading:
        sub_id = "missions.achievements"
    else:
        sub_id = _active_mission_tab_by_brightness(canvas, tabs) or "missions.daily_goals"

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
        if txt == "领取" and confidence(r) >= 0.85 and 1020 <= cx <= 1215 and 170 <= cy <= 695 + eh:
            # Verify full-row or right-box gold-yellow highlight (never lime-green 前往 or white 跳过50/观看广告)
            btn_box = (max(960, cx - 75), max(155, cy - 22), min(1220, cx + 45), min(ch - 8, cy + 22))
            row_box = (430, max(155, cy - 28), 920, min(ch - 8, cy + 28))
            if is_gold_yellow_button(canvas, btn_box) or is_gold_yellow_button(canvas, row_box):
                label = daily_screen.text_in(rows, (415, max(155, cy - 45), 860, min(ch - 8, cy + 25)), 0.75)
                claim_rows.append({"center": [cx, cy], "label": label})
        elif txt == "投币" and 410 <= cx <= 580 and 180 <= cy <= 670 + eh:
            prog_txt = daily_screen.text_in(rows, (410, cy, 580, min(ch - 8, cy + 85)), 0.75)
            m_prog = re.search(r"(\d+)\s*/\s*(\d+)", prog_txt)
            if m_prog:
                toss_progress = [int(m_prog.group(1)), int(m_prog.group(2))]
        elif "立即前往赛事" in txt and 95 <= cx <= 390 and (590 + dy - 15) <= cy <= 695 + eh:
            go_event_pt = [cx, cy]
    claim_rows.sort(key=lambda item: item["center"][1])
    disc: dict[str, Any] = {
        "claimable_missions": claim_rows,
        "mission_tabs": tabs,
    }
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
    ch_cur, cw_cur = int(canvas.shape[0]), int(canvas.shape[1])
    eh_cur = max(0, ch_cur - 720)
    dy_cur = eh_cur // 2
    home_tpl = navigation_template(Path(root)) if root is not None else None
    balances = read_balances(canvas, rows)
    has_home = _detect_home_icon(canvas, rows, home_tpl, has_balances=balances is not None)
    has_back = _detect_back_arrow(canvas)
    text = merged(rows)

    raw_cross = find_modal_pink_close_x(canvas)
    # On Home tabs there is no back arrow at x=38 or Home icon at x=1249, so check actual top-bar highlight brightness
    top_bar_truly_dimmed = float(np.percentile(canvas[8:48, 50:1200], 99)) < 160.0
    modal_cross = (
        raw_cross
        if (raw_cross is not None and top_bar_truly_dimmed and not season_hero_art(canvas, rows, raw_cross))
        else None
    )

    shop_top_txt = daily_screen.text_in(rows, (995, 2, 1218, 56), 0.75)
    badges = {
        "shop_free_pack": bool(
            "免费包" in shop_top_txt
            and is_gold_yellow_button(canvas, (1005, 8, 1205, 48))
        ),
        "daily_goals": is_gold_yellow_button(canvas, (392, 6, 468, 48)),
    }
    has_top_bar = (
        not top_bar_truly_dimmed
        and (
            balances is not None
            or any(k in shop_top_txt for k in ("免费包", "全新促销", "商城", "商店"))
        )
    )
    top_anchors = _locate_top_bar_anchors(
        canvas,
        rows,
        has_home=has_home,
        has_back=has_back,
        top_bar_dimmed=top_bar_truly_dimmed,
    )
    bottom_anchors = _bottom_tab_anchors(rows, canvas_height=ch_cur, canvas_width=cw_cur)
    tab_hits = set(bottom_anchors.keys())

    # 0. Concurrent account login / kick modal ("检测到并行存取行为" + "该账号从另一台设备登录")
    #    NEVER expose modal_close_x here so generic navigation never auto-reconnects against user policy.
    from .account_conflict import account_conflict_from_ocr

    if account_conflict_from_ocr(rows)["detected"]:
        return ScreenObservation(
            "modal.account_conflict",
            confidence=1.0,
            modal_close_x=None,
            balances=balances,
            badges=badges,
            discovered={"conflict_close_x": list(raw_cross) if raw_cross is not None else None},
        )

    # 1. Pack / reward reveal screen (including Trade Coins red-coin conversion reveal across split OCR lines)
    if (
        "你获得了这些奖励" in text
        or "点击任意位置跳过" in text
        or (
            not has_top_bar
            and (
                "多余的卡牌将被兑换" in text
                or "满级车辆的额外图纸" in text
                or ("红币" in text and "继续" in text and len(tab_hits) < 2)
            )
        )
    ):
        return ScreenObservation(
            "reward.reveal",
            confidence=0.96,
            balances=balances,
            badges=badges,
        )

    # 2a. Shop / Mission Card Pack Preview Modal ("此包内可能包含的物品" + "掉落几率")
    #     Checked BEFORE Missions modal so pack previews opened from Daily Goals aren't misread via dimmed background tabs.
    if "此包内可能包含的物品" in text and "掉落几率" in text:
        close_pt = modal_cross or (1176, 114 + dy_cur)
        modal_btn_txt = compact(daily_screen.text_in(rows, (465, 595, 785, 685 + eh_cur), 0.72))
        modal_free_pt = None
        if modal_btn_txt == "免费":
            for r in rows:
                if confidence(r) >= 0.90 and compact(r.get("text", "")) == "免费":
                    pt = _box_center(r.get("box"), canvas)
                    if pt and 470 <= pt[0] <= 780 and 595 <= pt[1] <= 685 + eh_cur:
                        modal_free_pt = [int(round(pt[0])), int(round(pt[1]))]
                        break
        return ScreenObservation(
            "shop.pack_detail",
            confidence=0.96,
            modal_close_x=close_pt,
            balances=balances,
            badges=badges,
            discovered={
                "pack_title": daily_screen.text_in(rows, (40, 75, 420, 142 + eh_cur), 0.80),
                "modal_free_point": modal_free_pt,
            },
        )

    # 2b. Clipboard Missions modal (成就 / 每日目标 / 赛季任务 / 狂飙寻宝)
    #     Multi-cue detection so opening on Season Tasks (any Chapter 01..N) or with occluded tabs
    #     is NEVER misclassified as a generic promo modal.
    mission_tabs = _extract_mission_tabs(canvas, rows)
    has_season_chapter_modal = bool(
        top_bar_truly_dimmed
        and re.search(r"章节\s*0?\d", text)
        and any(k in text for k in ("距赛季结束剩余", "完成任务以获得该奖励", "使用传奇通行证解锁"))
    )
    has_mission_body_cue = bool(
        re.search(r"章节\s*0?\d", text)
        or any(
            k in text
            for k in ("连环目标", "重置还需", "完成任务以获得该奖励", "距赛季结束剩余", "狂飙寻宝赛任务", "完成每日目标")
        )
    )
    if len(mission_tabs) >= 2 or (len(mission_tabs) >= 1 and has_mission_body_cue) or has_season_chapter_modal:
        sub_id, disc = _discover_missions_modal(canvas, rows, mission_tabs=mission_tabs)
        close_pt = modal_cross or (1208, 150 + dy_cur)
        m_anchors = dict(mission_tabs)
        if disc.get("go_event_point"):
            m_anchors["enter:season.treasure_hunt"] = list(disc["go_event_point"])
        return ScreenObservation(
            sub_id,
            confidence=0.95,
            modal_close_x=close_pt,
            balances=balances,
            badges=badges,
            discovered=disc,
            anchors=m_anchors,
        )

    # 3. Other dimmed promo / info modal with verified pink X
    if modal_cross is not None and 980 <= modal_cross[0] <= 1245 and 60 <= modal_cross[1] <= 265 + dy_cur:
        return ScreenObservation(
            "modal.promo",
            confidence=0.90,
            modal_close_x=modal_cross,
            balances=balances,
            badges=badges,
        )

    # 4. Shop screen (左侧分类栏全高度识别 + 覆盖全部 20+ 商店分类，支持 16:10 与轻微黑边偏移)
    left_shop_txt = daily_screen.text_in(rows, (12, 55, 255, ch_cur - 4), 0.65)
    shop_excl_hits = sum(k in left_shop_txt for k in SHOP_EXCLUSIVE_TABS)
    shop_shared_hits = sum(k in left_shop_txt for k in SHOP_SHARED_TABS)
    shop_body_cue = any(
        k in text
        for k in ("购买商品包", "观看广告", "免费福利", "购买限制", "多种货币", "精选车辆", "卡牌包详情", "立刻获取")
    )
    is_shop_screen = (
        len(tab_hits) < 3
        and not top_bar_truly_dimmed
        and (
            shop_excl_hits >= 2
            or (shop_excl_hits >= 1 and (shop_shared_hits >= 1 or has_back or has_home or has_top_bar))
            or ((has_back or has_home or has_top_bar) and shop_shared_hits >= 1 and shop_body_cue)
        )
    )
    if is_shop_screen:
        disc = _discover_shop_state(canvas, rows)
        return ScreenObservation(
            "shop.packs",
            confidence=0.96,
            has_top_bar=has_top_bar,
            has_home_icon=True,
            has_back_arrow=has_back or True,
            balances=balances,
            badges=badges,
            discovered=disc,
            anchors=top_anchors,
        )

    # 5. Legend Pass inner rewards track
    if (has_back or has_home) and (
        "使用传奇通行证解锁专属奖励" in text
        or ("传奇点数" in text and ("全部领取" in text or "购买级别" in text))
    ):
        claim_all_pt = None
        for r in rows:
            if confidence(r) >= 0.85 and compact(r.get("text", "")) == "全部领取":
                pt = _box_center(r.get("box"), canvas)
                if pt and pt[0] >= 975 and pt[1] >= 625:
                    btn_box = (pt[0] - 80, pt[1] - 22, min(cw_cur - 12, pt[0] + 80), min(ch_cur - 8, pt[1] + 22))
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
            anchors=top_anchors,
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
            anchors=top_anchors,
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
            anchors=top_anchors,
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
            anchors=top_anchors,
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
            anchors=top_anchors,
        )

    # 8. Season Special Event / Domination / Weekend Rampage / Syndicate inner pages
    if (has_back or has_home) and ("车手联会" in text or "清空危险度" in text or "危险度" in text):
        # Strictly read-only escape classification (never interacts with Drive Syndicate controls)
        return ScreenObservation(
            "season.syndicate",
            confidence=0.92,
            has_top_bar=has_top_bar,
            has_home_icon=has_home,
            has_back_arrow=has_back,
            balances=balances,
            badges=badges,
            anchors=top_anchors,
        )
    if has_back and "周末爆冲" in text and any(k in text for k in ("条件", "单人奖励", "开始", "继续")):
        return ScreenObservation(
            "season.weekend_rampage",
            confidence=0.92,
            has_top_bar=has_top_bar,
            has_home_icon=has_home,
            has_back_arrow=True,
            balances=balances,
            badges=badges,
            anchors=top_anchors,
        )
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
                anchors=top_anchors,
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
                anchors=top_anchors,
            )
    if has_back and "俱乐部奖励" in text and "单人奖励" in text and "继续" in daily_screen.text_in(rows, (960, 615, 1250, 710 + eh_cur), 0.80):
        return ScreenObservation(
            "season.special_stage",
            confidence=0.92,
            has_top_bar=has_top_bar,
            has_home_icon=True,
            has_back_arrow=True,
            balances=balances,
            badges=badges,
            anchors=top_anchors,
        )

    # 8b. Season Treasure Hunt ("狂飙寻宝" Monopoly-style board screen)
    if (has_back or has_home or has_top_bar) and (
        "获得特殊奖励还需" in text
        or ("准备就绪" in text and "完成的圈数" in text)
        or (re.search(r"\d{1,2}/\d{2}圈", text) and ("随机" in text or "准备就绪" in text or "任务" in text))
    ):
        ready = "准备就绪" in daily_screen.text_in(rows, (950, 340, 1270, 465 + eh_cur), 0.75)
        rand_cnt_txt = daily_screen.text_in(rows, (1018, 238, 1122, 306 + eh_cur), 0.72)
        sel_cnt_txt = daily_screen.text_in(rows, (1188, 238, 1275, 306 + eh_cur), 0.72)
        m_rc = re.search(r"(\d+)", rand_cnt_txt)
        m_sc = re.search(r"(\d+)", sel_cnt_txt)
        rand_coins = int(m_rc.group(1)) if m_rc else None
        sel_coins = int(m_sc.group(1)) if m_sc else None

        lap_m = re.search(r"(\d{1,2}/\d{2})圈", text)
        toss_pt: list[int] | None = None
        left_btn_txt = compact(daily_screen.text_in(rows, (965, 485, 1122, 568 + eh_cur), 0.65))
        if (
            "随机" in left_btn_txt
            and "获取" not in left_btn_txt
            and (rand_coins is None or rand_coins >= 1)
        ):
            for r in rows:
                if confidence(r) >= 0.72 and "随机" in compact(r.get("text", "")):
                    pt = _box_center(r.get("box"), canvas)
                    if pt and 968 <= pt[0] <= 1120 and 485 <= pt[1] <= 568 + eh_cur:
                        toss_pt = [int(round(pt[0])), int(round(pt[1]))]
                        break
        tasks_pt: list[int] | None = None
        for r in rows:
            if confidence(r) >= 0.80 and compact(r.get("text", "")) == "任务":
                pt = _box_center(r.get("box"), canvas)
                if pt and 1030 <= pt[0] <= 1230 and 570 <= pt[1] <= 665 + eh_cur:
                    tasks_pt = [int(round(pt[0])), int(round(pt[1]))]
                    break
        th_anchors = dict(top_anchors)
        if tasks_pt is not None:
            th_anchors["open:missions.treasure_from_board"] = list(tasks_pt)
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
                "tasks_button_point": tasks_pt or [1121, 610 + dy_cur],
                "tasks_yellow_badge": has_yellow_exclamation_badge(canvas, 1210, 560, 1266, 612 + eh_cur),
            },
            anchors=th_anchors,
        )

    # 9. Daily Events horizontal gallery strip
    if (has_back or has_home) and "精选奖励" in text and any(
        re.search(r"\d+天\d+小时|\d+小时\d+分", compact(r.get("text", "")))
        for r in rows
        if (pt := _box_center(r.get("box"), canvas)) and pt[1] >= 450
    ):
        tiles = [
            compact(r.get("text", ""))
            for r in rows
            if confidence(r) >= 0.78 and (pt := _box_center(r.get("box"), canvas)) and pt[1] >= 455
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
            anchors=top_anchors,
        )
    if has_back and ("单人奖励" in text or "精选奖励" in text) and any(k in text for k in ("开始", "继续", "排行榜", "条件")):
        return ScreenObservation(
            "daily.event_hub",
            confidence=0.90,
            has_top_bar=has_top_bar,
            has_home_icon=has_home,
            has_back_arrow=True,
            balances=balances,
            badges=badges,
            anchors=top_anchors,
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
            anchors=top_anchors,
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
            anchors=top_anchors,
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
            anchors=top_anchors,
        )

    # 11. Home screen with 6 bottom tabs (occlusion-tolerant quorum >= 3 tabs!)
    ch, cw, eh = ch_cur, cw_cur, eh_cur
    if not has_back and len(tab_hits) >= 3:
        active = _active_home_tab_by_brightness(canvas, bottom_anchors)
        disc: dict[str, Any] = {"visible_bottom_tabs": sorted(tab_hits)}
        home_anchors = dict(top_anchors)
        home_anchors.update(bottom_anchors)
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
            elif "查看" in daily_screen.text_in(rows, (950, 470, 1220, 565 + eh), 0.80):
                active = "home.pass"
            else:
                active = "home.unknown_tab"

        if active == "home.daily":
            for r in rows:
                if confidence(r) >= 0.80 and "探索赛事" in compact(r.get("text", "")):
                    pt = _box_center(r.get("box"), canvas)
                    if pt and pt[0] >= 800 and pt[1] >= 420:
                        home_anchors["enter:daily.gallery"] = [int(round(pt[0])), int(round(pt[1]))]
                        break
        elif active == "home.pass":
            for r in rows:
                if confidence(r) >= 0.80 and compact(r.get("text", "")) == "查看":
                    pt = _box_center(r.get("box"), canvas)
                    if pt and pt[0] >= 880 and pt[1] >= 420:
                        home_anchors["enter:pass.rewards"] = [int(round(pt[0])), int(round(pt[1]))]
                        break
        elif active == "home.season":
            vehs = vehicles if vehicles is not None else (daily_screen.catalog(Path(root)) if root else ())
            disc["season_sidebar"] = _discover_season_sidebar(rows, vehs, extra_h=eh)
            disc["hero_title"] = daily_screen.text_in(rows, (440, 82, 920, 238 + eh // 2), 0.78)
        elif active == "home.club":
            joined = ("俱乐部赛季经验" in text or "达成里程碑" in text) and not re.search(
                r"搜索俱乐部|创建俱乐部|加入俱乐部", text
            )
            claim_pt = None
            if joined and "达成里程碑" in text:
                for r in rows:
                    if confidence(r) >= 0.85 and compact(r.get("text", "")) == "领取":
                        pt = _box_center(r.get("box"), canvas)
                        if pt and 955 <= pt[0] <= 1185 and 490 <= pt[1] <= 585 + eh:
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
            anchors=home_anchors,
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
        anchors=top_anchors,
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
                    v_anchor="bottom",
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
        # 3b. Back-arrow fallback for deep sub-screens that lack a top-right Home icon
        edges.append(
            NavEdge(
                edge_id="escape:back_arrow",
                src="@has_back_arrow",
                dst="home.unknown_tab",
                kind="back_arrow",
                target_720p=(38, 28),
                anchor="left",
                cost=2.2,
                note="左上角返回箭头逐级退回",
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
                    v_anchor="bottom",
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
                    v_anchor="bottom",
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
                    v_anchor="center",
                    cost=0.8,
                ),
                NavEdge(
                    edge_id="missions_tab:daily_goals",
                    src="missions.*",
                    dst="missions.daily_goals",
                    kind="tap",
                    target_720p=(311, 110),
                    anchor="center",
                    v_anchor="center",
                    cost=0.8,
                ),
                NavEdge(
                    edge_id="missions_tab:season",
                    src="missions.*",
                    dst="missions.season",
                    kind="tap",
                    target_720p=(478, 110),
                    anchor="center",
                    v_anchor="center",
                    cost=0.8,
                ),
                NavEdge(
                    edge_id="missions_tab:treasure",
                    src="missions.*",
                    dst="missions.treasure",
                    kind="tap",
                    target_720p=(647, 110),
                    anchor="center",
                    v_anchor="center",
                    cost=0.8,
                ),
                NavEdge(
                    edge_id="enter:season.treasure_hunt",
                    src="missions.treasure",
                    dst="season.treasure_hunt",
                    kind="tap",
                    target_720p=(253, 646),
                    anchor="center",
                    v_anchor="center",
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
                    v_anchor="center",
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
        has_back_btn = (
            obs.has_back_arrow
            if is_initial
            else state_id in ("car.list", "car.detail", "duel.lobby", "mp.classic_lobby", "mp.trial_lobby", "mp.weekend_lobby", "daily.event_hub", "season.weekend_rampage", "season.syndicate")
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
            elif e.src == "@has_back_arrow" and has_back_btn:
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
        bundle_root: Path | None = None,
        storage=None,
        ocr_fn=None,
        sleep_fn=None,
        stop_check=None,
        log_fn=None,
        max_total_edges: int = 60,
    ) -> None:
        self.port = port
        self.ocr_fn = ocr_fn or (lambda img: port.ocr(img, (0, 0, int(img.shape[1]), int(img.shape[0]))))
        if storage is not None:
            self.bundle_root = Path(storage.bundle_root)
            self.root = Path(storage.data_root)
        else:
            self.root = Path(root)
            self.bundle_root = Path(bundle_root) if bundle_root is not None else self.root
        self._raw_sleep = sleep_fn or port.sleep
        self._sleep_epoch = 0
        self._last_obs_cache: tuple[int | None, int, float, np.ndarray, list[dict], ScreenObservation] | None = None
        self.stop_check = stop_check or port.stopping
        self._log_fn = log_fn
        self.max_total_edges = max(6, int(max_total_edges))
        self.total_edges_executed = 0
        self.last_nav_aborted = False
        self.last_nav_abort_reason: str | None = None
        self.graph = NavGraph()
        self.store = NavIndexStore(self.root)
        self.vehicles = daily_screen.catalog(self.bundle_root)
        self.floor_balances: tuple[int, int] | None = None

    def sleep(self, seconds: float) -> Any:
        self._sleep_epoch += 1
        self._last_obs_cache = None
        return self._raw_sleep(seconds)

    def emit_log(self, message: str) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(str(message))
            except Exception:
                pass

    def invalidate_observation_cache(self) -> None:
        self._last_obs_cache = None

    def observe(self, *, reuse_if_unchanged: bool = False) -> tuple[np.ndarray, list[dict], ScreenObservation]:
        port_epoch = getattr(self.port, "action_epoch", None)
        if reuse_if_unchanged and port_epoch is not None and self._last_obs_cache is not None:
            c_port_ep, c_sleep_ep, c_ts, c_frame, c_rows, c_obs = self._last_obs_cache
            if (
                c_port_ep == port_epoch
                and c_sleep_ep == self._sleep_epoch
                and (time.monotonic() - c_ts) <= 0.65
            ):
                return c_frame, c_rows, c_obs

        frame = self.port.capture()
        canvas, _vp = _normalize_720p(frame)
        rows = self.ocr_fn(canvas)
        obs = identify_screen(canvas, rows, root=self.bundle_root, vehicles=self.vehicles)
        if obs.node_id == "modal.account_conflict":
            from .account_conflict import AccountConflictInterruption

            self.store.record_observation(obs)
            raise AccountConflictInterruption("concurrent_login_detected")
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
        cur_port_epoch = getattr(self.port, "action_epoch", None)
        if cur_port_epoch is not None:
            self._last_obs_cache = (cur_port_epoch, self._sleep_epoch, time.monotonic(), frame, rows, obs)
        return frame, rows, obs

    @staticmethod
    def _resolve_live_anchor(obs: ScreenObservation, edge: NavEdge) -> tuple[int, int, str, str] | None:
        """Resolve dynamic live OCR / template / icon-cluster anchor before falling back to 720p pixels."""
        if edge.kind == "close_modal":
            if obs.modal_close_x is None:
                return None
            return int(obs.modal_close_x[0]), int(obs.modal_close_x[1]), "center", "top"

        # Lookup priority: exact edge_id anchor -> destination node anchor -> discovered mission_tabs
        live_pt = (
            obs.anchors.get(edge.edge_id)
            or obs.anchors.get(edge.dst)
            or (obs.discovered.get("mission_tabs") or {}).get(edge.dst)
        )
        if live_pt is not None and len(live_pt) >= 2:
            # Live canvas coordinates from OCR/clusters already include any vertical/horizontal layout shift
            return int(live_pt[0]), int(live_pt[1]), "center", "top"

        if edge.target_720p is not None:
            return int(edge.target_720p[0]), int(edge.target_720p[1]), edge.anchor, edge.v_anchor
        return None

    def execute_edge(self, edge: NavEdge) -> ScreenObservation:
        if self.stop_check():
            raise RuntimeError("stopped")
        frame1, rows1, obs1 = self.observe(reuse_if_unchanged=True)
        if CRITICAL.search(merged(rows1)):
            raise RuntimeError("critical_popup_blocked")
        self.sleep(0.32)
        _frame2, _rows2, obs2 = self.observe()
        if obs1.node_id != obs2.node_id:
            return obs2

        resolved = self._resolve_live_anchor(obs2, edge)
        if resolved is None:
            return obs2
        tx, ty, anchor, v_anchor = resolved

        if edge.kind == "close_modal":
            self.emit_log("关闭弹窗")
        elif edge.kind == "home_icon":
            self.emit_log("返回游戏主页")
        elif edge.kind == "back_arrow":
            self.emit_log("点击左上返回")
        elif edge.edge_id.startswith("missions_tab:"):
            dst_meta = CANONICAL_NODES.get(edge.dst)
            self.emit_log(f"切换任务页签 → {dst_meta.title_zh if dst_meta else edge.dst}")
        else:
            dst_meta = CANONICAL_NODES.get(edge.dst)
            dst_label = dst_meta.title_zh if dst_meta else edge.dst
            self.emit_log(f"跳转 → {dst_label}")
        t0 = time.monotonic()
        self.invalidate_observation_cache()
        self.port.tap(tx, ty, anchor=anchor, v_anchor=v_anchor)
        self.sleep(1.05)
        obs_after = obs2
        for poll in range(6):
            frame_after, _rows_after, obs_after = self.observe()
            if frame_after.mean() > 12 and obs_after.node_id != "unknown":
                # Exit immediately once we genuinely transitioned off obs2, or after 2 polls if unchanged
                if obs_after.node_id != obs2.node_id or poll >= 1:
                    break
            self.sleep(0.45)
        elapsed_ms = int(round((time.monotonic() - t0) * 1000))
        self.total_edges_executed += 1
        self.store.record_transition(obs2.node_id, edge.edge_id, obs_after.node_id, elapsed_ms)
        self.store.save()
        return obs_after

    def navigate_to(self, target_node: str, *, max_hops: int = 5) -> ScreenObservation:
        self.last_nav_aborted = False
        self.last_nav_abort_reason = None
        hop_counts: dict[tuple[str, str], int] = {}
        node_history: list[str] = []
        no_op_streak = 0
        for _ in range(max_hops):
            if self.stop_check():
                raise RuntimeError("stopped")
            if self.total_edges_executed >= self.max_total_edges:
                self.last_nav_aborted = True
                self.last_nav_abort_reason = "session_edge_budget_exceeded"
                self.emit_log("已达本次会话导航步数上限，安全终止")
                break
            _f, _r, obs = self.observe(reuse_if_unchanged=True)
            if obs.node_id == target_node or (target_node == "home.*" and obs.is_home):
                self.store.save()
                return obs
            if not node_history or node_history[-1] != obs.node_id:
                node_history.append(obs.node_id)

            if (
                obs.node_id in ("modal.promo", "shop.pack_detail")
                and target_node != obs.node_id
                and obs.modal_close_x is not None
            ):
                edge = NavEdge("escape:close_modal", "@has_modal_close", "home.unknown_tab", "close_modal")
            else:
                plan = self.graph.plan_route(obs, target_node)
                if not plan:
                    self.last_nav_aborted = True
                    self.last_nav_abort_reason = f"no_route:{obs.node_id}->{target_node}"
                    break
                edge = plan[0]

            # 1. Immediate 2-cycle oscillation breaker (e.g. A -> B -> A repeating same hop)
            key = (obs.node_id, edge.edge_id)
            prev_attempts = hop_counts.get(key, 0)
            if len(node_history) >= 3 and node_history[-3] == obs.node_id and prev_attempts >= 1:
                other = node_history[-2]
                self.last_nav_aborted = True
                self.last_nav_abort_reason = f"oscillation:{obs.node_id}<->{other}"
                self.emit_log(f"检测到页面往返循环（{obs.node_id} ↔ {other}），终止当前跳转")
                break
            hop_counts[key] = prev_attempts + 1
            if hop_counts[key] > 2:
                self.last_nav_aborted = True
                self.last_nav_abort_reason = f"repeat_hop:{obs.node_id}:{edge.edge_id}"
                self.emit_log(f"检测到页面重复跳转（{obs.node_id}），停止重试")
                break

            obs_after = self.execute_edge(edge)
            if obs_after.node_id == obs.node_id:
                no_op_streak += 1
                if no_op_streak >= 2:
                    self.last_nav_aborted = True
                    self.last_nav_abort_reason = f"stuck:{obs.node_id}"
                    self.emit_log(f"连续点击仍停留在 {obs.node_id}，终止当前跳转")
                    break
            else:
                no_op_streak = 0
        _f, _r, final_obs = self.observe(reuse_if_unchanged=True)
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
