"""Zero-spend navigation graph, screen discovery and two-frame control verification."""
from __future__ import annotations

from contextvars import ContextVar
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
from .currency_guard import has_blue_token_pixels, is_forbidden_purchase_visual
from .daily_loot import read_balances, receipt_surface
from .mp_event_screen import _back_arrow
from .vision import control_pixels
from .navigation import navigation_template
from .ocr_regions import ink_components, verified_lines
from .popup_vision import find_modal_pink_close_x, season_hero_art, season_welcome_notice
from .screen_evidence import Evidence, back_arrow_point, center, compact, confidence, home_icon as _home_icon, home_icon_point, merged, only
from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, SPEND, risk_words, spend_text, store_grid
from .season_entry import is_mp_weekend_showdown, match_catalog_car
from .td_hud_reader import is_race_hud_alive
from .viewport import (REF_HEIGHT, REF_WIDTH, ViewportLayout, action_layout, bind_capture, capture_overlay,
                       layout_of_frame, to_height_720p)

PACK_FREE_BOUNDS = (round(.36*REF_WIDTH), round(.82*REF_HEIGHT), round(.62*REF_WIDTH), round(.96*REF_HEIGHT))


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
        NavNode("race.active", "比赛·驾驶中", "race"),
        NavNode("race.result", "比赛·成绩结算", "race"),
        NavNode("race.rewards", "比赛·赛后奖励", "race"),
        NavNode("car.list", "选车·车辆选择页", "garage"),
        NavNode("car.detail", "选车·车辆详情页", "garage"),
        NavNode("modal.promo", "弹窗·促销或通知", "modal"),
        NavNode("modal.account_conflict", "系统弹窗·异地登录顶号", "modal"),
        NavNode("modal.season_welcome", "新赛季欢迎弹窗", "modal"),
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
    # Only used for comparing successive observations. Never persist a device layout.
    layout: ViewportLayout | None = field(default=None, compare=False, repr=False)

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
    from .vision import notification_mask
    yellow = notification_mask(frame[iy0:iy1, ix0:ix1])
    return int(cv2.countNonZero(yellow)) >= 36


def _box_center(box, canvas: np.ndarray | None = None) -> tuple[float, float] | None:
    if canvas is not None and getattr(canvas, "ndim", 0) >= 2:
        ch, cw = int(canvas.shape[0]), int(canvas.shape[1])
        return center(box, max_width=max(1280, cw), max_height=max(720, ch))
    return center(box, max_width=2560, max_height=1440)


def _separate_shop_price(frame, row, point):
    """Recognize a different, paid tile in the store grid. Its price always excludes that tile."""
    label = compact(row.get("text"))
    if confidence(row) < .90 or not re.fullmatch(r"购买商品包[¥￥][0-9]+(?:[.][0-9]{2})?", label):
        return False
    pt = _box_center(row.get("box"), frame)
    if not pt or abs(point[0]-pt[0]) <= 260:
        return False
    x, y = map(round, pt)
    scale = max(1.0, layout_of_frame(frame).active_width / 1280.0)
    max_w = 180 if scale <= 1.02 else round(192 * scale)
    if y < 240 or x < 360 or row["box"][2] > max_w:
        return False
    hw = 90 if row["box"][2] <= 180 else round(90 * scale)
    patch = frame[y-20:y+20, x-hw:x+hw]
    if patch.shape[:2] != (40, hw * 2):
        return False
    lime = cv2.inRange(patch, (0, 200, 135), (95, 255, 242))
    return cv2.countNonZero(lime) >= .80 * lime.size


def control_allowed(frame, rows, point, *, pad_x=70, pad_y=26, shop_grid=False, shop_exit=False,
                    close_modal=False, bottom_tab=False, top_bar=None):
    """Only verified navigation controls may ignore unrelated promotional copy."""
    layout = action_layout(frame)
    if layout is None or not point:
        return False
    x, y = point
    left, right = layout.x_to_canvas(0, "left"), layout.x_to_canvas(1280, "right")
    if not (left <= x < right and 0 <= y < layout.canvas_height):
        return False
    if (box := capture_overlay(frame)) and box[0] <= x < box[2] and box[1] <= y < box[3]:
        return False
    raw, text = spend_text(rows, frame=frame), merged(rows)
    if CRITICAL.search(raw+"|"+text) or is_forbidden_purchase_visual(frame):
        return False
    chrome = bool(bottom_tab or top_bar or shop_exit)
    if bottom_tab and (shop_exit or y < layout.canvas_height - 116):
        return False
    if shop_exit and (y > 58 or left+160 < x < right-160):
        return False
    if chrome and (shop_grid or close_modal):
        return False
    if top_bar:
        if top_bar not in TOP_BAR_COORDS_720P or y > 58 or bottom_tab or shop_exit:
            return False
        if top_bar == "shop.packs" and x < right-320:
            return False
        if top_bar != "shop.packs":
            pad_x = 36  # Do not include the adjacent wallet cell.
    if shop_exit or close_modal:
        pad_x, pad_y = 40, 26
    local = [r for r in rows if (pt := _box_center(r.get("box"), frame)) is None or (
        abs(pt[0]-x) <= pad_x+r["box"][2]/2 and abs(pt[1]-y) <= pad_y+r["box"][3]/2)]
    local_text = spend_text(local, frame=frame)
    if SPEND.search(local_text) or PRICE_OR_CONFIRMATION.search(local_text):
        return False
    money = r"[¥￥$€£]|\d(?:元|円)"
    if shop_grid or close_modal or chrome:
        from .engine.evidence import Observation
        from .engine.menu_evidence import button_risk, positive_spend_modal
        obs = Observation(0, 0., frame, tuple(rows))
        if chrome:
            if re.search(r"\d", local_text) and top_bar != "garage.list":
                return False
            if has_blue_token_pixels(frame, (x-24, y-16, 48, 32), step_x=3, step_y=3, min_hits=5)[0]:
                if not bottom_tab:
                    return False
                # Navy and cyan tile gradients also hit the sparse token sampler.
                # Require a solid blue core for dim icons on these illustrated tabs.
                patch = frame[max(0, y-16):y+16, max(0, x-24):x+24]
                b, g, r = np.moveaxis(patch.astype(np.int16), 2, 0)
                blue = (b >= 165) & (r <= 75) & (b-r >= 95) & (b-g >= 55)
                if cv2.erode(blue.astype(np.uint8), np.ones((10, 10), np.uint8), borderValue=0).any():
                    return False
        if button_risk(obs, point, compact_icon=chrome or close_modal,
                       artwork=chrome, label="卡片预览" if chrome else ""):
            return False
        if re.search(r"(^|\|)(确认|确定|取消|CONFIRM|CANCEL)(\||$)", raw) or (shop_grid and "售价" in raw):
            return False
        if close_modal:  # Caller supplies only the measured pink X on a recognized preview.
            return (layout.x_to_canvas(806, "center") <= x < right-20 and 73 <= y < layout.y_to_canvas(334, "center")
                    and not re.search("(?:确认|确定|是否)(?:购买|充值|消费)|支付|付款|收银台|验证码|蓝币不足|点券不足", raw+"|"+text))
        if shop_grid and store_grid(rows, frame=frame):
            # Scope only a distinct, measured priced tile. Keep raw rows for all contact checks.
            obs = Observation(0, 0., frame, tuple(r for r in rows if not _separate_shop_price(frame, r, point)))
        if positive_spend_modal(obs, exit_only=shop_exit):
            return False
        if top_bar or bottom_tab:
            return True
        if shop_exit:
            from .popup_vision import modal_close_evidence
            if store_grid(rows, frame=frame) and modal_close_evidence(frame).candidate:
                return False
            # Veto a paid control directly below this corner, never the opposite end of the bar.
            return not any(re.search(money, compact(r.get("text"))) and (
                (pt := _box_center(r.get("box"), frame)) is None
                or abs(pt[0]-x) <= 40+r["box"][2]/2 and abs(pt[1]-y) < 180) for r in rows)
    elif PRICE_OR_CONFIRMATION.search(raw+"|"+text):
        return False
    if not re.search(money, raw+"|"+text):
        return True
    if not shop_grid or not store_grid(rows, frame=frame):
        return False
    marked = [row for row in rows if re.search(money, compact(row.get("text")))]
    return bool(marked and len(marked) == len(re.findall(money, text))
                and all(_separate_shop_price(frame, row, point) for row in marked))


