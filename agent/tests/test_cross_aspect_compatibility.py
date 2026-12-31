"""Offline parameterized cross-aspect-ratio (16:10 / 3:2 / 16:9 / 20:9) tests across all 3 batches.

Verifies Unity CanvasScaler (Expand) dual-axis isotropic geometry across:
  - 16:10 tablet Expand canvas (1280x800) and raw ADB display_short_side=720 (1152x720)
  - 3:2 tablet Expand canvas (1280x882) and raw (2420x1668)
  - 16:9 canonical reference (1280x720)
  - 20:9 ultrawide phone Expand canvas (1600x720) and raw (2400x1080)
"""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT / "agent") not in sys.path:
    sys.path.insert(0, str(_ROOT / "agent"))

from ma9_agent.common_popups import (
    CommonPopupKind,
    PopupActionKind,
    classify_common_popup,
    club_later,
)
from ma9_agent.currency_guard import (
    GAUNTLET_REFRESH_ROIS_720P,
    REFILL_MODAL_ROIS_720P,
    SpendDecisionStatus,
    evaluate_purchase_popup,
    evaluate_refill_modal,
    inspect_gauntlet_refresh_button,
    inspect_gauntlet_refresh_confirm_modal,
    top_bar_currency_rois,
)
from ma9_agent.daily_condition_event import parse_daily_condition_cards
from ma9_agent.daily_event_screen import fueled_cards, start_status, tickets as daily_tickets
from ma9_agent.daily_loot import Loot, obstacle_guide
from ma9_agent.duel_home_zone import observe_home_zone
from ma9_agent.duel_map_screen import read_defense_overview, read_five_tracks_for_frame
from ma9_agent.duel_vehicle_screen import read_clipped_candidate, read_visible_cards
from ma9_agent.gauntlet_controls import (
    _button as gauntlet_refresh_button,
    _confirmation as gauntlet_refresh_confirm,
    challenge_ticket_target,
    close_verified_modal,
)
from ma9_agent.gauntlet_daily_fsm import (
    GauntletActionKind,
    GauntletDailyMemory,
    GauntletDailyMode,
    GauntletDailyPolicy,
    GauntletDailyStateMachine,
    GauntletScreenState,
    card_profile,
    gauntlet_coord,
    observe_gauntlet_screen,
)
from ma9_agent.gauntlet_guard import DailyGuard, Halt, Sample
from ma9_agent.gauntlet_progress import folded_progress, live_progress
from ma9_agent.models import League
from ma9_agent.mp_card_screen import MP_BLUEPRINT_CLOSE_ROI_720P, is_blueprint_modal_open, is_owned_filter_enabled_visual
from ma9_agent.mp_classic_screen import (
    MP_DETAIL_PLAY_BTN_ROI_720P,
    MP_DETAIL_TD_ON_ROI_720P,
    read_mp_detail_status,
)
from ma9_agent.mp_control import click as mp_click
from ma9_agent.mp_detail_match import Nameplate
from ma9_agent.mp_observation import FrameReader
from ma9_agent.mp_stats import parse_top_bar_currencies
from ma9_agent.n74 import completed_sidebar, conditions as n74_conditions
from ma9_agent.n74_cards import badge as n74_badge
from ma9_agent.navigation import route as nav_route
from ma9_agent.popup_vision import find_modal_pink_close_x, star_notice_later
from ma9_agent.screen_evidence import Evidence
from ma9_agent.screen_risk import vehicle_risk_rows
from ma9_agent.season_special import season_conditions, stage_card_padlocked, unlimited_free_trial_fuel
from ma9_agent.selection_runtime import frame_of
from ma9_agent.vehicle_screen import LEAGUE_CENTERS, selected_league
from ma9_agent.viewport import ViewportLayout, to_height_720p

# Non-zero base fill prevents ultrawide synthetic frames from triggering pillarbox detection.
_CANVAS_CASES: tuple[tuple[str, int, int], ...] = (
    ("16:10", 1280, 800),
    ("3:2", 1280, 882),
    ("16:9", 1280, 720),
    ("20:9", 1600, 720),
)


def _blank_canvas(width: int, height: int, fill: int = 24) -> np.ndarray:
    return np.full((height, width, 3), fill, dtype=np.uint8)


def _word_box(
    text: str,
    rect_720p: tuple[int, int, int, int],
    layout: ViewportLayout,
    *,
    anchor: str = "center",
    v_anchor: str = "center",
    confidence: float = 0.98,
) -> dict:
    x, y, w, h = layout.roi_xywh_to_canvas(rect_720p, anchor, v_anchor=v_anchor)
    return {"text": text, "box": [x, y, w, h], "confidence": confidence}


def _paint_rect_bgr(
    frame: np.ndarray,
    rect_720p: tuple[int, int, int, int],
    layout: ViewportLayout,
    bgr: tuple[int, int, int],
    *,
    anchor: str = "center",
    v_anchor: str = "center",
) -> tuple[int, int, int, int]:
    x, y, w, h = layout.roi_xywh_to_canvas(rect_720p, anchor, v_anchor=v_anchor)
    frame[y : y + h, x : x + w] = bgr
    return (x, y, w, h)


def _paint_blue_token_icon(
    frame: np.ndarray,
    roi_canvas: tuple[int, int, int, int],
) -> None:
    x, y, w, h = roi_canvas
    # Vivid blue in BGR: B=230, G=120, R=20
    frame[y + 4 : y + h - 4, x + 4 : x + w - 4] = (230, 120, 20)


def _paint_pink_close_x(
    frame: np.ndarray,
    center_720p: tuple[int, int],
    layout: ViewportLayout,
    *,
    anchor: str = "center",
    v_anchor: str = "center",
) -> tuple[int, int]:
    cx, cy = layout.point_to_canvas(center_720p, anchor, v_anchor=v_anchor)
    # Pink/magenta square in BGR (R>=170, B>=70, G<=75, R-G>=110) with bright white X diagonals
    frame[cy - 22 : cy + 22, cx - 22 : cx + 22] = (120, 20, 230)
    for d in range(-10, 11):
        frame[cy + d - 1 : cy + d + 2, cx + d - 1 : cx + d + 2] = (250, 250, 250)
        frame[cy + d - 1 : cy + d + 2, cx - d - 1 : cx - d + 2] = (250, 250, 250)
    return (cx, cy)


class Batch1CrossAspectTests(unittest.TestCase):
    """Batch 1: currency_guard, mp_stats, screen_evidence, screen_risk, popup_vision, common_popups, navigation."""

    def test_top_bar_currencies_and_spending_guards_across_aspects(self) -> None:
        for label, w, h in _CANVAS_CASES:
            with self.subTest(aspect=label, size=(w, h)):
                frame = _blank_canvas(w, h)
                layout = ViewportLayout.from_frame(frame)
                rois = top_bar_currency_rois(frame)
                _paint_blue_token_icon(frame, rois["blue_token_icon"])
                bx, by, bw, bh = rois["blue_token_text"]
                cx, cy, cw, ch = rois["coin_text"]
                rows = [
                    {"text": "12,345+", "box": [bx + 8, by + 8, bw - 16, bh - 16], "confidence": 0.98},
                    {"text": "8,900,000+", "box": [cx + 8, cy + 8, cw - 16, ch - 16], "confidence": 0.98},
                ]
                parsed = parse_top_bar_currencies(rows, frame=frame)
                self.assertEqual(parsed, {"blue_tokens": 12345, "coins": 8900000})

                # Centered purchase popup with blue tokens must be blocked on every aspect ratio
                popup_frame = _blank_canvas(w, h)
                _paint_blue_token_icon(
                    popup_frame,
                    layout.roi_xywh_to_canvas((720, 515, 120, 48), "center", v_anchor="center"),
                )
                verdict = evaluate_purchase_popup(
                    "确认购买",
                    "确认消耗 50 蓝币购买礼包",
                    "取消",
                    "50",
                    frame=popup_frame,
                    bgr=True,
                )
                self.assertFalse(verdict.allowed)
                self.assertEqual(verdict.status, SpendDecisionStatus.BLOCKED_BLUE_TOKEN)

                # Refill modal with blue-token pixels is unconditionally blocked
                refill_frame = _blank_canvas(w, h)
                _paint_blue_token_icon(
                    refill_frame,
                    layout.roi_xywh_to_canvas(REFILL_MODAL_ROIS_720P["ticket_right_btn"], "center", v_anchor="center"),
                )
                refill_block = evaluate_refill_modal(
                    "取消",
                    "20",
                    frame=refill_frame,
                    right_btn_roi=REFILL_MODAL_ROIS_720P["ticket_right_btn"],
                    bgr=True,
                )
                self.assertFalse(refill_block.allowed)
                self.assertEqual(refill_block.status, SpendDecisionStatus.BLOCKED_BLUE_TOKEN)

                # Gauntlet refresh button (right + top) & confirm modal (center + center)
                btn_frame = _blank_canvas(w, h)
                btn_roi = layout.roi_xywh_to_canvas(GAUNTLET_REFRESH_ROIS_720P["refresh_btn"], "right", v_anchor="top")
                _paint_blue_token_icon(btn_frame, btn_roi)
                ref_block = inspect_gauntlet_refresh_button("立即刷新 50", frame=btn_frame, allow_coin_refresh=True, bgr=True)
                self.assertFalse(ref_block.allowed)
                self.assertEqual(ref_block.status, SpendDecisionStatus.BLOCKED_BLUE_TOKEN)

                clean_frame = _blank_canvas(w, h)
                ref_ok = inspect_gauntlet_refresh_confirm_modal(
                    "是否消耗 50,000 金币 立即刷新对手?",
                    frame=clean_frame,
                    allow_coin_refresh=True,
                    max_coin_cost=200_000,
                    bgr=True,
                )
                self.assertTrue(ref_ok.allowed)
                self.assertEqual(ref_ok.status, SpendDecisionStatus.SAFE_COINS)

    def test_popups_evidence_and_navigation_across_aspects(self) -> None:
        for label, w, h in _CANVAS_CASES:
            with self.subTest(aspect=label, size=(w, h)):
                frame = _blank_canvas(w, h)
                layout = ViewportLayout.from_frame(frame)

                # Evidence.for_frame retains bottom/right OCR boxes beyond 1280x720
                bottom_row = _word_box("以后再说", (820, 650, 140, 40), layout, anchor="center", v_anchor="bottom")
                right_row = _word_box("继续", (1100, 640, 120, 44), layout, anchor="right", v_anchor="bottom")
                ev = Evidence.for_frame([bottom_row, right_row], frame)
                self.assertEqual(len(ev.words), 2)

                # Centered pink close-X detection across aspect ratios
                expected_x = _paint_pink_close_x(frame, (1159, 153), layout, anchor="center", v_anchor="center")
                found_x = find_modal_pink_close_x(frame, bgr=True)
                self.assertIsNotNone(found_x)
                self.assertLessEqual(abs(found_x[0] - expected_x[0]), 4)
                self.assertLessEqual(abs(found_x[1] - expected_x[1]), 4)

                # Promo modal classification returns the projected close-X target
                promo_rows = [
                    _word_box("登录奖励", (500, 150, 220, 45), layout, anchor="center", v_anchor="center"),
                    _word_box("已领取", (580, 420, 120, 36), layout, anchor="center", v_anchor="center"),
                ]
                pop = classify_common_popup(promo_rows, frame=frame, bgr=True)
                self.assertIsNotNone(pop)
                self.assertEqual(pop.action, PopupActionKind.CLICK_CLOSE_X)
                self.assertLessEqual(abs(pop.target[0] - expected_x[0]), 4)
                self.assertLessEqual(abs(pop.target[1] - expected_x[1]), 4)

                # Bottom-anchored "稍后查看" on star notice & "以后再说" on club milestone
                star_frame = _blank_canvas(w, h)
                _paint_rect_bgr(star_frame, (267, 610, 341, 67), layout, (250, 250, 250), anchor="center", v_anchor="bottom")
                _paint_rect_bgr(star_frame, (673, 610, 339, 67), layout, (20, 235, 195), anchor="center", v_anchor="bottom")
                star_rows = [
                    _word_box("你有足够的图纸来提升车库了!", (590, 110, 90, 28), layout, anchor="center", v_anchor="center"),
                    _word_box("升星就绪!", (440, 184, 56, 28), layout, anchor="center", v_anchor="center"),
                    _word_box("新车辆性能分上限", (425, 496, 60, 24), layout, anchor="center", v_anchor="center"),
                    _word_box("2,800", (594, 508, 48, 30), layout, anchor="center", v_anchor="center"),
                    _word_box("CAMARO LT", (790, 508, 100, 32), layout, anchor="center", v_anchor="center"),
                    _word_box("稍后查看", (397, 630, 80, 28), layout, anchor="center", v_anchor="bottom"),
                    _word_box("升星", (801, 630, 80, 28), layout, anchor="center", v_anchor="bottom"),
                ]
                star_hit = star_notice_later(star_frame, star_rows)
                self.assertIsNotNone(star_hit)
                self.assertEqual(star_hit[0], layout.point_to_canvas((437, 644), "center", v_anchor="bottom"))

                club_frame = _blank_canvas(w, h)
                _paint_rect_bgr(club_frame, (310, 568, 280, 59), layout, (245, 245, 245), anchor="center", v_anchor="bottom")
                _paint_rect_bgr(club_frame, (683, 568, 283, 59), layout, (40, 235, 190), anchor="center", v_anchor="bottom")
                club_rows = [
                    _word_box("你的俱乐部达成了", (540, 76, 180, 28), layout, anchor="center", v_anchor="top"),
                    _word_box("该里程碑!", (560, 118, 160, 30), layout, anchor="center", v_anchor="top"),
                    _word_box("稍后领取", (432, 588, 42, 22), layout, anchor="center", v_anchor="bottom"),
                    _word_box("前往领奖", (806, 588, 42, 22), layout, anchor="center", v_anchor="bottom"),
                ]
                club_pop = classify_common_popup(club_rows, frame=club_frame, bgr=True)
                self.assertIsNotNone(club_pop)
                self.assertEqual(club_pop.kind, CommonPopupKind.CLUB_MILESTONE)
                self.assertEqual(
                    club_later(club_frame, club_rows, club_pop),
                    layout.point_to_canvas((453, 599), "center", v_anchor="bottom"),
                )

                # Navigation route resolves bottom-right "稍后查看" on Special Events unlock beyond y=720 / x=1280
                nav_frame = _blank_canvas(w, h)
                _paint_rect_bgr(nav_frame, (625, 618, 268, 55), layout, (245, 245, 245), anchor="right", v_anchor="bottom")
                _paint_rect_bgr(nav_frame, (970, 618, 220, 55), layout, (40, 235, 190), anchor="right", v_anchor="bottom")
                unlock_rows = [
                    _word_box("恭喜!", (85, 50, 90, 40), layout, anchor="left", v_anchor="top"),
                    _word_box("你已解锁", (80, 118, 95, 28), layout, anchor="left", v_anchor="top"),
                    _word_box("特殊赛事", (120, 170, 120, 42), layout, anchor="left", v_anchor="top"),
                    _word_box("稍后查看", (738, 634, 36, 20), layout, anchor="right", v_anchor="bottom"),
                    _word_box("带我去", (1060, 634, 48, 20), layout, anchor="right", v_anchor="bottom"),
                ]
                action, target = nav_route(nav_frame, unlock_rows, "gauntlet", None)
                self.assertEqual(action, "event_unlock_later")
                self.assertEqual(target, layout.point_to_canvas((756, 644), "right", v_anchor="bottom"))

                # Screen risk vehicle_risk_rows accepts cross-aspect frames without raising or dropping real spend words
                spend_row = _word_box("¥68", (700, 500, 80, 32), layout, anchor="center", v_anchor="center")
                kept = vehicle_risk_rows([spend_row], frame)
                self.assertEqual(len(kept), 1)