def _bottom_tab_anchors(rows: list[dict], canvas_height: int = 720, canvas_width: int = 1280, *, layout=None) -> dict[str, list[int]]:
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
        ref_x = layout.x_from_canvas(pt[0], "center") if layout else pt[0]
        if any(k in t for k in ("通行证", "传奇")):
            buckets.setdefault("home.pass", []).append(pt)
        if "赛季" in t:
            buckets.setdefault("home.season", []).append(pt)
        if "每日" in t:
            buckets.setdefault("home.daily", []).append(pt)
        if "多人" in t or ("游戏" == t and 650 <= ref_x <= 870):
            buckets.setdefault("home.multiplayer", []).append(pt)
        if "俱乐部" in t:
            buckets.setdefault("home.club", []).append(pt)
        if "单人" in t or ("模式" == t and ref_x >= 1070):
            buckets.setdefault("home.single", []).append(pt)
    out: dict[str, list[int]] = {}
    for tab_id, pts in buckets.items():
        if max(x for x, _ in pts) - min(x for x, _ in pts) > 100:
            continue  # two different labels must not produce a midpoint between tabs
        cx = int(round(sum(p[0] for p in pts) / len(pts)))
        cy = int(round(sum(p[1] for p in pts) / len(pts)))
        out[tab_id] = [cx, cy]
    return out


_reading_frame = ContextVar("reading_frame", default=False)