class Batch2CrossAspectTests(unittest.TestCase):
    """Batch 2: selection_runtime/mp_control, vehicle_screen, mp_card_screen, mp_classic_screen, daily/n74/season."""

    def test_adb_short_side_720_isotropic_capture_and_desktop_click_roundtrip(self) -> None:
        # 16:10 ADB short-side=720 raw frame (720, 1152, 3) -> isotropically restored to (800, 1280, 3)
        raw_16_10 = np.full((720, 1152, 3), 36, dtype=np.uint8)
        clicks: list[tuple[int, int]] = []
        controller = MagicMock()
        controller.post_screencap.return_value.get.return_value = raw_16_10
        controller.post_click.side_effect = lambda x, y: (
            clicks.append((x, y)) or SimpleNamespace(wait=lambda: SimpleNamespace(succeeded=True))
        )
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=controller))

        canvas = frame_of(ctx)
        self.assertEqual(canvas.shape, (800, 1280, 3))
        # Clicking a bottom-right 16:10 canvas button (1115, 738) maps back via 1152/1280=0.9 -> (1003, 664)
        self.assertTrue(mp_click(ctx, 1115, 738))
        self.assertEqual(clicks[-1], (1003, 664))

    def test_vehicle_and_mp_screens_across_aspects(self) -> None:
        for label, w, h in _CANVAS_CASES:
            with self.subTest(aspect=label, size=(w, h)):
                frame = _blank_canvas(w, h)
                layout = ViewportLayout.from_frame(frame)

                # vehicle_screen.selected_league (center + top pink indicator at y=132)
                target_league = list(League)[1]
                lx, ly = layout.point_to_canvas((LEAGUE_CENTERS[1], 132), "center", v_anchor="top")
                frame[ly - 4 : ly + 5, lx - 4 : lx + 5] = (80, 20, 225)
                self.assertEqual(selected_league(frame), target_league)

                # mp_card_screen: owned filter (right + top) & blueprint modal (center + center)
                filter_frame = _blank_canvas(w, h)
                _paint_rect_bgr(filter_frame, (1120, 112, 110, 42), layout, (30, 235, 190), anchor="right", v_anchor="top")
                self.assertTrue(is_owned_filter_enabled_visual(filter_frame, bgr=True))

                bp_frame = _blank_canvas(w, h)
                bx, by, bw, bh = layout.roi_xywh_to_canvas(MP_BLUEPRINT_CLOSE_ROI_720P, "center", v_anchor="center")
                bp_frame[by : by + bh, bx : bx + bw] = (90, 20, 230)
                bp_frame[by + 16 : by + 36, bx + 16 : bx + 36] = (245, 245, 245)
                self.assertTrue(is_blueprint_modal_open(bp_frame))

                # mp_detail_match.Nameplate (left + top title, right + top rating)
                plate_rows = [
                    _word_box("BUGATTI", (170, 104, 140, 24), layout, anchor="left", v_anchor="top"),
                    _word_box("CHIRON", (170, 132, 140, 26), layout, anchor="left", v_anchor="top"),
                    _word_box("4,552/4,755", (860, 124, 160, 32), layout, anchor="right", v_anchor="top"),
                ]
                plate = Nameplate.read(plate_rows, frame=frame)
                self.assertEqual(plate.rating, 4552)
                self.assertIn("CHIRON", " ".join(t for _, _, t in plate.names))

                # mp_classic_screen.read_mp_detail_status (right + bottom PLAY/TD, center + bottom fuel)
                detail_frame = _blank_canvas(w, h)
                _paint_rect_bgr(detail_frame, MP_DETAIL_PLAY_BTN_ROI_720P, layout, (40, 240, 190), anchor="right", v_anchor="bottom")
                _paint_rect_bgr(detail_frame, MP_DETAIL_TD_ON_ROI_720P, layout, (40, 240, 190), anchor="right", v_anchor="bottom")
                detail_rows = [
                    _word_box("6/6", (560, 640, 80, 32), layout, anchor="center", v_anchor="bottom"),
                    _word_box("开始", (1060, 636, 90, 34), layout, anchor="right", v_anchor="bottom"),
                    _word_box("TOUCHDRIVE", (820, 610, 160, 28), layout, anchor="right", v_anchor="bottom"),
                    _word_box("开", (830, 654, 48, 28), layout, anchor="right", v_anchor="bottom"),
                    _word_box("关", (902, 654, 48, 28), layout, anchor="right", v_anchor="bottom"),
                ]
                status = read_mp_detail_status(detail_frame, detail_rows, bgr=True)
                self.assertEqual((status.fuel_cur, status.fuel_max), (6, 6))
                self.assertTrue(status.play_button_lit)
                self.assertTrue(status.playable)
                self.assertTrue(status.touchdrive_on)

    def test_daily_loot_n74_and_season_subpages_across_aspects(self) -> None:
        raw_cases = [
            ("16:10-adb-720", np.full((720, 1152, 3), 24, dtype=np.uint8), (800, 1280, 3)),
            ("16:10-canvas", _blank_canvas(1280, 800), (800, 1280, 3)),
            ("3:2-canvas", _blank_canvas(1280, 882), (882, 1280, 3)),
            ("16:9-canvas", _blank_canvas(1280, 720), (720, 1280, 3)),
            ("20:9-canvas", _blank_canvas(1600, 720), (720, 1600, 3)),
        ]
        for label, raw_frame, expected_shape in raw_cases:
            with self.subTest(aspect=label):
                canvas, layout = to_height_720p(raw_frame)
                self.assertEqual(canvas.shape, expected_shape)

                # Loot.read isotropically accepts raw ADB 16:10 (720x1152) without raising
                seen_rois: list[tuple[int, int, int, int]] = []
                loot = Loot(
                    SimpleNamespace(tasker=SimpleNamespace(stopping=False)),
                    _ROOT,
                    _ROOT / "debug",
                )
                loot.reader = FrameReader(
                    lambda _ctx: raw_frame,
                    lambda _ctx, img, roi: (seen_rois.append(roi) or []),
                    loot.check,
                )
                loot.read()
                self.assertEqual(loot.frame.shape, expected_shape)
                self.assertEqual(seen_rois[-1], (0, 0, expected_shape[1], expected_shape[0]))
                # _pt projects bottom-right "比赛" to right + bottom
                self.assertEqual(
                    loot._pt((1100, 650), "right", "bottom"),
                    layout.point_to_canvas((1100, 650), "right", v_anchor="bottom"),
                )

                # daily_loot.obstacle_guide & trade_prize accept non-16:9 frames
                guide_rows = [
                    _word_box("不要再显示", (460, 560, 160, 36), layout, anchor="center", v_anchor="center"),
                    _word_box("确认", (740, 560, 120, 36), layout, anchor="center", v_anchor="center"),
                    _word_box("障碍物提示", (480, 180, 240, 40), layout, anchor="center", v_anchor="center"),
                ]
                self.assertIsNone(obstacle_guide(canvas, guide_rows))  # clean non-matching check, never shape-rejected

                # daily_event_screen: tickets (right + top template + fraction), fueled_cards, start_status
                daily_img_dir = _ROOT / "assets/resource/image/daily_events"
                tpl = cv2.imdecode(np.fromfile(daily_img_dir / "tickets.png", np.uint8), cv2.IMREAD_COLOR)
                ticket_frame = _blank_canvas(canvas.shape[1], canvas.shape[0])
                tx, ty = layout.point_to_canvas((1055, 86), "right", v_anchor="top")
                th, tw = tpl.shape[:2]
                ticket_frame[ty : ty + th, tx : tx + tw] = tpl
                t_rows = [_word_box("8/10", (1120, 92, 90, 30), layout, anchor="right", v_anchor="top")]
                self.assertEqual(daily_tickets(ticket_frame, t_rows, daily_img_dir), 8)

                car_frame = _blank_canvas(canvas.shape[1], canvas.shape[0])
                badge_y = int(round(layout.y_to_canvas(389, "center")))
                car_frame[badge_y + 2 : badge_y + 20, 140:200] = (40, 235, 175)
                car_rows = [
                    {"text": "FORD GT", "box": [450, badge_y - 54, 120, 26], "confidence": 0.96},
                ]
                if layout.is_ultrawide:
                    # A floating fuel bar alone cannot establish card geometry on wide screens.
                    self.assertFalse(fueled_cards(car_frame, car_rows))
                    car_rows.clear()
                    for top in (220, 458):
                        car_frame[top:top+218, 115:551] = 165
                        y = top + round((194 if top < 360 else 200)*218/227)
                        car_rows.append(dict(text="FORD GT", box=[444, y-47, 96, 24], confidence=.96))
                    car_frame[406:425, 130:183] = (40, 240, 175)
                cards = fueled_cards(car_frame, car_rows)
                self.assertEqual(len(cards), 1)
                self.assertEqual(cards[0].title, "FORDGT")

                start_frame = _blank_canvas(canvas.shape[1], canvas.shape[0])
                _paint_rect_bgr(start_frame, MP_DETAIL_PLAY_BTN_ROI_720P, layout, (40, 240, 190), anchor="right", v_anchor="bottom")
                _paint_rect_bgr(start_frame, MP_DETAIL_TD_ON_ROI_720P, layout, (40, 240, 190), anchor="right", v_anchor="bottom")
                tpl_start = cv2.imdecode(np.fromfile(daily_img_dir / "start_two.png", np.uint8), cv2.IMREAD_COLOR)
                sx, sy = layout.point_to_canvas((1045, 620), "right", v_anchor="bottom")
                sh, sw = tpl_start.shape[:2]
                start_frame[sy : sy + sh, sx : sx + sw] = tpl_start
                st_rows = [
                    _word_box("开始2", (1070, 636, 90, 32), layout, anchor="right", v_anchor="bottom"),
                    _word_box("6/6", (560, 640, 80, 30), layout, anchor="center", v_anchor="bottom"),
                ]
                st = start_status(start_frame, st_rows, daily_img_dir, 2)
                self.assertIsNotNone(st)
                self.assertEqual((st.fuel_cur, st.fuel_max), (6, 6))
                self.assertTrue(st.playable)

                # n74_cards.badge, n74.completed_sidebar, n74.conditions (center-Y shifted)
                dy_c = int(round(layout.y_to_canvas(0, "center")))
                badge_frame = _blank_canvas(canvas.shape[1], canvas.shape[0])
                badge_frame[460 + dy_c : 504 + dy_c, 340:460] = (86, 5, 245)
                self.assertEqual(n74_badge(badge_frame, 400), "red")
                self.assertFalse(completed_sidebar(canvas))
                cond_rows = [
                    {"text": "1/3", "box": [370, 466 + dy_c, 60, 28], "confidence": 0.98},
                    {"text": "完成比赛", "box": [340, 520 + dy_c, 120, 28], "confidence": 0.98},
                ]
                self.assertEqual(n74_conditions(cond_rows, frame=canvas), {"完成比赛": [1, 3]})

                # season_special & daily_condition_event
                trial_frame = _blank_canvas(canvas.shape[1], canvas.shape[0])
                _paint_rect_bgr(trial_frame, (78, 512, 227, 32), layout, (140, 20, 225), anchor="left", v_anchor="bottom")
                trial_rows = [_word_box("免费试驾", (90, 514, 150, 26), layout, anchor="left", v_anchor="bottom")]
                self.assertTrue(unlimited_free_trial_fuel(trial_frame, trial_rows))
                self.assertFalse(stage_card_padlocked(canvas, 300))
                self.assertEqual(season_conditions(cond_rows, frame=canvas), {"完成比赛": [1, 3]})
                daily_goals, _meta = parse_daily_condition_cards(cond_rows, frame=canvas)
                self.assertEqual(daily_goals, {"完成比赛": [1, 3]})