def read_fresh(read, sleep, stopping, *, image=None, capture=None):
    """The outer reader owns retries, including any nested capture or OCR calls."""
    if _reading_frame.get():
        return read()
    token = _reading_frame.set(True)
    try:
        for attempt in range(3):
            try:
                if attempt and image is not None:
                    fresh = capture()
                    if fresh.shape != image.shape or not image.flags.writeable:
                        raise RuntimeError("暂停后画面已变化，请重新进入任务")
                    np.copyto(image, fresh)
                    bind_capture(image, layout=layout_of_frame(fresh), overlay=capture_overlay(fresh))
                return read()
            except Exception as exc:
                if "capture_stale" not in str(exc):
                    raise
                if attempt == 2 or stopping():
                    raise RuntimeError("暂停后未能取得新画面，已停止操作") from exc
                sleep(.06)
    finally:
        _reading_frame.reset(token)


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
    left = round(layout_of_frame(canvas).x_to_canvas(0, "left"))
    strip = control_pixels(canvas, canvas[:48, left:left+66])
    for offset in (1, 2, 3, 4, 6, 8):
        corner = strip[:, offset:offset+58]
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
    if home_tpl is not None and _home_icon(canvas, home_tpl, discovery=True):
        return True
    cw = round(layout_of_frame(canvas).x_to_canvas(1280, "right"))
    patch = control_pixels(canvas, canvas[14:46, max(0, cw - 46) : max(1, cw - 10)])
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
    layout = layout_of_frame(canvas)
    left = round(layout.x_to_canvas(0, "left"))
    right = round(layout.x_to_canvas(1280, "right"))

    # 1. Shop button from live OCR ("免费包" / "全新促销" / "商店" / "商城")
    for r in rows:
        if confidence(r) < 0.72:
            continue
        pt = _box_center(r.get("box"), canvas)
        if not pt or not (right - 320 <= pt[0] <= right - 55 and 2 <= pt[1] <= 58):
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
        if not pt or not (left+50 <= pt[0] <= left+230 and 4 <= pt[1] <= 52):
            continue
        if re.fullmatch(r"\d{1,4}", compact(r.get("text", ""))):
            anchors["garage.list"] = [int(round(pt[0])), int(round(pt[1]))]
            break

    # The three icon cells grow with the active bar. A gold notification can
    # join adjacent bright cells, so find the dark (or white) clipboard itself.
    scale = layout.active_width / 1280
    bar = cv2.cvtColor(canvas[:round(56*scale)], cv2.COLOR_BGR2GRAY)
    expected = layout.x_to_canvas(440, "stretch")
    icons = []
    for mask in (bar < 95, bar > 170):
        for x, y, w, h, area in cv2.connectedComponentsWithStats(mask.astype(np.uint8))[2][1:]:
            cx = x + w/2
            if (abs(cx-expected) <= 42*scale and 20*scale <= w <= 36*scale
                    and .85*w <= h <= 1.4*w and .55*w*h <= area <= .94*w*h
                    and 19*scale <= y+h/2 <= 36*scale):
                icons.append(round(cx))
    if len(icons) == 1:
        anchors["missions.daily_goals"] = [icons[0], round(29*scale)]

    # Remaining live bright clusters for profile and the home corner.
    bright = (canvas[8:48].max(axis=2) >= 190) | (canvas[8:48].min(axis=2) >= 175)
    spans = np.flatnonzero(np.diff(np.r_[False, bright.mean(axis=0) > .08, False])).reshape(-1, 2)
    for start, end in spans:
        cx = int((start + end) // 2)
        if 8 <= end-start <= 85*scale and 295 <= layout.x_from_canvas(cx, "stretch") <= 384:
            anchors["profile.hall_of_fame"] = [cx, round(28*scale)]
        if has_home and end-start >= 8 and right-65 <= cx < right:
            anchors["escape:home_icon"] = [cx, 28]

    # 5. Top-left `<` back arrow anchor when detected
    if has_back:
        anchors["escape:back_arrow"] = [left+38, 28] if (not layout.is_ultrawide or ((bk := back_arrow_point(canvas, with_kind=True)) is not None and bk[0] == "narrow")) else (list(bk[1]) if bk else [left+96, 34])
    return anchors


def _active_home_tab_by_brightness(
    canvas_720p: np.ndarray,
    bottom_anchors: dict[str, list[int]] | None = None,
) -> str | None:
    """In Asphalt 9 Home, the active bottom tab tile has a bright white fill (mean > 195)."""
    ch, cw = int(canvas_720p.shape[0]), int(canvas_720p.shape[1])
    y0, y1 = max(0, ch - 78), max(1, ch - 14)
    best_tab, best_score = None, 0.0
    layout = layout_of_frame(canvas_720p)
    strip = control_pixels(canvas_720p, canvas_720p[y0:y1])
    for tab_id, (fallback_cx, _cy) in HOME_TAB_COORDS_720P.items():
        cx = (int(bottom_anchors[tab_id][0]) if bottom_anchors and tab_id in bottom_anchors
              else round(layout.x_to_canvas(fallback_cx, "center")))
        patch = strip[:, max(0, cx - 70) : min(cw, cx + 70)]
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
    layout = layout_of_frame(canvas)
    left = round(layout.x_to_canvas(0, "left"))
    right = round(layout.x_to_canvas(1280, "right"))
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
        if left+25 <= cx <= left+235 and 60 <= cy <= ch - 6 and len(txt) >= 2:
            y_top = max(56, y - 42)
            yellow_badge = has_yellow_exclamation_badge(canvas, left+205, y_top, min(right-4, left+275), min(ch - 2, y + 22))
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
        elif conf >= 0.78 and txt == "免费" and left+230 <= cx < right and 240 <= cy <= ch - 12:
            # Tight +/-40px box clamped right of left sidebar (x>=250) so partially visible edge cards never sample dark navy
            x_left = max(left+250, cx - 40)
            x_right = min(right-10, max(x_left + 12, cx + 40))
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


def _discover_season_sidebar(rows: list[dict], vehicles: Iterable[dict], *, extra_h: int = 0,
                             left: int = 0) -> list[dict[str, Any]]:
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
        if not (left+35 <= cx <= left+405 and 85 <= cy <= 595 + extra_h):
            continue
        txt = compact(r.get("text", ""))
        if txt in ("周末爆冲", "特殊赛事", "称霸模式", "狂飙寻宝", "寻宝"):
            norm_kind = "狂飙寻宝" if txt == "寻宝" else txt
            y_top_offset = 125 if txt == "寻宝" else 100
            raw_title = daily_screen.text_in(rows, (left+38, max(58, cy - y_top_offset), left+408, cy - (26 if txt == "寻宝" else 8)), 0.72)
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
    dx = round(layout_of_frame(canvas).x_to_canvas(0, "center"))
    tabs: dict[str, list[int]] = {}
    duplicates = set()
    for r in rows:
        if confidence(r) < 0.65:
            continue
        pt = _box_center(r.get("box"), canvas)
        if not pt or not (dx+40 <= pt[0] <= dx+840 and 60 <= pt[1] <= y_max):
            continue
        txt = compact(r.get("text", ""))
        if txt == "成就" or ("成就" in txt and len(txt) <= 4):
            tab = "missions.achievements"
        elif txt == "每日目标" or ("每日目标" in txt and len(txt) <= 6):
            tab = "missions.daily_goals"
        elif txt == "赛季任务" or ("赛季任务" in txt and len(txt) <= 6):
            tab = "missions.season"
        elif txt in ("狂飙寻宝", "寻宝") or ("狂飙寻宝" in txt and len(txt) <= 6):
            tab = "missions.treasure"
        else:
            continue
        if tab in tabs:
            duplicates.add(tab)
        tabs[tab] = [round(pt[0]), round(pt[1])]
    return {key: value for key, value in tabs.items() if key not in duplicates}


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
    # The modal is centred as a unit, including both the tab strip and the claim rows.
    dx = round(layout_of_frame(canvas).x_to_canvas(0, "center"))
    tabs = mission_tabs if mission_tabs is not None else _extract_mission_tabs(canvas, rows)
    text = merged(rows)
    left_heading = daily_screen.text_in(rows, (dx+40, 155, dx+360, 255 + eh), 0.72)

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
        if txt == "领取" and confidence(r) >= 0.85 and dx+1020 <= cx <= dx+1215 and 170 <= cy <= 695 + eh:
            # Verify full-row or right-box gold-yellow highlight (never lime-green 前往 or white 跳过50/观看广告)
            btn_box = (max(dx+960, cx - 75), max(155, cy - 22), min(dx+1220, cx + 45), min(ch - 8, cy + 22))
            row_box = (dx+430, max(155, cy - 28), dx+920, min(ch - 8, cy + 28))
            if is_gold_yellow_button(canvas, btn_box) or is_gold_yellow_button(canvas, row_box):
                label = daily_screen.text_in(rows, (dx+415, max(155, cy - 45), dx+860, min(ch - 8, cy + 25)), 0.75)
                claim_rows.append({"center": [cx, cy], "label": label})
        elif txt == "投币" and dx+410 <= cx <= dx+580 and 180 <= cy <= 670 + eh:
            prog_txt = daily_screen.text_in(rows, (dx+410, cy, dx+580, min(ch - 8, cy + 85)), 0.75)
            m_prog = re.search(r"(\d+)\s*/\s*(\d+)", prog_txt)
            if m_prog:
                toss_progress = [int(m_prog.group(1)), int(m_prog.group(2))]
        elif "立即前往赛事" in txt and dx+95 <= cx <= dx+390 and (590 + dy - 15) <= cy <= 695 + eh:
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


def _random_coin_field(canvas, layout):
    """Locate the red outlined coin with its white inset and a complete digit run."""
    left, top, right, bottom = layout.bounds_ltrb_to_canvas(
        (948, 217, 1122, 329 + layout.extra_height), "right")
    patch = canvas[top:bottom, left:right]
    hue, sat, value = cv2.split(cv2.cvtColor(patch, cv2.COLOR_BGR2HSV))
    red = ((hue <= 8) | (hue >= 160)) & (sat >= 110) & (value >= 122)
    icons = [(x, y, w, h) for x, y, w, h, n in ink_components(red, left, top)
             if 48 <= h <= 66 * layout.canvas_height / 720 and .82*h <= w <= 1.12*h
             and .17*w*h <= n <= .44*w*h and left < x and y > top and y+h < bottom]
    if len(icons) != 1:
        return None
    ax, ay, aw, ah = icons[0]
    whites = ink_components(patch.min(axis=2) > 135, left, top)
    inner = [b for b in whites if abs(b[0]+b[2]/2-ax-aw/2) <= .13*aw
             and abs(b[1]+b[3]/2-ay-ah/2) <= .13*ah
             and .28*ah <= b[3] <= .52*ah and .28*aw <= b[2] <= .52*aw]
    ink = [(x, y, w, h) for x, y, w, h, _ in whites if x > ax+aw and abs(y+h/2-ay-ah/2) <= .33*ah]
    if (len(inner) != 1 or not 1 <= len(ink) <= 3 or ink[-1][0]+ink[-1][2] >= right-2
            or abs((ink[0][0]+ink[-1][0]+ink[-1][2])/2 - ax - 1.44*aw) > .23*aw
            or any(not (.22*ah <= h <= .37*ah and .16*h <= w <= .95*h)
                   or abs(y+h/2-ay-ah/2) > .12*ah for x, y, w, h in ink)
            or any(not 0 <= b[0]-a[0]-a[2] <= .17*ah for a, b in zip(ink, ink[1:]))):
        return None
    x, y = ink[0][0], min(b[1] for b in ink)
    w = ink[-1][0]+ink[-1][2]-x
    h = max(b[1]+b[3] for b in ink)-y
    fields = tuple((x-l, y-t, w+2*l, h+2*t)
                   for l, t in ((round(.30*h), round(.17*h)), (round(.46*h), round(.24*h))))
    if fields[-1][0] <= ax+aw or fields[-1][0]+fields[-1][2] > right:
        return None
    return fields, len(ink)


def _coin_count(canvas, rows, rect, *, read_line=None):
    """Only one complete numeric token may grant a toss. Never repair conflicting text."""
    x0, y0, x1, y1 = rect
    hits = [r for r in rows if compact(r.get("text"))
            and (pt := _box_center(r.get("box"), canvas))
            and x0 <= pt[0] < x1 and y0 <= pt[1] < y1]
    token = compact(hits[0].get("text")) if hits else ""
    if hits and (len(hits) != 1 or not re.fullmatch(r"[0-9]{1,4}", token)):
        return None
    # An uncertain full-frame token may veto the local reads but cannot authorize a toss.
    original = int(token) if token and confidence(hits[0]) >= .85 else None
    if read_line is None:
        return original
    layout = action_layout(canvas)
    if not layout or risk_words(rows) or PRICE_OR_CONFIRMATION.search(spend_text(rows, frame=canvas)):
        return None
    if store_grid(rows, frame=canvas) or is_forbidden_purchase_visual(canvas):
        return None
    field = _random_coin_field(canvas, layout)
    if field is None:
        return original
    crops, digits = field
    result = verified_lines(read_line, crops)
    if (not result or result[0] != result[1] or (token and token != result[0])
            or len(result[0]) != digits or not re.fullmatch(r"[0-9]{1,3}", result[0])):
        return None
    return int(result[0])


def _event_panel(frame, rows, text, root, vehicles):
    """Read existing business evidence without starting a session or writing progress."""
    if (not root or not any(t in text for t in ("活动规则", "继续", "比赛"))
            or any(t in text for t in ("车辆选择", "比赛结果", "比赛奖励", "购买商品包", "确认消费"))
            or store_grid(rows, frame=frame)):
        return None
    layout = layout_of_frame(frame)
    images = daily_screen.image_folder(root)
    directory = images / "daily_events"
    if not (directory / "tickets.png").is_file():
        return None
    if "每日车辆战利品" in text and "活动规则" in text:
        if daily_screen.gallery(frame, text, directory):
            return "daily.gallery"
        return None

    area = layout.bounds_ltrb_to_canvas((965, 615, 1240, 710), "right", v_anchor="bottom")
    race = daily_screen.button(rows, "比赛", area, frame=frame)
    next_step = daily_screen.button(rows, "继续", area, frame=frame)
    if bool(race) == bool(next_step) or not daily_screen.gallery_ticket(frame, directory):
        return None
    if vehicles is None:
        vehicles = daily_screen.catalog(Path(root))
    if next_step:
        # Timed conditions and a special stage can show identical reward cards.
        # Bind the stage to a real catalogue vehicle and the distinct Continue CTA.
        from .season_entry import featured_vehicle
        from .season_special import season_conditions
        if (featured_vehicle(rows, layout, vehicles)
                and season_conditions(rows, frame, directory)):
            return "season.special_stage"
        return None

    heading = layout.bounds_ltrb_to_canvas((35, 112, 760, 178), "left")
    if not daily_screen.text_in(rows, heading, .78):
        return None
    ranking = layout.bounds_ltrb_to_canvas((660, 155, 1235, 238), "right")
    if ("排名奖励" in daily_screen.text_in(rows, ranking, .78)
            and "排行榜" in text and "顶尖排名" in text):
        return "daily.event_hub"
    if daily_screen.solo_panel(rows, layout):
        title = daily_screen.event_title(rows, vehicles, frame=frame)
        if daily_screen.solo_hub_button(frame, rows, text, title):
            return "daily.event_hub"
        from .daily_condition_event import parse_daily_condition_cards
        goals, _ = parse_daily_condition_cards(rows, frame, vehicles, directory)
        if goals:
            return "daily.event_hub"
    return None


def identify_screen(
    frame: np.ndarray,
    rows: list[dict],
    *,
    root: Path | None = None,
    vehicles: Iterable[dict] | None = None,
    read_line=None,
) -> ScreenObservation:
    """Classify any 720p/1080p/ultrawide game frame into a canonical ``NavNode`` + discovery metadata."""
    if frame is None or getattr(frame, "shape", ())[:2] < (360, 640):
        return ScreenObservation("unknown")

    canvas, layout = to_height_720p(frame)
    left = round(layout.x_to_canvas(0, "left"))
    right = round(layout.x_to_canvas(1280, "right"))
    right_dx = right - 1280
    dx = round(layout.x_to_canvas(0, "center"))

    bounds = layout.bounds_ltrb_to_canvas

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
    top_bar_truly_dimmed = float(np.percentile(canvas[8:48, left + 50:right_dx + 1200], 99)) < 160.0
    modal_cross = (
        raw_cross
        if (raw_cross is not None and top_bar_truly_dimmed and not season_hero_art(canvas, rows, raw_cross))
        else None
    )

    shop_top_txt = daily_screen.text_in(rows, bounds((995, 2, 1218, 56), "stretch"), 0.75)
    badges = {
        "shop_free_pack": bool(
            "免费包" in shop_top_txt
            and is_gold_yellow_button(canvas, bounds((1005, 8, 1205, 48), "stretch"))
        ),
        "daily_goals": is_gold_yellow_button(canvas, bounds((400, 6, 468, 48), "stretch")),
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
    bottom_anchors = _bottom_tab_anchors(rows, canvas_height=ch_cur, canvas_width=cw_cur, layout=layout)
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

    # A game frame behind a fully expanded host console is not a source of controls.
    if "MA9" in text and "任务" in text and "日志" in text and ("开始执行" in text or "统计日期" in text):
        return ScreenObservation("unknown")
    # Never offer generic dismissal of in-race artwork or the ad multiplier.
    # The red rim alone can also be a mission card. Use the race controller's
    # entry signal for page identity, not the transient keep-alive cue.
    if is_race_hud_alive(canvas, bgr=True).entry_signal:
        return ScreenObservation("race.active", confidence=.93)
    receipt = receipt_surface(canvas, rows, text)
    if receipt:
        return ScreenObservation(receipt, confidence=.93)

    # Foreground dialogs outrank the six home tabs visible behind them.
    # The general index never acts on either CTA or infers a close-X here.
    if "欢迎来到" in text and "赛季" in text:
        if season_welcome_notice(canvas, rows) is None:
            return ScreenObservation("unknown")
        return ScreenObservation("modal.season_welcome", confidence=.96)

    # 1. Pack / reward reveal screen (including Trade Coins red-coin conversion reveal across split OCR lines)
    if (
        any(s in text for s in ("获得了这些奖励", "获得了以下卡牌", "点击任意位置跳过", "点击任意位置继续", "点按任意位置继续"))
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
        l, t, r, b = bounds(PACK_FREE_BOUNDS, "center")
        free = only(Evidence.for_frame(rows, canvas).region((l, t, r, b+eh_cur), 0.))
        modal_free_pt = list(free.point) if free and free.text == "免费" and free.score >= .90 else None
        return ScreenObservation(
            "shop.pack_detail", confidence=0.96, modal_close_x=modal_cross, balances=balances, badges=badges,
            discovered={
                "pack_title": daily_screen.text_in(rows, bounds((40, 75, 420, 142 + eh_cur), "center"), 0.80),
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
        m_anchors = dict(mission_tabs)
        if disc.get("go_event_point"):
            m_anchors["enter:season.treasure_hunt"] = list(disc["go_event_point"])
        return ScreenObservation(
            sub_id,
            confidence=0.95,
            modal_close_x=modal_cross,
            balances=balances,
            badges=badges,
            discovered=disc,
            anchors=m_anchors,
        )

    # 3. Other dimmed promo / info modal with verified pink X
    if modal_cross is not None and dx+980 <= modal_cross[0] <= right_dx + 1245 and 60 <= modal_cross[1] <= 265 + dy_cur:
        return ScreenObservation(
            "modal.promo",
            confidence=0.90,
            modal_close_x=modal_cross,
            balances=balances,
            badges=badges,
        )

    # 4. Shop screen (左侧分类栏全高度识别 + 覆盖全部 20+ 商店分类，支持 16:10 与轻微黑边偏移)
    left_shop_txt = daily_screen.text_in(rows, bounds((12, 55, 255, ch_cur - 4)), 0.65)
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
            has_home_icon=has_home,
            has_back_arrow=has_back,
            balances=balances,
            badges=badges,
            discovered=disc,
            anchors=top_anchors,
        )

    # 5. Legend Pass inner rewards track
    if (has_back or has_home) and len(tab_hits) < 3 and (
        "使用传奇通行证解锁专属奖励" in text
        or ("传奇点数" in text and ("全部领取" in text or "购买级别" in text))
        or ("距赛季结束剩余" in text and re.search("通行证|传奇点数|等级奖励|级别奖励", text))
    ):
        from .engine.evidence import Observation
        from .engine.menu_evidence import _two_buttons, positive_spend_modal
        if (raw_cross or is_forbidden_purchase_visual(canvas) or _two_buttons(canvas, layout)
                or positive_spend_modal(Observation(0, 0., canvas, tuple(rows)))
                or re.search("确认|确定|取消|是否|支付|付款|购买(?!级别)|充值|开通通行证", text)):
            return ScreenObservation("unknown")
        claim_all_pt = None
        for r in rows:
            if confidence(r) >= 0.85 and compact(r.get("text", "")) == "全部领取":
                pt = _box_center(r.get("box"), canvas)
                if pt and right_dx + 975 <= pt[0] < right_dx + 1280 and pt[1] >= 625 + eh_cur:
                    btn_box = (pt[0] - 80, pt[1] - 22, min(right_dx + 1268, pt[0] + 80), min(ch_cur - 8, pt[1] + 22))
                    if is_gold_yellow_button(canvas, btn_box):
                        claim_all_pt = (int(round(pt[0])), int(round(pt[1])))
                        break
        return ScreenObservation(
            "pass.rewards",
            confidence=0.95,
            has_top_bar=has_top_bar,
            has_home_icon=has_home,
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
            has_home_icon=has_home,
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
            has_home_icon=has_home,
            has_back_arrow=has_back,
            balances=balances,
            badges=badges,
            anchors=top_anchors,
        )
    if has_back and "车辆选择" in daily_screen.text_in(rows, bounds((35, 55, 260, 120)), 0.80):
        return ScreenObservation(
            "car.list",
            confidence=0.93,
            has_top_bar=has_top_bar,
            has_home_icon=has_home,
            has_back_arrow=has_back,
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
            has_back_arrow=has_back,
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
            has_back_arrow=has_back,
            balances=balances,
            badges=badges,
            anchors=top_anchors,
        )
    if has_back and "进程" in daily_screen.text_in(rows, bounds((55, 75, 185, 138)), 0.78):
        if "章节1" in text and "章节2" in text:
            return ScreenObservation(
                "season.domination_overview",
                confidence=0.95,
                has_top_bar=has_top_bar,
                has_home_icon=has_home,
                has_back_arrow=has_back,
                balances=balances,
                badges=badges,
                anchors=top_anchors,
            )
        if re.search(r"\d{1,3}/\d{2,4}条件", text):
            return ScreenObservation(
                "season.special_overview",
                confidence=0.95,
                has_top_bar=has_top_bar,
                has_home_icon=has_home,
                has_back_arrow=has_back,
                balances=balances,
                badges=badges,
                anchors=top_anchors,
            )
    if has_back and "俱乐部奖励" in text and "单人奖励" in text and "继续" in daily_screen.text_in(rows, bounds((960, 615, 1250, 710 + eh_cur), "right"), 0.80):
        return ScreenObservation(
            "season.special_stage",
            confidence=0.92,
            has_top_bar=has_top_bar,
            has_home_icon=has_home,
            has_back_arrow=has_back,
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
        words = Evidence.for_frame(rows, canvas)
        line = words.unique(bounds((950, 340, 1270, 465 + eh_cur), "right"), ("准备就绪",), .75)
        ready = line is not None
        # The counters and both buttons belong to one vertical panel. A tall
        # search band around each element would overlap the neighbouring rows.
        panel_y = min(eh_cur, max(0, round(line.y)-404)) if ready else dy_cur

        def panel(x0, y0, x1, y1):
            return bounds((x0, y0+panel_y, x1, y1+panel_y), "right")

        rand_coins = _coin_count(canvas, rows, panel(1018, 238, 1122, 306),
                                 read_line=read_line if ready else None)
        sel_coins = _coin_count(canvas, rows, panel(1188, 238, 1275, 306))

        lap_m = re.search(r"(\d{1,2}/\d{2})圈", text)
        toss_pt: list[int] | None = None
        btn_area = panel(965, 485, 1122, 568)
        left_btn_txt = compact(daily_screen.text_in(rows, btn_area, 0.))
        toss = only(w for w in words.region(panel(968, 485, 1120, 568), .72) if "随机" in w.text)
        if (ready and toss and "获取" not in left_btn_txt and rand_coins is not None and rand_coins >= 1):
            toss_pt = list(toss.point)
        task = words.unique(panel(1030, 570, 1230, 665), ("任务",), .80)
        tasks_pt = list(task.point) if task else None
        th_anchors = dict(top_anchors)
        if tasks_pt is not None:
            th_anchors["open:missions.treasure_from_board"] = list(tasks_pt)
        return ScreenObservation(
            "season.treasure_hunt",
            confidence=0.95,
            has_top_bar=has_top_bar,
            has_home_icon=has_home,
            has_back_arrow=has_back,
            balances=balances,
            badges=badges,
            discovered={
                "ready": ready,
                "random_coins": rand_coins,
                "select_coins": sel_coins,
                "lap_progress": lap_m.group(1) if lap_m else None,
                "random_toss_point": toss_pt,
                "tasks_button_point": tasks_pt,
                "tasks_yellow_badge": has_yellow_exclamation_badge(canvas, *panel(1210, 560, 1266, 612)),
            },
            anchors=th_anchors,
        )

    # 9. No actionable race/claim target is exported by this index. Both
    # hosts still enter the mode's dedicated verifier before any such action.
    if has_back:
        try:
            panel = _event_panel(canvas, rows, text, root, vehicles)
        except (OSError, ValueError, RuntimeError, cv2.error):
            # No generic OCR fallback can turn an ambiguous template into a hit.
            return ScreenObservation("unknown")
        if panel:
            disc = {}
            if panel == "daily.gallery":
                disc["header_title"] = daily_screen.text_in(rows, bounds((55, 195, 520, 275)), .80)
            return ScreenObservation(panel, confidence=.94, has_top_bar=has_top_bar,
                                     has_home_icon=has_home, has_back_arrow=has_back,
                                     balances=balances, badges=badges, discovered=disc, anchors=top_anchors)

    # Daily Events horizontal gallery strip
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
            has_home_icon=has_home,
            has_back_arrow=has_back,
            balances=balances,
            badges=badges,
            discovered={"header_title": daily_screen.text_in(rows, bounds((55, 195, 520, 275)), 0.80), "tile_tokens": tiles[:12]},
            anchors=top_anchors,
        )
    if has_back and ("单人奖励" in text or "精选奖励" in text) and any(k in text for k in ("开始", "继续", "排行榜", "条件")):
        return ScreenObservation(
            "daily.event_hub",
            confidence=0.90,
            has_top_bar=has_top_bar,
            has_home_icon=has_home,
            has_back_arrow=has_back,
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
            has_back_arrow=has_back,
            balances=balances,
            badges=badges,
            anchors=top_anchors,
        )
    if has_back and is_mp_weekend_showdown(rows, frame=canvas):
        return ScreenObservation(
            "mp.weekend_lobby",
            confidence=0.93,
            has_top_bar=has_top_bar,
            has_home_icon=has_home,
            has_back_arrow=has_back,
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
            has_back_arrow=has_back,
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
            elif "查看" in daily_screen.text_in(rows, bounds((950, 470, 1220, 565 + eh), "right"), 0.80):
                active = "home.pass"
            else:
                active = "home.unknown_tab"

        if active == "home.daily":
            for r in rows:
                if confidence(r) >= 0.80 and "探索赛事" in compact(r.get("text", "")):
                    pt = _box_center(r.get("box"), canvas)
                    if pt and right_dx + 800 <= pt[0] < right_dx + 1280 and pt[1] >= 420:
                        home_anchors["enter:daily.gallery"] = [int(round(pt[0])), int(round(pt[1]))]
                        break
        elif active == "home.pass":
            for r in rows:
                if confidence(r) >= 0.80 and compact(r.get("text", "")) == "查看":
                    pt = _box_center(r.get("box"), canvas)
                    if pt and right_dx + 880 <= pt[0] < right_dx + 1280 and pt[1] >= 420:
                        home_anchors["enter:pass.rewards"] = [int(round(pt[0])), int(round(pt[1]))]
                        break
        elif active == "home.season":
            vehs = vehicles if vehicles is not None else (daily_screen.catalog(Path(root)) if root else ())
            disc["season_sidebar"] = _discover_season_sidebar(rows, vehs, extra_h=eh, left=left)
            disc["hero_title"] = daily_screen.text_in(rows, bounds((440, 82, 920, 238 + eh // 2), "center"), 0.78)
        elif active == "home.club":
            joined = ("俱乐部赛季经验" in text or "达成里程碑" in text) and not re.search(
                r"搜索俱乐部|创建俱乐部|加入俱乐部", text
            )
            claim_pt = None
            if joined and "达成里程碑" in text:
                for r in rows:
                    if confidence(r) >= 0.85 and compact(r.get("text", "")) == "领取":
                        pt = _box_center(r.get("box"), canvas)
                        if pt and right_dx + 955 <= pt[0] <= right_dx + 1185 and 490 <= pt[1] <= 585 + eh:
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
            anchor = "stretch" if dst_node in ("missions.daily_goals", "shop.packs") else "left"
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
                *(NavEdge(f"missions_tab:{tab}", "missions.*", f"missions.{tab}", "tap",
                          target_720p=(x, 110), anchor="center", v_anchor="center", cost=0.8)
                  for tab, x in (("achievements", 144), ("daily_goals", 311), ("season", 478), ("treasure", 647))),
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
                    anchor="right",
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
        has_top = False if state_id == "shop.packs" else (
            obs.has_top_bar if is_initial else (
                is_home or state_id in (
                    "garage.list", "daily.gallery", "pass.rewards",
                    "profile.hall_of_fame", "season.treasure_hunt",
                )
            )
        )
        has_home_btn = obs.has_home_icon if is_initial else state_id in (
            "shop.packs", "garage.list", "profile.hall_of_fame", "pass.rewards", "daily.gallery",
            "season.special_overview", "season.special_stage", "season.domination_overview", "season.treasure_hunt",
        )
        has_modal_x = (
            (obs.modal_close_x is not None)
            if is_initial
            else (is_missions or state_id in ("modal.promo", "shop.pack_detail"))
        )
        has_back_btn = (
            obs.has_back_arrow
            if is_initial
            else state_id in ("pass.rewards", "shop.packs", "car.list", "car.detail", "duel.lobby", "mp.classic_lobby",
                              "mp.trial_lobby", "mp.weekend_lobby", "daily.event_hub", "season.weekend_rampage", "season.syndicate")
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
        target_node: str, *, excluded: frozenset[tuple[str, str]] | set[tuple[str, str]] = frozenset(),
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
                if (node, edge.edge_id) in excluded:
                    continue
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
        "home.season", "home.daily", "daily.gallery", "home.multiplayer", "home.club",
        "home.single", "home.pass", "pass.rewards", "missions.daily_goals", "shop.packs", "garage.list",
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

        self.invalidate_observation_cache()
        return read_fresh(self._observe, self.sleep, self.stop_check)

    def _observe(self):
        try:
            frame, _ = to_height_720p(self.port.capture())
        except ValueError as exc:
            if "capture_stale" in str(exc):
                raise
            return np.zeros((720, 1280, 3), dtype=np.uint8), [], ScreenObservation("unknown")
        rows = self.ocr_fn(frame)
        obs = identify_screen(frame, rows, root=self.bundle_root, vehicles=self.vehicles,
                              read_line=lambda roi: self.port.ocr(frame, roi, only_rec=True))
        obs.layout = action_layout(frame)
        home_pt = home_icon_point(frame, navigation_template(self.bundle_root)) if obs.has_home_icon else None
        if obs.has_home_icon and home_pt is None:
            obs.has_home_icon = False
            obs.anchors.pop("escape:home_icon", None)
        elif home_pt is not None and obs.layout is not None and obs.layout.is_ultrawide:
            obs.anchors["escape:home_icon"] = [home_pt[0], home_pt[1]]
        if obs.layout is not None and callable(getattr(self.port, "layout_of", None)):
            raw_layout = self.port.layout_of()
            if isinstance(raw_layout, ViewportLayout):
                obs.layout = raw_layout
        if obs.node_id == "modal.account_conflict":
            from .account_conflict import AccountConflictInterruption

            self.store.record_observation(obs)
            raise AccountConflictInterruption("concurrent_login_detected")
        self.floor_balances = obs.balances
        self.store.record_observation(obs)
        cur_port_epoch = getattr(self.port, "action_epoch", None)
        if cur_port_epoch is not None:
            self._last_obs_cache = (cur_port_epoch, self._sleep_epoch, time.monotonic(), frame, rows, obs)
        return frame, rows, obs

    @staticmethod
    def _resolve_live_anchor(obs: ScreenObservation, edge: NavEdge) -> tuple[int, int, str | None, str] | None:
        """Resolve dynamic live OCR / template / icon-cluster anchor before falling back to 720p pixels."""
        if edge.kind == "close_modal":
            if obs.modal_close_x is None:
                return None
            return int(obs.modal_close_x[0]), int(obs.modal_close_x[1]), None, "top"

        # Lookup priority: exact edge_id anchor -> destination node anchor -> discovered mission_tabs
        live_pt = (
            obs.anchors.get(edge.edge_id)
            or obs.anchors.get(edge.dst)
            or (obs.discovered.get("mission_tabs") or {}).get(edge.dst)
        )
        if live_pt is not None and len(live_pt) >= 2:
            # Live canvas coordinates from OCR/clusters already include any vertical/horizontal layout shift
            return int(live_pt[0]), int(live_pt[1]), None, "top"

        if edge.edge_id.startswith(("missions_tab:", "enter:", "open:missions.", "switch_tab:")):
            return None  # ambiguous, missing or disappearing live label
        if edge.target_720p is not None:
            return int(edge.target_720p[0]), int(edge.target_720p[1]), edge.anchor, edge.v_anchor
        return None

    def tap_canvas(self, x, y, *, anchor=None, v_anchor="top"):
        """Retry an explicitly rejected touch once, preserving its coordinate space."""
        self.invalidate_observation_cache()
        for attempt in range(2):
            if self.stop_check():
                raise RuntimeError("已停止导航")
            if self.port.tap(round(x), round(y), anchor=anchor, v_anchor=v_anchor) is not False:
                return
            if not attempt and not self.stop_check():
                time.sleep(.25)
            else:
                break
        raise RuntimeError("nav_tap_failed")

    def execute_edge(self, edge: NavEdge) -> ScreenObservation:
        if self.stop_check():
            raise RuntimeError("已停止导航")
        def candidate(frame, rows, obs):
            if CRITICAL.search(merged(rows)) or CRITICAL.search(spend_text(rows, frame=frame)):
                raise RuntimeError("critical_popup_blocked")
            if obs.layout is None:
                return None
            # A stale route cannot supply an unchecked coordinate on a different page.
            live_edge = next((e for e in self.graph._applicable_edges(obs.node_id, obs)
                              if (e.edge_id, e.dst, e.kind) == (edge.edge_id, edge.dst, edge.kind)), None)
            if live_edge is None:
                return None
            target = self._resolve_live_anchor(obs, live_edge)
            if target is None:
                return None
            x, y, anchor, v_anchor = target
            pt = (x, y) if anchor is None else obs.layout.point_to_canvas((x, y), anchor, v_anchor=v_anchor)
            top_exit = live_edge.kind in ("home_icon", "back_arrow")
            close = live_edge.kind == "close_modal" and obs.node_id in ("shop.pack_detail", "modal.promo")
            top = live_edge.src == "@has_top_bar"
            if top and (obs.node_id == "unknown" or obs.node_id.startswith(("modal.", "shop.", "race."))):
                return None
            return target if control_allowed(frame, rows, pt, shop_exit=top_exit, close_modal=close,
                                              top_bar=live_edge.dst if top else None,
                                              bottom_tab=live_edge.edge_id.startswith("switch_tab:")) else None

        frame1, rows1, obs1 = self.observe(reuse_if_unchanged=True)
        first = candidate(frame1, rows1, obs1)
        self.sleep(0.32)
        frame2, rows2, obs2 = self.observe()
        resolved = candidate(frame2, rows2, obs2)
        if (obs1.node_id != obs2.node_id or obs1.layout != obs2.layout
                or first is None or resolved is None or first[2:] != resolved[2:]
                or max(abs(first[i]-resolved[i]) for i in (0, 1)) > 6):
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
        self.tap_canvas(tx, ty, anchor=anchor, v_anchor=v_anchor)
        for poll in range(6):
            self.sleep(.35)
            if self.stop_check():
                raise RuntimeError("已停止导航")
            frame_after, _rows_after, obs_after = self.observe()
            if (frame_after.mean() > 12 and obs_after.node_id != "unknown"
                    and (obs_after.node_id != obs2.node_id or poll >= 3)):
                break
        elapsed_ms = int(round((time.monotonic() - t0) * 1000))
        self.total_edges_executed += 1
        self.store.record_transition(obs2.node_id, edge.edge_id, obs_after.node_id, elapsed_ms)
        return obs_after

    def navigate_to(self, target_node: str, *, max_hops: int = 5) -> ScreenObservation:
        self.last_nav_aborted = False
        self.last_nav_abort_reason = None
        hop_counts: dict[tuple[str, str], int] = {}
        node_history: list[str] = []
        excluded: set[tuple[str, str]] = set()
        try:
            for _ in range(max_hops):
                if self.stop_check():
                    raise RuntimeError("已停止导航")
                if self.total_edges_executed >= self.max_total_edges:
                    self.last_nav_aborted = True
                    self.last_nav_abort_reason = "session_edge_budget_exceeded"
                    self.emit_log("已达本次会话导航步数上限，安全终止")
                    break
                _f, _r, obs = self.observe(reuse_if_unchanged=True)
                if obs.node_id == target_node or (target_node == "home.*" and obs.is_home):
                    return obs
                if not node_history or node_history[-1] != obs.node_id:
                    node_history.append(obs.node_id)

                if (
                    obs.node_id in ("modal.promo", "shop.pack_detail")
                    and target_node != obs.node_id
                    and obs.modal_close_x is not None
                ):
                    if (obs.node_id, "escape:close_modal") in excluded:
                        self.last_nav_aborted = True
                        self.last_nav_abort_reason = f"stuck:{obs.node_id}"
                        break
                    edge = NavEdge("escape:close_modal", "@has_modal_close", "home.unknown_tab", "close_modal")
                else:
                    plan = self.graph.plan_route(obs, target_node, excluded=excluded)
                    if not plan:
                        self.last_nav_aborted = True
                        self.last_nav_abort_reason = f"no_route:{obs.node_id}->{target_node}"
                        break
                    edge = plan[0]

                # Allow one round trip before stopping a repeated route.
                key = (obs.node_id, edge.edge_id)
                prev_attempts = hop_counts.get(key, 0)
                if len(node_history) >= 5 and node_history[-5] == node_history[-3] == obs.node_id and prev_attempts >= 2:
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

                before = self.total_edges_executed
                obs_after = self.execute_edge(edge)
                if self.total_edges_executed == before or obs_after.node_id == obs.node_id:
                    excluded.add(key)
            _f, _r, final_obs = self.observe(reuse_if_unchanged=True)
            return final_obs
        finally:
            self.store.save()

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