class Batch3CrossAspectTests(unittest.TestCase):
    """Batch 3: duel_home_zone, duel_map_screen, duel_vehicle_screen, gauntlet_progress/guard/controls/daily_fsm."""

    def test_duel_home_zone_and_maps_and_cards_across_aspects(self) -> None:
        reference = {
            "tracks": [
                {"big": "上海", "small": "南京路"},
                {"big": "开罗", "small": "千塔之城"},
                {"big": "罗马", "small": "永恒之城"},
                {"big": "苏格兰", "small": "幽灵船"},
                {"big": "旧金山", "small": "城市冲刺"},
            ]
        }
        catalog = [
            {"id": "camaro", "title": "Chevrolet Camaro LT", "class": "D"},
            {"id": "chiron300", "title": "Bugatti Chiron Super Sport 300+", "class": "S"},
        ]

        for label, w, h in _CANVAS_CASES:
            with self.subTest(aspect=label, size=(w, h)):
                frame = _blank_canvas(w, h)
                layout = ViewportLayout.from_frame(frame)

                # 1. duel_home_zone (bottom white tab center + bottom, card anchors center + center)
                home_frame = _blank_canvas(w, h)
                _paint_rect_bgr(home_frame, (690, 630, 120, 55), layout, (255, 255, 255), anchor="center", v_anchor="bottom")
                home_rows = [
                    _word_box("世界系列赛", (298, 443, 112, 24), layout, anchor="center", v_anchor="center"),
                    _word_box("对决", (890, 391, 73, 40), layout, anchor="center", v_anchor="center"),
                    _word_box("赛区 V", (893, 432, 68, 26), layout, anchor="center", v_anchor="center"),
                ]
                hz = observe_home_zone(home_frame, ocr=home_rows)
                self.assertTrue(hz["zone_verified"])
                self.assertEqual(hz["selected_zone"], "五区")

                # 2. duel_map_screen: read_five_tracks_for_frame & read_defense_overview
                xs = (151, 385, 618, 852, 1086)
                five_rows = []
                for x, t in zip(xs, reference["tracks"]):
                    five_rows.append(_word_box(t["big"], (x, 212, 80, 22), layout, anchor="center", v_anchor="center"))
                    five_rows.append(_word_box(t["small"], (x, 242, 80, 22), layout, anchor="center", v_anchor="center"))
                parsed_five = read_five_tracks_for_frame(five_rows, reference, frame=frame)
                self.assertTrue(parsed_five["complete"])
                self.assertEqual(len(parsed_five["tracks"]), 5)

                overview_page = [
                    _word_box("防御", (72, 92, 60, 24), layout, anchor="left", v_anchor="top"),
                    _word_box("提升你的主场时间", (788, 650, 180, 28), layout, anchor="right", v_anchor="bottom"),
                ]
                overview_region = []
                for x, t in zip(xs, reference["tracks"]):
                    for target_list in (overview_page, overview_region):
                        target_list.append(_word_box(t["big"], (x, 198, 76, 16), layout, anchor="center", v_anchor="center"))
                        target_list.append(_word_box(t["small"], (x, 218, 76, 16), layout, anchor="center", v_anchor="center"))
                        target_list.append(_word_box("00:42.123", (x, 232, 76, 16), layout, anchor="center", v_anchor="center"))
                ov = read_defense_overview(overview_page, overview_region, reference, frame=frame)
                self.assertIsNotNone(ov)
                self.assertTrue(ov["complete"])

                # 3. duel_vehicle_screen: read_visible_cards & read_clipped_candidate
                dy_center = int(round(layout.y_to_canvas(0, "center")))
                card_words = [
                    {"text": "CHEVROLET", "confidence": 0.99, "box": [100, 325 + dy_center, 110, 20]},
                    {"text": "CAMARO LT", "confidence": 0.99, "box": [100, 345 + dy_center, 115, 20]},
                    {"text": "1,546", "confidence": 0.99, "box": [110, 205 + dy_center, 80, 25]},
                ]
                cards = read_visible_cards(frame, card_words, catalog)
                self.assertEqual(len(cards), 1)
                self.assertEqual(cards[0]["vehicle"]["id"], "camaro")
                self.assertEqual(cards[0]["performance"], [1546, None])
                self.assertEqual(cards[0]["card"][1], 168 + dy_center)

                clipped_left = w - 260
                clipped_words = [
                    {"text": "BUGATTI", "confidence": 0.99, "box": [clipped_left, 325 + dy_center, 110, 20]},
                    {"text": "CHIRON SUPER SPOR", "confidence": 0.99, "box": [clipped_left, 345 + dy_center, 180, 20]},
                ]
                clipped = read_clipped_candidate(clipped_words, catalog, frame=frame)
                self.assertIsNotNone(clipped)
                self.assertEqual(clipped["vehicle"]["id"], "chiron300")
                self.assertTrue(clipped["clipped"])

    def test_gauntlet_guard_progress_controls_and_fsm_across_aspects(self) -> None:
        # DailyGuard accepts ADB 16:10 (720x1152 -> 800x1280) and rejects unnormalized (900x1600)
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        guard_adb = DailyGuard(ctx, None, None, lambda _s: None, None)
        restored = guard_adb.keep(np.full((720, 1152, 3), 24, dtype=np.uint8), "observe")
        self.assertEqual(restored.shape, (800, 1280, 3))
        with self.assertRaises(Halt) as ctx_err:
            guard_adb.keep(np.zeros((900, 1600, 3), dtype=np.uint8), "observe")
        self.assertEqual(ctx_err.exception.reason, "invalid_frame")

        for label, w, h in _CANVAS_CASES:
            with self.subTest(aspect=label, size=(w, h)):
                frame = _blank_canvas(w, h)
                layout = ViewportLayout.from_frame(frame)

                # DailyGuard.tap accepts coordinates beyond 1280x720 when within canvas bounds
                io = DailyGuard(ctx, None, None, lambda _s: None, None)
                io.keep(frame, "observe")
                bottom_right_pt = gauntlet_coord("attack_play_btn", frame)
                with patch("ma9_agent.gauntlet_guard.click", return_value=True) as mock_click:
                    io.tap(bottom_right_pt, "tap_failed")
                    mock_click.assert_called_once_with(ctx, *bottom_right_pt)

                # DailyGuard.observe reads right+top balance and catches conflicts across all aspects
                rois = top_bar_currency_rois(frame)
                _paint_blue_token_icon(frame, rois["blue_token_icon"])
                bx, by, bw, bh = rois["blue_token_text"]
                cx, cy, cw, ch = rois["coin_text"]
                bal_rows = [
                    {"text": "25,000+", "box": [bx + 6, by + 6, bw - 12, bh - 12], "confidence": 0.99},
                    {"text": "9,500,000+", "box": [cx + 6, cy + 6, cw - 12, ch - 12], "confidence": 0.99},
                ]
                sample = io.observe(frame, bal_rows, "observe")
                self.assertEqual((sample.blue, sample.coins), (25000, 9500000))

                # gauntlet_progress.live_progress (left + bottom BOARD & center + center REWARD)
                board_rows = [_word_box("10/22", (150, 645, 70, 26), layout, anchor="left", v_anchor="bottom")]
                self.assertEqual(live_progress(board_rows, frame=frame), (10, 22))
                reward_rows = [_word_box("15/22", (230, 368, 70, 26), layout, anchor="center", v_anchor="center")]
                self.assertEqual(live_progress(reward_rows, reward=True, frame=frame), (15, 22))

                # folded_progress chevron (left + bottom)
                fold_frame = _blank_canvas(w, h)
                fx, fy, fw, fh = layout.roi_xywh_to_canvas((162, 681, 28, 20), "left", v_anchor="bottom")
                for i in (0, 3, 6, 8):
                    fold_frame[fy + 4 + i : fy + 7 + i, fx + 12 - i : fx + 16 - i] = 240
                    fold_frame[fy + 4 + i : fy + 7 + i, fx + 12 + i : fx + 16 + i] = 240
                fold_rows = [_word_box("每日挑战奖励", (185, 678, 120, 28), layout, anchor="left", v_anchor="bottom")]
                self.assertTrue(folded_progress(Sample(fold_frame, fold_rows, 25000, 9500000)))

                # gauntlet_daily_fsm.card_profile (5 centered plaques)
                prof_rows = []
                for base_x, txt in zip((152, 371, 590, 809, 1028), ("1,200D", "1,350D", "1,400D", "1,500C", "1,600C")):
                    prof_rows.append(_word_box(txt, (base_x - 45, 448, 90, 32), layout, anchor="center", v_anchor="center"))
                profile = card_profile(prof_rows, frame=frame)
                self.assertIsNotNone(profile)
                self.assertEqual(profile.ranks, (1200, 1350, 1400, 1500, 1600))
                self.assertTrue(profile.confirmed_sandbagger)

                # observe_gauntlet_screen + GauntletDailyStateMachine.decide on Challenge Opponents
                opp_frame = _blank_canvas(w, h)
                opp_rows = [
                    *bal_rows,
                    _word_box("选择对手", (80, 90, 140, 36), layout, anchor="left", v_anchor="top"),
                    _word_box("4/5", (495, 138, 70, 28), layout, anchor="center", v_anchor="top"),
                    _word_box("免费刷新", (1020, 128, 120, 30), layout, anchor="right", v_anchor="top"),
                    _word_box("10/22", (150, 645, 70, 26), layout, anchor="left", v_anchor="bottom"),
                ]
                for base_x in (252, 655, 1058):
                    _paint_rect_bgr(
                        opp_frame, (base_x - 60, 516, 120, 40), layout, (20, 130, 240), anchor="center", v_anchor="center"
                    )
                    opp_rows.append(
                        _word_box("挑战1", (base_x - 45, 520, 90, 32), layout, anchor="center", v_anchor="center")
                    )
                obs = observe_gauntlet_screen(opp_rows, frame=opp_frame, bgr=True)
                self.assertEqual(obs.screen, GauntletScreenState.CHALLENGE_OPPONENTS)
                self.assertEqual((obs.tickets_cur, obs.tickets_max), (4, 5))
                self.assertEqual((obs.gloves_cur, obs.gloves_max), (10, 22))
                self.assertIn("免费刷新", obs.refresh_button_text or "")

                # challenge_ticket_target verifies projected buttons on every aspect ratio
                opp_sample = Sample(opp_frame, opp_rows, 25000, 9500000)
                expected_challenge_pt = layout.point_to_canvas((1058, 536), "center", v_anchor="center")
                self.assertEqual(
                    challenge_ticket_target(opp_sample, obs, expected_challenge_pt),
                    expected_challenge_pt,
                )

                # gauntlet_controls._button & _confirmation verify right+top refresh & center+center modal
                policy = GauntletDailyPolicy(
                    mode=GauntletDailyMode.SANDBAG_DAILY,
                    allow_start_race=True,
                    allow_coin_refresh=True,
                )
                memory = GauntletDailyMemory()
                free_verdict = inspect_gauntlet_refresh_button("免费刷新", frame=opp_frame, allow_coin_refresh=True, bgr=True)
                btn_pt = gauntlet_refresh_button(opp_sample, policy, memory, free_verdict)
                self.assertEqual(btn_pt, layout.point_to_canvas((1080, 143), "right", v_anchor="top"))

                conf_frame = _blank_canvas(w, h)
                _paint_rect_bgr(conf_frame, (550, 502, 180, 52), layout, (30, 220, 140), anchor="center", v_anchor="center")
                conf_rows = [
                    _word_box("是否消耗 50,000 金币 刷新对手?", (450, 422, 360, 40), layout, anchor="center", v_anchor="center"),
                    _word_box("确定", (600, 512, 80, 32), layout, anchor="center", v_anchor="center"),
                ]
                coin_verdict = inspect_gauntlet_refresh_confirm_modal(
                    "是否消耗 50,000 金币 刷新对手?", frame=conf_frame, allow_coin_refresh=True, bgr=True
                )
                ok_pt, _body, ok_lbl = gauntlet_refresh_confirm(
                    Sample(conf_frame, conf_rows, 25000, 9500000), policy, memory, coin_verdict
                )
                self.assertEqual(ok_lbl, "确定")
                self.assertEqual(ok_pt, layout.point_to_canvas((640, 528), "center", v_anchor="center"))

                # State machine emits projected opponent inspect target (center + center)
                fsm = GauntletDailyStateMachine(policy)
                dec = fsm.decide(obs, frame=opp_frame, bgr=True)
                self.assertEqual(dec.action, GauntletActionKind.INSPECT_OPPONENT_INFO)
                self.assertEqual(dec.target, layout.point_to_canvas((1063, 252), "center", v_anchor="center"))

                # close_verified_modal finds centered pink close-X on opponent profile modal
                prof_frame = _blank_canvas(w, h)
                close_x = _paint_pink_close_x(prof_frame, (1159, 153), layout, anchor="center", v_anchor="center")
                prof_modal_rows = [
                    _word_box("对手信息", (560, 130, 160, 36), layout, anchor="center", v_anchor="center"),
                    _word_box("用户ID: 12345", (240, 190, 180, 28), layout, anchor="center", v_anchor="center"),
                    *prof_rows,
                ]
                prof_obs = observe_gauntlet_screen(prof_modal_rows, frame=prof_frame, bgr=True)
                self.assertEqual(prof_obs.screen, GauntletScreenState.OPPONENT_INFO_MODAL)
                prof_sample = Sample(prof_frame, prof_modal_rows, 25000, 9500000)
                tapped: list[tuple[int, int]] = []
                fake_io = MagicMock()
                fake_io.budget = None
                fake_io.read.side_effect = [prof_sample, opp_sample]
                fake_io.tap.side_effect = lambda pt, _reason: tapped.append(pt)
                close_verified_modal(
                    fake_io,
                    prof_sample,
                    prof_obs,
                    lambda s: observe_gauntlet_screen(s.words, frame=s.frame, bgr=True),
                )
                self.assertEqual(len(tapped), 1)
                self.assertLessEqual(abs(tapped[0][0] - close_x[0]), 4)
                self.assertLessEqual(abs(tapped[0][1] - close_x[1]), 4)


if __name__ == "__main__":
    unittest.main()
