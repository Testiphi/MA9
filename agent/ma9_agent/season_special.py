"""Shared Season Event runtime for linear Special Events (特殊赛事) and Weekend Rampage (周末爆冲).

Reuses N Vision 74's condition card parsing, local driving adaptations, settlement verification,
ticket/fuel guards, and resumable checkpoints while lifting N74-specific assumptions:
- Dynamic catalog vehicle header matching (no hardcoded ``HYUNDAINVISION74`` or ``428`` total).
- Position-independent ``赛季赛事`` entry via :mod:`ma9_agent.season_entry` (and explicit veto on
  Multiplayer Right ``周末对决``).
- Linear horizontal stage progression (``阶段1 .. 阶段N``) for ``特殊赛事`` with condition-gate
  backfill, GMT date-padlock detection, and strict store-banner avoidance (``x >= 297``).
- Single-stage condition progression for ``周末爆冲`` (no ``俱乐部奖励``/``单人奖励`` tabs or sidebar ``%``).
- Support for ``0``/``1``/``2`` single-race ticket costs, unlimited-fuel ``免费试驾`` stages, and
  multi-car ``车辆选择`` support stages.
"""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import re
import time

import cv2

from . import daily_event_screen as screen
from .daily_events import Hub, HuntResources, Ready, guard_reason, read_balances, require
from .daily_loot import Loot
from .mp_classic_screen import MPDetailStatus, read_mp_detail_status
from .mp_event_screen import _back_arrow
from .n74 import (
    Season,
    backfill_score,
    candidate_car,
    completed_sidebar,
    condition_dialog,
    conditions,
    fuel_seconds,
    local_plan,
    pending,
    progress_percent,
    ramp_ends,
    special_targets,
    stage_cards,
    waiting_levels,
)
from .n74_cards import (
    available_goals,
    badge,
    card_swipe_end,
    detail_stars,
    recovery_goals,
    requirement_stars,
    star_columns,
)
from .n74_options import refill_budget, ticket_wait_budget, wait_budget
from .season_entry import is_mp_weekend_showdown, match_catalog_car, open_season_event
from .viewport import layout_of_frame, try_to_height_720p

# Swipe the horizontal condition strip across upper card artwork (y=335) so we never
# touch or drag near paid ``跳过 [A] 20`` condition-skip buttons at y=530..578.
CARD_STRIP_SWIPE_Y = 335


def season_conditions(
    rows: list[dict],
    frame=None,
    directory: Path | None = None,
    *,
    required_stars: dict | None = None,
    read_timer=None,
) -> dict[str, list[int]]:
    """Parse condition cards on both standard strips and skippable-card strips (with ``跳过 20``)."""
    standard = conditions(
        rows,
        frame,
        directory,
        zero_cards=None,
        required_stars=required_stars,
        read_timer=read_timer,
    )
    if standard:
        return standard

    # Skippable-card layout (e.g. R34 Stage 2+): paid ``跳过 20`` sits at y=530..578,
    # shifting the counter pill up to cy in (405, 456) and condition label to (456, 522).
    layout = layout_of_frame(frame)
    canvas_w = layout.canvas_width
    dy = int(round(layout.y_to_canvas(405, "center") - 405))
    out: dict[str, list[int]] = {}
    for row in rows:
        x, y, w, h = row["box"]
        mid = x + w / 2.0
        cy = y + h / 2.0
        if not (198 < mid < canvas_w - 125 and 405 + dy < cy < 456 + dy):
            continue
        compact_txt = screen.compact(row["text"])
        m = re.fullmatch(r"[^\d]*(\d{1,2})/(\d{1,2})", compact_txt)
        if not m and frame is not None and directory is not None:
            full = re.fullmatch(r"[√✓✔/V1]?([1-9])1([1-9])", compact_txt)
            if (
                full
                and full[1] == full[2]
                and screen.match(
                    frame, directory, "earned_tick", (int(mid) - 56, 400 + dy, int(mid), 458 + dy), 0.94
                )
            ):
                m = full
        if not m:
            continue
        a, b = map(int, m.groups())
        if (
            frame is not None
            and directory is not None
            and 1 <= b <= 9
            and a == 10 + b
            and compact_txt == f"1{b}/{b}"
            and screen.match(
                frame, directory, "earned_tick", (int(mid) - 56, 400 + dy, int(mid), 458 + dy), 0.94
            )
        ):
            a = b
        if a > b and m[1].startswith(("3", "5")) and len(m[1]) == 2 and b < 10:
            a = int(m[1][1])
        if not (0 <= a <= b and b > 0):
            continue
        words = [
            item
            for item in screen.region(rows, (max(140, mid - 145), 456 + dy, mid + 145, 522 + dy), 0.53)
            if not item[2].startswith("跳过")
        ]
        label = "".join(t for _, _, t in sorted(words, key=lambda v: v[1]))
        if not label or label.endswith(":"):
            continue
        seconds = re.fullmatch(r"打破比赛用时纪录:([1-5]\d)秒", label)
        if seconds:
            label = "打破比赛用时纪录:00:" + seconds[1]
        label = label.removesuffix("秒")
        if ("用时" in label or "纪录" in label) and not re.fullmatch(
            r"打破比赛用时纪录:\d{1,2}:[0-5]\d(?:\.\d{3})?", label
        ):
            continue
        out[label] = [a, b]
        if frame is not None and a == 0 and required_stars is not None:
            cx = round(mid)
            if badge(frame, cx) == "red":
                stars = requirement_stars(frame, cx - 174)
                required_stars[label] = stars or required_stars.get(label)
    return out


def zero_ticket_cost(frame, rows: list[dict], directory: Path) -> bool:
    """Verify a lit lime ``开始 [ticket] 0`` button (e.g. Special Event Stage 1 free trial)."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return False
    if screen.ticket_cost(canvas, directory, detail=True) is not None:
        return False
    btn_text = screen.text_in(rows, layout.bounds_ltrb_to_canvas((1030, 609, 1205, 688), "right", v_anchor="bottom"), 0.45)
    if re.search(r"[1-9]", btn_text):
        return False
    rx0, ry0, rx1, ry1 = layout.bounds_ltrb_to_canvas((1030, 613, 1200, 689), "right", v_anchor="bottom")
    roi = canvas[ry0:ry1, rx0:rx1]
    matches = []
    for scale in screen._tall_scales(canvas):
        sample = screen._scaled_template(directory, "start_one", scale)
        if sample is None:
            return False
        prefix = sample[:, :round(96 * scale)]
        if roi.shape[0] < prefix.shape[0] or roi.shape[1] < prefix.shape[1]:
            continue
        _, score, _, (u, v) = cv2.minMaxLoc(cv2.matchTemplate(roi, prefix, cv2.TM_CCOEFF_NORMED))
        if score >= 0.965:
            matches.append((scale, rx0 + u, ry0 + v))
    if len(matches) != 1:
        return False
    scale, x, y = matches[0]
    # Sample the digit at exactly the scale of the verified start prefix.
    # No partial crops. The PC masks and digit topology remain in 720p space.
    l, t, r, b = (round(value * scale) for value in (99, 12, 120, 42))
    if scale != 1.0 and (x + r > rx1 or y + b > ry1):
        return False
    digit = canvas[y+t:y+b, x+l:x+r]
    if digit.shape != (b-t, r-l, 3):
        return False
    if scale != 1.0:
        digit = cv2.resize(digit, (21, 30), interpolation=cv2.INTER_AREA)
    lime_bg = (digit[:, :, 1] > 195) & (digit[:, :, 2] > 145) & (digit[:, :, 0] < 95)
    if float(lime_bg.mean()) < 0.45:
        return False
    dark = ((digit[:, :, 1] < 130) & (digit[:, :, 2] < 130)).astype("uint8")
    dark_px = int(dark.sum())
    if not (95 <= dark_px <= 245):
        return False
    rx, ry, rw, rh = cv2.boundingRect(dark)
    if not (10 <= rw <= 20 and 17 <= rh <= 28):
        return False
    contours, hierarchy = cv2.findContours(dark, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if hierarchy is None:
        return False
    outer = 0
    holes = 0
    for idx, node in enumerate(hierarchy[0]):
        area = cv2.contourArea(contours[idx])
        if node[3] == -1:
            if area >= 25:
                outer += 1
        elif area >= 9:
            holes += 1
    return outer == 1 and holes == 1


def detail_ticket_cost(frame, rows: list[dict], directory: Path) -> int | None:
    """Return ``0``, ``1``, or ``2`` for the verified ticket cost on a car detail ``开始`` button."""
    cost = screen.ticket_cost(frame, directory, detail=True)
    if cost in (1, 2):
        return cost
    if zero_ticket_cost(frame, rows, directory):
        return 0
    return None


def detail_tickets(frame, rows: list[dict], directory: Path) -> int | None:
    """Read the detail-page activity ticket meter, tolerating RapidOCR ``A10/10+`` icon merge."""
    direct = screen.tickets(frame, rows, directory, True)
    if direct is not None:
        return direct
    canvas, layout = try_to_height_720p(frame)
    if canvas is None or not screen.match(
        canvas, directory, "detail_tickets", layout.bounds_ltrb_to_canvas((988, 146, 1110, 214), "right", v_anchor="top")
    ):
        return None
    values: set[int] = set()
    for _, _, txt in screen.region(rows, layout.bounds_ltrb_to_canvas((1035, 154, 1210, 207), "right", v_anchor="top"), 0.90):
        m = re.fullmatch(r"[A今令]?(\d{1,2})/10\+?", txt)
        if m and 0 <= int(m[1]) <= 10:
            values.add(int(m[1]))
    return values.pop() if len(values) == 1 else None


def unlimited_free_trial_fuel(frame, rows: list[dict]) -> bool:
    """Verify an unlimited-fuel ``免费试驾`` car detail screen without any jerrycan or fuel tank."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return False
    if "免费试驾" not in screen.text_in(rows, layout.bounds_ltrb_to_canvas((75, 505, 395, 552), "left", v_anchor="bottom"), 0.78):
        return False
    if screen.text_in(rows, layout.bounds_ltrb_to_canvas((465, 595, 690, 702), "center", v_anchor="bottom"), 0.35) != "":
        return False
    if "跳过" in screen.text_in(rows, layout.bounds_ltrb_to_canvas((950, 595, 1250, 702), "right", v_anchor="bottom"), 0.35):
        return False
    mx0, my0, mx1, my1 = layout.bounds_ltrb_to_canvas((78, 512, 305, 544), "left", v_anchor="bottom")
    magenta = canvas[my0:my1, mx0:mx1]
    mag_mask = (magenta[:, :, 2] > 180) & (magenta[:, :, 0] > 100) & (magenta[:, :, 1] < 80)
    if float(mag_mask.mean()) < 0.35:
        return False
    jx0, jy0, jx1, jy1 = layout.bounds_ltrb_to_canvas((474, 640, 512, 688), "center", v_anchor="bottom")
    jerrycan = canvas[jy0:jy1, jx0:jx1]
    white_icon = jerrycan.min(axis=2) > 200
    return float(white_icon.mean()) <= 0.02


def season_start_status(
    frame,
    rows: list[dict],
    directory: Path,
) -> tuple[int, MPDetailStatus, bool] | None:
    """Read ``(ticket_cost, detail_status, unlimited_fuel)`` on a Season Event car detail page."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    cost = detail_ticket_cost(canvas, rows, directory)
    if cost is None:
        return None
    bx0, by0, bx1, by1 = layout.bounds_ltrb_to_canvas((1030, 609, 1195, 686), "right", v_anchor="bottom")
    clean: list[dict] = []
    start = False
    for word in rows:
        x, y, w, h = word["box"]
        text = screen.compact(word["text"])
        if bx0 < x + w / 2 < bx1 and by0 < y + h / 2 < by1:
            if re.fullmatch(r"开始[今令又A]?[012]?", text) and word.get("confidence", 0) >= 0.65:
                if re.search(r"\d", text) and not text.endswith(str(cost)):
                    return None
                start = True
                word = dict(word, text="开始")
            elif re.search(r"\d", text):
                return None
        clean.append(word)
    if not start:
        return None
    det = read_mp_detail_status(canvas, clean, require_verified_fuel=True)
    if det.blocked_reason or not det.play_button_lit or not det.touchdrive_on:
        return cost, det, False
    if det.fuel_cur is not None and det.fuel_max is not None:
        return cost, det, False
    if unlimited_free_trial_fuel(canvas, rows):
        unlimited_det = MPDetailStatus(
            play_button_lit=True,
            play_button_text="开始",
            blocked_by_star_up_or_unlock=False,
            blocked_reason=None,
            fuel_cur=6,
            fuel_max=6,
            touchdrive_on=True,
            playable=True,
        )
        return cost, unlimited_det, True
    return cost, det, False


def stage_card_padlocked(frame, left: int) -> bool:
    """Detect the cyan/white padlock badge on a locked Special Event stage card."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return False
    x1 = max(0, int(left) + 165)
    x2 = min(canvas.shape[1], int(left) + 235)
    if x2 - x1 < 35:
        return False
    dy = int(round(layout.y_to_canvas(355, "center") - 355))
    roi = canvas[355+dy:428+dy, x1:x2]
    white = roi.min(axis=2) > 215
    cyan = (roi[:, :, 0] > 110) & (roi[:, :, 1] > 75) & (roi[:, :, 2] < 55)
    return int(white.sum()) >= 250 and int(cyan.sum()) >= 900


def required_conditions(rows: list[dict], left: int | None = None, *, max_total: int = 999, frame=None) -> int | None:
    """Read a Special Event condition unlock requirement on overview cards or detail overlays."""
    layout = layout_of_frame(frame)
    if left is None:
        label = screen.text_in(rows, layout.bounds_ltrb_to_canvas((815, 415, 1245, 566), "right", v_anchor="center"), 0.85)
        m = re.fullmatch(r"你需要达成(\d{1,3})个条件来解锁该赛事[。.!]?", label)
    else:
        dy = int(round(layout.y_to_canvas(359, "center") - 359))
        label = screen.text_in(rows, (left + 72, 359 + dy, left + 169, 425 + dy), 0.90)
        m = re.fullmatch(r"(\d{1,3})", label)
    return int(m[1]) if m and 0 < int(m[1]) <= max_total else None


def dynamic_consistent_goals(
    goals: dict[str, list[int]],
    percent: int | None,
    prior: dict[str, list[int]] | None = None,
) -> bool:
    """Validate condition cards dynamically (any card count >= 1, with optional % or prior match)."""
    if not goals or any(not (0 <= a <= b and b > 0) for a, b in goals.values()):
        return False
    if percent is not None and percent != progress_percent(goals):
        return False
    if not prior:
        return True
    return goals.keys() == prior.keys() and all(
        b == prior[k][1] and prior[k][0] <= a <= prior[k][0] + 1 for k, (a, b) in goals.items()
    )


def linear_recovery_target(
    limit: int,
    history: dict,
    skipped: set[int],
    current: int | None = None,
    *,
    valid_fn=None,
) -> int | None:
    """Select the highest-yield unlocked earlier stage below ``limit`` for condition backfill."""
    candidates = []
    for level in range(1, limit):
        if (valid_fn and not valid_fn(level)) or level in skipped:
            continue
        item = history.get(str(level), {})
        goals = recovery_goals(item)
        if not goals:
            if item.get("goals"):
                continue
            score = (1, 0)
        else:
            score = backfill_score(goals)
            if not score[0]:
                continue
        last = item.get("last_race", {})
        recent = last.get("gained", [])
        available = {k: v for k, v in goals.items() if v[0] < v[1]}
        proven = backfill_score({k: v for k, v in available.items() if v[0]})[0]
        useful = backfill_score({k: v for k, v in available.items() if k in recent})[0]
        priority = max(1, proven) if last and not last.get("awaiting_scan") else score[0]
        if not last.get("awaiting_scan") and last.get("gained") == [] and item.get("reason") == "连续无进展":
            priority = 0
        deferred = item.get("reason") == "前置条件不足"
        candidates.append((not deferred, priority, useful, score[0], score[1], level == current, -level, level))
    return max(candidates)[-1] if candidates else None


class DynamicSeasonBase(Season):
    """Shared dynamic Season Event session lifting N74's hardcoded car/stage constants."""

    season_kind = "special_event"
    event_code = "SE"
    mode_label = "特殊赛事"
    tape_name = "season_special"
    default_hub_price = 2

    def valid_stage(self, level) -> bool:
        return type(level) is int and 1 <= level <= 30

    def next_stage(self, level: int) -> int | None:
        require(self.valid_stage(level), "非法阶段")
        return level + 1 if level < 30 else None

    def _car_detail_open(self) -> bool:
        return "性能分" in self.text and (
            "TOUCHDRIVE" in self.text.upper()
            or "跳过" in self.text
            or self.star_detail_hint()
        )

    def _bind_featured_car(self, car: str) -> None:
        if self.featured_car is None:
            self.featured_car = car
            slug = screen.key(car) or "default"
            state_dir = self.base_state_dir / slug
            state_dir.mkdir(parents=True, exist_ok=True)
            self.state = state_dir / "resume.json"
            self.label = f"{self.mode_label}·{car}"
            self.record("featured_car_bound", car=car, state=str(self.state))

    def _in_car_list(self) -> bool:
        return "车辆选择" in self.text and self.car_list()

    def featured_header(self, *, overview: bool = False) -> bool:
        if self._car_detail_open() or self._in_car_list():
            return False
        rect = self._bounds((172, 68, 535, 152) if overview else (142, 72, 535, 160), "left", "top")
        raw = screen.text_in(self.rows, rect, 0.72)
        target = self.featured_car or self.target_car
        car = match_catalog_car(raw, self.vehicles, target_car=target)
        if not car:
            return False
        self._bind_featured_car(car)
        return True

    # Reuse Season.read / return_label / recheck_receipt / wait_return_animation seamlessly.
    def title74(self) -> bool:
        return self.featured_header(overview=False)

    def review_stars(self, rows, reviews, expected):
        columns = star_columns(self.frame, rows, verify_column=self.reread_star_column)
        balance = read_balances(self.frame, self.rows)
        if (
            not columns
            or not balance
            or not self.valid_stage(expected)
            or condition_dialog(rows)
            or guard_reason(self.frame, [r for r in rows if screen.compact(r["text"]) != "¥"])
            or self.stage() != expected
        ):
            return False
        require(all(balance == b for _, _, b in reviews), "余额变化")
        self.save()
        reviews.extend((*column, balance) for column in columns)
        self.record("star_recheck", frame=self.n, count=len(columns))
        return True

    def bind_map(self, expected):
        plan = Loot.bind_map(self, expected)
        if plan and "spin" in self.targets and not self.ramps:
            saved = getattr(self, "previous_run", {})
            if (
                saved.get("map") == [plan.get(k) for k in ("city", "track", "event_id")]
                and saved.get("rating") == self.ready.rating
                and saved.get("car") == self.ready.car
                and saved.get("library") == self.track_digest
                and not saved.get("variant")
                and isinstance(saved.get("ramps"), list)
            ):
                self.ramps = [p for p in saved["ramps"] if type(p) is int and 5 <= p <= 92]
        try:
            variant = local_plan(plan, self.targets, self.ramps)
        except (ValueError, KeyError, TypeError) as exc:
            self.record("variant_rejected", reason=str(exc))
            return plan
        if variant is not plan:
            self.variant = f"{self.event_code.lower()}_" + "_".join(sorted(self.targets))
            self.record("local_strategy", name=self.variant, ramps=self.ramps)
        return variant

    def snapshot(self):
        b = self.stable()
        require(self.stage() == self.level, "阶段与目标不符")
        prior = None
        for attempt in range(6):
            if attempt:
                self.read(0.6)
                require(self.stable() == b and self.stage() == self.level, "静止复读票数时页面变化")
            n = screen.tickets(self.frame, self.rows, self.directory)
            if n is not None:
                require(prior is None or prior == n, "静止复读票数时页面变化")
                break
            n = self.reread_hub_tickets()
            if n is not None and prior is not None:
                require(prior == n, "静止复读票数时页面变化")
                self.record("hub_ticket_recheck", frame=self.n, tickets=n)
                break
            prior = n
        else:
            raise RuntimeError("未核实活动票余量")
        price = getattr(self, "stage_price", None)
        if price is None:
            price = self.default_hub_price
        return Hub(f"{self.event_code}-{self.level}", price, n, b, ())

    def wanted(self, title):
        return self.valid_stage(getattr(self, "level", None)) and title == f"{self.event_code}-{self.level}"

    def observe_detail(self, car):
        self.empty_reading = None
        self.safe()
        if "性能分" not in self.text or "TOUCHDRIVE" not in self.text.upper():
            self.detail_issue = "未进入可识别的车辆详情"
            self.record("detail_unreadable", frame=self.n, field=self.detail_issue)
            return None
        from .mp_detail_match import Nameplate
        from .screen_risk import CRITICAL, SPEND, spend_text

        words = self.rows
        plate = Nameplate.read(words, frame=self.frame)
        if not plate.rating and not plate.conflict:
            detail = self.reader.read(self.ctx, self.frame, self._roi((834, 104, 211, 62), "right", "top"))
            require(
                not (SPEND.search(spend_text(detail)) or CRITICAL.search(spend_text(detail))),
                "性能分复读遇到风险提示",
            )
            strong = [r for r in detail if r.get("confidence", 0) >= 0.91]
            value = Nameplate.read(strong, frame=self.frame).rating
            fragments = [
                t.split("/")[0].replace(",", "")
                for _, _, t in screen.region(words, self._bounds((840, 127, 1042, 161), "right", "top"), 0)
                if re.fullmatch(r"[\d,]+(?:/[\d,]+)?", t)
            ]
            if value and all(str(value).startswith(t) for t in fragments):
                words = words + strong
        rating = screen.verified_name(self.frame, words, self.directory, car, self.vehicles)
        if not rating:
            known = len(self.plate_proof.slices)
            rating = self.plate_proof.prove(words, car, self.vehicles, frame=self.frame)
            if len(self.plate_proof.slices) > known:
                self.record(
                    "plate_slices",
                    frame=self.n,
                    parts=sorted(self.plate_proof.slices),
                    proved=self.plate_proof.proved,
                )
                if getattr(self.args, "evidence", False):
                    self.save()
        parsed = season_start_status(self.frame, self.rows, self.directory)
        if parsed is not None:
            cost, det, unlimited = parsed
            if not det.blocked_reason and not unlimited and det.fuel_cur is None:
                if self.match("full6", self._bounds((500, 630, 595, 696), "center", "bottom"), 0.993):
                    fx, fy, fw, fh = self._roi((519, 647, 52, 33), "center", "bottom")
                    fuel = [dict(text="6/6", confidence=1.0, box=[fx, fy, fw, fh])]
                else:
                    fuel = self.reader.read(self.ctx, self.frame, self._roi((478, 629, 178, 68), "center", "bottom"))
                parsed = season_start_status(self.frame, self.rows + fuel, self.directory)
        cost, det, unlimited = parsed if parsed is not None else (None, None, False)
        tickets = detail_tickets(self.frame, self.rows, self.directory)
        balance = read_balances(self.frame, self.rows)
        missing = []
        if not rating:
            missing.append("车名或性能分")
        if det is None or cost is None:
            missing.append("开赛按钮或单场票价")
        else:
            if det.blocked_reason or not det.playable:
                missing.append(f"车辆可用状态（{det.blocked_reason or '不可开赛'}）")
            if not det.touchdrive_on:
                missing.append("智能操作")
            if not det.fuel_cur or not det.fuel_max or not 0 < det.fuel_cur <= det.fuel_max <= 12:
                missing.append("剩余油量")
        if tickets is None:
            missing.append("剩余票数")
        if balance is None:
            missing.append("余额")
        if (
            self.hunt
            and rating
            and det is not None
            and not det.blocked_reason
            and det.touchdrive_on
            and det.fuel_cur == 0
            and det.fuel_max
            and balance == self.base.balance
            and tickets is not None
            and self.base.tickets <= tickets <= self.base.tickets + 1
        ):
            self.empty_reading = Ready(car, rating, 0, det.fuel_max, tickets)
        if missing:
            self.detail_issue = "、".join(missing) + "未确认"
            self.record(
                "detail_unreadable",
                frame=self.n,
                rating=rating,
                plate=screen.text_in(self.rows, (168, 104, 453, 163), 0.5),
                tickets=tickets,
                cost=cost,
                unlimited=unlimited,
                balance_read=bool(balance),
                field=self.detail_issue,
                detail=det.to_dict() if det else None,
            )
            return None
        require(balance == self.base.balance, "开赛前蓝币或金币与赛事页不符")
        require(self.base.tickets <= tickets <= self.base.tickets + 1, "票数与赛事页不符")
        ready = Ready(car, rating, det.fuel_cur, det.fuel_max, tickets)
        self._last_detail_meta = (cost, unlimited)
        if getattr(self, "_star_samples", None) is not None:
            self._star_samples.append(detail_stars(self.frame))
            self._star_samples = self._star_samples[-2:]
        self.detail_issue = "车辆详情连续两次读取不一致"
        return ready

    def verify_car(self, car):
        self.plate_proof = screen.ScrollingTitle()
        prev = None
        prev_meta = None
        last_empty = None
        for step in range(getattr(self, "detail_reads", 35)):
            if step:
                self.read(0.38)
            self._last_detail_meta = None
            ready = self.observe_detail(car)
            meta = self._last_detail_meta
            empty = getattr(self, "empty_reading", None)
            if self.hunt and empty and empty == last_empty and not ready:
                self.hunt_resources.verify_detail(empty, empty=True)
                self.record("hunt_empty", car=car, capacity=empty.capacity, tickets=empty.tickets, frame=self.n)
                self.note(f"{car} · 已复核油量 0/{empty.capacity}，不买油")
                self.ready = None
                return False
            last_empty = empty
            if ready and ready == prev and meta is not None and meta == prev_meta:
                cost, unlimited = meta
                self.stage_price = cost
                self.unlimited_fuel = unlimited
                self.base = replace(self.base, price=cost)
                if self.hunt:
                    self.hunt_resources.verify_detail(ready)
                    previous = self.hunt_resources.previous
                    self.record(
                        "hunt_resources",
                        car=ready.car,
                        fuel=ready.fuel,
                        capacity=ready.capacity,
                        unlimited_fuel=unlimited,
                        previous_start_fuel=previous.fuel if previous else None,
                        tickets=ready.tickets,
                        price=cost,
                        frame=self.n,
                    )
                self.ready = ready
                if getattr(self.args, "evidence", False):
                    self.save()
                self.car_detail = dict(vehicle_title=car, rating=ready.rating)
                self.fuel_detail = dict(
                    fuel_cur=ready.fuel, fuel_max=ready.capacity, unlimited=unlimited
                )
                fuel_label = "无限试驾" if unlimited else f"{ready.fuel}/{ready.capacity}"
                self.note(
                    f"{car} · {ready.rating} 分 · 油 {fuel_label} · 票 {ready.tickets}/10 · 单场 {cost} 票"
                )
                return True
            prev = ready
            prev_meta = meta
        raise RuntimeError(f"{self.label} · {car} · {self.detail_issue} · 帧 {self.n}")

    def _pick_from_car_list(self) -> bool:
        """Select a fueled eligible support car if a stage opens ``车辆选择`` instead of a single detail."""
        previous = None
        reversed_once = False
        for step in range(10):
            self.safe()
            require(self.car_list(), "车辆列表未出现或已变化")
            require(read_balances(self.frame, self.rows) == self.base.balance, "选车时余额不一致")
            cards = screen.fueled_cards(self.frame, self.rows)
            self.record("support_car_cards", page=step, visible=[c.title for c in cards])
            if cards:
                chosen = cards[0]
                self.read(0.22)
                self.safe()
                require(self.car_list(), "复核时已离开车辆列表")
                again = [
                    c
                    for c in screen.fueled_cards(self.frame, self.rows)
                    if abs(c.x - chosen.x) <= 5 and c.y == chosen.y
                ]
                if len(again) == 1:
                    require(read_balances(self.frame, self.rows) == self.base.balance, "车辆复核时余额变化")
                    if getattr(self.args, "evidence", False):
                        self.save()
                    self.tap(again[0].x, again[0].y, f"选择阶段车辆 {again[0].title or 'fueled'}")
                    self.read(2.0)
                    return True
                continue
            bx0, by0, bx1, by1 = self._bounds((72, 215, 1215, 655), "stretch", "center")
            body = self.frame[by0:by1, bx0:bx1]
            if previous is not None and body.shape == previous.shape and cv2.absdiff(body, previous).mean() < 4:
                if reversed_once:
                    break
                reversed_once = True
                previous = None
            else:
                previous = body.copy()
            if not reversed_once:
                self.swipe(self._pt((1001, 311), "center", "center"), self._pt((254, 311), "center", "center"), 620)
            else:
                self.swipe(self._pt((254, 311), "center", "center"), self._pt((1001, 311), "center", "center"), 620)
        self.skip_reason = "缺油或无可用车辆"
        return False

    def inspect_car(self):
        self.last_unit_due = None
        self.car_stars = None
        self.opened_from_car_list = False
        if self.level in getattr(self, "star_blocked", {}):
            self.assigned = self.star_blocked[self.level]
            self.skip_reason = "前置条件不足"
            return False
        self.base = self.snapshot()
        if getattr(self, "returned_ticket", None) is not None:
            require(self.base == self.returned_ticket, "补票前赛事或票数变化")
            self.returned_ticket = None
        require(self.valid_stage(self.level), "非法条件阶段")
        self.wait_for_ticket_rollover()
        pos = self.button("继续", self._bounds((975, 620, 1240, 710), "right", "bottom"))
        require(pos, "继续按钮未确认")
        self.tap(*pos, f"{self.event_code} condition details")
        self.read(1.35)
        self.save()
        for _ in range(4):
            if self.car_list() or self._car_detail_open():
                break
            self.read(0.4)
        if self.car_list():
            self.opened_from_car_list = True
            if not self._pick_from_car_list():
                self.back()
                return False
            self.save()
        if self.star_detail_hint():
            self.leave_star_detail(self.level, self.assigned, self.base)
            if self.opened_from_car_list and self.car_list():
                self.back()
            self.skip_reason = "前置条件不足"
            return False
        self.safe()
        car = candidate_car(self.rows, self.vehicles)
        for _ in range(8):
            if car:
                break
            self.read(0.45)
            self.safe()
            car = candidate_car(self.rows, self.vehicles)
        require(car, "指定车型未确认")
        require(self.assigned in (None, car) or self.opened_from_car_list, "同阶段的指定车辆变化")
        self.assigned = car
        self.record("assigned", car=car, stage=self.level, from_list=self.opened_from_car_list)
        max_total = getattr(self, "total", None) or 999
        needed = required_conditions(self.rows, max_total=max_total, frame=getattr(self, "frame", None))
        if needed:
            self.read(0.6)
            self.safe()
            require(required_conditions(self.rows, max_total=max_total, frame=getattr(self, "frame", None)) == needed, "解锁条件复读不一致")
            self.save()
            self.required = needed
            self.back()
            if self.opened_from_car_list and self.car_list():
                self.back()
            self.stable()
            require(self.stage() == self.level, "锁定阶段不符")
            if self.has_overview():
                self.back()
                self.overview()
            self.skip_reason = "前置条件不足"
            return False
        if self.unavailable():
            self.back()
            if self.opened_from_car_list and self.car_list():
                self.back()
            return False
        initial_timer = fuel_seconds(self.rows, frame=getattr(self, "frame", None))
        self._star_samples = []
        if not self.verify_car(car):
            self.back()
            if self.opened_from_car_list and self.car_list():
                self.back()
            return False
        if (
            getattr(self, "required_stars", None)
            and len(self._star_samples) == 2
            and (not self._star_samples[0] or self._star_samples[0] != self._star_samples[1])
        ):
            self.read(0.38)
            require(self.observe_detail(car) == self.ready, "车辆页变化")
        stars = self._star_samples[0] if len(self._star_samples) == 2 else None
        if stars and self._star_samples[1] == stars:
            self.car_stars = stars[0]
            self.record("detail_stars", stage=self.level, car=car, lit=stars[0], total=stars[1])
        current_timer = fuel_seconds(self.rows, frame=getattr(self, "frame", None))
        if (
            not self.unlimited_fuel
            and self.ready.fuel == 1
            and initial_timer
            and current_timer
            and 0 <= initial_timer - current_timer <= 3
        ):
            self.last_unit_due = int(time.time()) + current_timer
        return True

    def leave_car_screen(self) -> None:
        self.back()
        if getattr(self, "opened_from_car_list", False) and self.car_list():
            self.back()

    def play_one(self):
        require(self.racing and self.remaining > 0 and self.valid_stage(self.level), "未授权开赛")
        if not self.inspect_car():
            return False
        car = self.assigned
        effective_pct = (
            self.percent if self.percent is not None else progress_percent(self.current_goals)
        )
        if getattr(self, "required_stars", None):
            available = available_goals(
                self.current_goals, self.required_stars, self.car_stars, verified_only=True
            )
            self.targets = special_targets(
                self.current_goals,
                effective_pct,
                requirements=self.required_stars,
                stars=self.car_stars,
            )
            if not (pending(available) or "shockwave" in self.targets):
                self.skip_reason = "仅余暂缓条件"
                self.leave_car_screen()
                return False
        price = self.base.price
        if price > 0 and self.base.tickets < price:
            if not self.refill.enabled or self.refill.spent:
                self.leave_car_screen()
                self.snapshot()
                self.skip_reason = "余票不足，未授权或本次补票额度已用尽"
                self.no_tickets = True
                return False
            self.leave_car_screen()
            self.base = self.snapshot()
            require(self.refill_tickets(), "refill")
            return self.play_one()
        self.event = self.base.title
        self.tape = self.race_time = self.after = None
        self.summary = {}
        self.variant = None
        started = time.monotonic()
        checked = None
        try:
            require(self.drive(None), "比赛结果未确认")
            self.settle(self.base.balance)
            balance = self.after.balance
            require(
                all(x >= y for x, y in zip(self.without_hall(balance), self.base.balance)),
                "赛后余额下降",
            )
            low_expected = self.ready.tickets - price
            high_expected = min(10, self.ready.tickets - price + 1)
            require(low_expected <= self.after.tickets <= high_expected, "赛后票数异常")
            checked = balance
            self.hunt_resources.settled(self.ready, self.after)
            self.controls.settled(self.bound_map.get("track"))
            self.ramps = ramp_ends(self.tape.rows) if self.tape else []
            self.record(
                "receipt",
                stage=self.level,
                car=car,
                price=price,
                unlimited_fuel=self.unlimited_fuel,
                track=self.bound_map.get("track"),
                time=self.race_time,
                tickets=self.after.tickets,
                balance=checked,
            )
            self.note(
                f"阶段 {self.level} · {self.bound_map.get('track')} · {self.race_time or '成绩未识别'} · 剩 {self.after.tickets} 票"
            )
            require(not self.map_misses and not self.map_conflict, "加载页赛道未确认或与本阶段冲突")
            require(not self.controls.io.drive_blocked, "检测到操控异常，需先复核触摸设置")
            return True
        finally:
            if self.tape is not None:
                self.tape.settings.update(
                    event=self.event, tickets_used=price, route_variant=self.variant
                )
                self.store_tape(
                    self.args.rounds - self.remaining,
                    self.bound_map,
                    self.base.balance,
                    checked,
                    started,
                )

    def read_card_page(self, goals, step):
        balance = self.stable()
        for attempt in range(3):
            if attempt:
                self.record("card_recheck", frame=self.n, stage=self.level)
                self.read(0.25 * attempt)
                require(self.stable(self.level) == balance, "余额变化")
                require(self.stage() == self.level, "stage mismatch")
            self.save()
            requirements = {}
            current = season_conditions(
                self.rows,
                self.frame,
                self.directory,
                required_stars=requirements,
                read_timer=self.read_timer_card,
            )
            if (
                not current
                or any(current[k] != goals[k] for k in current.keys() & goals.keys())
                or any(
                    n and self.required_stars.get(k) not in (None, n)
                    for k, n in requirements.items()
                )
            ):
                continue
            repeated = step >= 1 and current.keys() <= goals.keys()
            layout = self.layout()
            canvas_w = layout.canvas_width
            dy_c = int(round(layout.y_to_canvas(467, "center") - 467))
            clipped_std = "/" in screen.text_in(self.rows, (canvas_w - 125, 467 + dy_c, canvas_w, 506 + dy_c), 0)
            clipped_skip = "/" in screen.text_in(self.rows, (canvas_w - 125, 405 + dy_c, canvas_w, 456 + dy_c), 0)
            clipped = repeated and (clipped_std or clipped_skip)
            if not clipped or attempt == 2:
                for key_name, minimum in requirements.items():
                    if minimum or key_name not in self.required_stars:
                        self.required_stars[key_name] = minimum
                return current, repeated and not clipped
        raise RuntimeError("条件进度未识别")

    def scan_pages(self):
        self.stable()
        require(self.stage() == self.level, "stage mismatch")
        goals = {}
        self.required_stars = {}
        if "俱乐部成员" in self.text or "俱乐部奖励。" in self.text or "缺少了谁" in self.text:
            single = self.button("单人奖励", self._bounds((955, 145, 1250, 220), "right", "top"))
            require(single, "单人奖励标签未确认")
            self.tap(*single, "single")
            self.read(0.9)
            self.stable()
        self.swipe(self._pt((290, CARD_STRIP_SWIPE_Y), "center", "center"), self._pt((1120, CARD_STRIP_SWIPE_Y), "center", "center"))
        if self.long_strip_reset:
            self.stable()
            self.swipe(self._pt((290, CARD_STRIP_SWIPE_Y), "center", "center"), self._pt((1120, CARD_STRIP_SWIPE_Y), "center", "center"))
        completed = 0
        for step in range(7):
            current, repeated = self.read_card_page(goals, step)
            completed = completed + 1 if completed_sidebar(self.frame) else 0
            self.record("cards", stage=self.level, goals=current)
            if repeated:
                break
            goals.update(current)
            end_x, _ = card_swipe_end(self.frame, step)
            self.swipe(self._pt((1050, CARD_STRIP_SWIPE_Y), "center", "center"), self._pt((end_x, CARD_STRIP_SWIPE_Y), "center", "center"), 850)
        else:
            raise RuntimeError("未确认末页")
        match = re.search(r"(\d{1,3})%", screen.text_in(self.rows, self._bounds((40, 570, 137, 690), "left", "bottom")))
        self.percent = int(match[1]) if match else (100 if completed >= 2 else None)
        if completed >= 2:
            require(self.percent == 100, "完成标记和阶段进度冲突")
        self.record(
            "progress",
            stage=self.level,
            goals=goals,
            percent=self.percent,
            required_stars=self.required_stars,
        )
        return goals

    def scan(self, prior=None):
        first_unverified = None
        for attempt in range(3):
            goals = self.scan_pages()
            if self.percent is not None or prior is not None:
                if dynamic_consistent_goals(goals, self.percent, prior):
                    return goals
            else:
                if dynamic_consistent_goals(goals, None, None):
                    if first_unverified is not None and list(first_unverified.items()) == list(
                        goals.items()
                    ):
                        self.record("two_pass_strip_verified", stage=self.level, cards=len(goals))
                        return goals
                    first_unverified = goals
                    continue
            self.record("inconsistent_cards", stage=self.level, goals=goals, percent=self.percent)
            if not attempt:
                self.note("单人条件读数不一致，复核阶段后重新翻页")
        raise RuntimeError("条件读数与阶段进度不符，未继续")

    def has_overview(self) -> bool:
        return True

    def setup(self):
        from .drive_recovery import DriveSession

        self.base_state_dir = self.log.parent
        self.target_car = None
        raw_target = getattr(self.args, "car", None)
        if raw_target:
            matched = match_catalog_car(raw_target, self.vehicles)
            require(matched, f"未能在车辆目录中唯一匹配车型：{raw_target}")
            self.target_car = matched
        self.featured_car = None
        self.state = self.base_state_dir / "resume.json"
        if self.target_car:
            self._bind_featured_car(self.target_car)
        self.refill_limit = refill_budget(self.args)
        self.wait_remaining = wait_budget(self.args)
        self.ticket_wait_remaining = ticket_wait_budget(self.args)
        self.refills_used = 0
        self.refill_tokens = 0
        self.no_tickets = False
        self.overrides = {}
        self.auto = getattr(self.args, "auto", False)
        self.gate = None
        self.required = None
        self.date_locked = False
        self.unavailable_levels = set()
        self.star_blocked = {}
        self.rechecked = set()
        self.failed = {}
        self.stage_price = self.default_hub_price
        self.unlimited_fuel = False
        self.long_strip_reset = False
        self.expected_total = None
        if not self.featured_car:
            self.label = self.mode_label
        self.tape_prefix = self.tape_mode = self.tape_name
        self.prepare_tracks()
        self.remaining = self.args.rounds
        self.controls = DriveSession(
            self.ctx,
            self.root,
            self.label,
            self.reader.capture,
            self.control_rows,
            time.sleep,
            self.check,
        )
        self.read()
        self.note(
            f"核对{self.mode_label} · 最多 {self.remaining} 场 · 补票上限 {self.refill_limit} 次 · 不买油"
        )

    def recover(self):
        pending_list = list(self.refill.pending())
        if not pending_list and self.dismiss_huawei():
            from .n74_entry import season_label
            from .screen_risk import risk_words

            for _ in range(28):
                self.check()
                if season_label(self.rows, frame=self.frame) and read_balances(self.frame, self.rows):
                    break
                require(not risk_words(self.rows), "未确认华为推广后的游戏主页")
                self.read(0.5)
            else:
                raise RuntimeError("未确认华为推广后的游戏主页")
        if not pending_list and "补充票券" in self.text and "所有票券" in self.text:
            from .daily_event_tickets import parse_quote

            last = None
            for _ in range(2):
                self.read(0.5)
                prices = self.reader.read(self.ctx, self.frame, self._roi((250, 460, 100, 80), "center", "center"))
                quote = parse_quote(self.frame, self.rows, prices, self.directory)
                close = screen.match(
                    self.frame, self.directory, "refill_close", self._bounds((1106, 140, 1207, 223), "center", "center"), 0.98
                )
                require(
                    quote and close and (last is None or last == (quote, close)),
                    "未核实活动票报价页",
                )
                last = quote, close
            self.tap(*close, "关闭旧票价页，重新核车")
            self.read(1.4)
            self.stable()
        if pending_list:
            require(len(pending_list) == 1 and "票券已满" in self.text, "有待核对的补票账本，暂停")
            info = json.loads(pending_list[0].read_bytes())
            m = re.fullmatch(rf"{self.event_code}-(\d+)", info.get("event", ""))
            require(m and self.valid_stage(int(m[1])), f"补票账本不属于 {self.mode_label}")
            self.level = int(m[1])
            self.resume_refill()
            require(not list(self.refill.pending()), "补票回执未确认")
        if (self.star_detail_hint() or self._car_detail_open() or self.car_list()) and _back_arrow(
            self.frame
        ):
            self.safe()
            self.back()
            if self.car_list() and _back_arrow(self.frame):
                self.safe()
                self.back()

    def load_saved_state(self) -> dict:
        if not self.state.exists():
            return {}
        try:
            data = json.loads(self.state.read_bytes())
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        if self.featured_car and data.get("featured_car") not in (None, self.featured_car):
            return {}
        return data

    def checkpoint(self, status, resume, goals=None):
        previous = self.load_saved_state()
        if getattr(self, "total", None) is None:
            if isinstance(previous.get("total"), int):
                self.total = previous["total"]
            elif not self.has_overview() and goals:
                self.total = sum(b for _, b in goals.values())
        super().checkpoint(status, resume, goals=goals)
        target = self.state if getattr(self, "racing", True) else self.log / "preview.json"
        if target.is_file():
            try:
                payload = json.loads(target.read_bytes())
                if self.featured_car:
                    payload["featured_car"] = self.featured_car
                payload["season_kind"] = self.season_kind
                if getattr(self, "total", None) is None and "total" not in previous:
                    payload["total"] = None
                target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf8")
            except (OSError, ValueError):
                pass


class SpecialEventSession(DynamicSeasonBase):
    """Multi-stage linear Special Event (特殊赛事, e.g. Nissan Skyline GT-R R34)."""

    season_kind = "special_event"
    event_code = "SE"
    mode_label = "特殊赛事"
    tape_name = "season_special"
    default_hub_price = 0

    def is_overview(self) -> bool:
        if self._car_detail_open() or self._in_car_list():
            return False
        if "进程" not in screen.text_in(self.rows, (65, 80, 175, 132), 0.78):
            return False
        counter_txt = screen.text_in(self.rows, (180, 140, 475, 192), 0.78)
        if not re.search(r"\d{1,3}/\d{2,4}条件", counter_txt):
            return False
        return self.featured_header(overview=True)

    def overview(self):
        self.safe()
        require(self.featured_header(overview=True) and "进程" in self.text, "特殊赛事总览未确认")
        parts = screen.region(self.rows, (180, 140, 475, 192), 0.85)
        counter = r"[>》]?(\d{1,3})/(\d{2,4})条件"
        pct = re.fullmatch(
            r"(\d{1,3}(?:\.\d{1,2})?)%",
            screen.text_in(self.rows, (50, 115, 185, 168), 0.85),
        )
        m = re.fullmatch(counter, "".join(t for _, _, t in parts))
        if pct and len(parts) == 2 and abs(parts[0][1] - parts[1][1]) <= 12:
            if parts[0][2] == "1":
                m = re.fullmatch(counter, parts[1][2])
            elif parts[1][2] == "1":
                m = re.fullmatch(counter, parts[0][2])
        require(m, "特殊赛事总进度未确认")
        done, total = map(int, m.groups())
        require(0 <= done <= total and 20 <= total <= 999, "特殊赛事总进度异常")
        if self.expected_total is None:
            self.expected_total = total
        require(total == self.expected_total, "特殊赛事总条件数发生变化")
        if pct:
            require(abs(float(pct[1]) - 100.0 * done / total) <= 0.08, "总进度与百分比不符")
        self.done, self.total = done, total
        return [self.done, self.total]

    def _ranking_stage_open(self) -> bool:
        return (
            self.featured_header(overview=False)
            and ("排行榜" in self.text or "排名奖励" in self.text)
            and "俱乐部奖励" not in self.text
        )

    def enter(self, level: int) -> bool:
        require(self.valid_stage(level), "非法阶段")
        self.required = None
        self.date_locked = False
        self.assigned = None
        self.stage_price = self.default_hub_price
        self.unlimited_fuel = False
        prev_strip = None
        stalled_right = 0
        max_seen = 0

        for attempt in range(14):
            progress = self.overview()
            self.save()
            self.record("overview", target=level, progress=progress)
            cards = stage_cards(self.rows, frame=self.frame)
            if not cards:
                if attempt == 13:
                    raise RuntimeError("未识别阶段卡")
                self.read(0.55)
                continue
            max_seen = max(max_seen, max(cards))
            layout = self.layout()
            canvas_w = layout.canvas_width
            dy_c = int(round(layout.y_to_canvas(263, "center") - 263))
            target = cards.get(level)
            if target and 290 <= target < canvas_w - 195:
                area = (target - 15, 263 + dy_c, min(target + 313, canvas_w), 683 + dy_c)
                detail = screen.text_in(self.rows, area, 0.55)
                needed = required_conditions(self.rows, target, max_total=self.total, frame=self.frame)
                padlocked = stage_card_padlocked(self.frame, target)
                self.read(0.55)
                require(self.overview() == progress, "总览进度变化")
                fresh_cards = stage_cards(self.rows, frame=self.frame)
                if (
                    cards.keys() != fresh_cards.keys()
                    or any(abs(x - fresh_cards[k]) > 4 for k, x in cards.items())
                    or required_conditions(self.rows, fresh_cards[level], max_total=self.total, frame=self.frame)
                    != needed
                    or stage_card_padlocked(self.frame, fresh_cards[level]) != padlocked
                ):
                    self.record("gate_recheck", stage=level)
                    continue
                if needed and self.done < needed:
                    self.required = needed
                    self.record(
                        "locked",
                        stage=level,
                        required=needed,
                        done=self.done,
                        short=max(0, needed - self.done),
                    )
                    return False
                if padlocked or re.search("条件|解锁", detail):
                    self.date_locked = True
                    self.record("date_or_padlock_locked", stage=level, detail=detail)
                    return False
                tap_x = max(380, min(canvas_w - 100, target + 175))
                self.tap(tap_x, 434 + dy_c, f"特殊赛事 阶段{level}")
                self.read(1.6)
                if self.is_overview():
                    self.date_locked = True
                    self.record("stage_unopened", stage=level)
                    return False
                if self._ranking_stage_open():
                    self.record("ranking_stage_skipped", stage=level)
                    self.back()
                    self.overview()
                    self.date_locked = True
                    return False
                self.stable(expected=level)
                require(self.stage() == level, "阶段不符")
                self.level = level
                return True

            sx0, sy0, sx1, sy1 = self._bounds((285, 215, 1265, 665), "stretch", "center")
            strip = self.frame[sy0:sy1, sx0:sx1].copy()
            if min(cards) > level:
                prev_strip = None
                self.swipe(self._pt((440, 434), "center", "center"), self._pt((1070, 434), "center", "center"), 840)
            else:
                if prev_strip is not None and strip.shape == prev_strip.shape and float(cv2.absdiff(strip, prev_strip).mean()) < 2.5:
                    stalled_right += 1
                    if stalled_right >= 2 and max_seen < level:
                        self.end_of_stages = True
                        self.record("end_of_stages", max_stage=max_seen, requested=level)
                        return False
                else:
                    stalled_right = 0
                prev_strip = strip
                self.swipe(self._pt((1090, 434), "center", "center"), self._pt((446, 434), "center", "center"), 840)
        raise RuntimeError("未找到目标阶段")

    def pick_recovery(self, done: int) -> int | None:
        limit, required = self.gate
        if required is not None and done >= required:
            return limit
        history = self.load_saved_state().get("history", {})
        waiting = {
            lvl
            for lvl in range(1, limit)
            if history.get(str(lvl), {}).get("reason") in ("缺油", "已用完本次油量")
            and isinstance(history.get(str(lvl), {}).get("fuel_due"), int)
            and 0 < history[str(lvl)]["fuel_due"] - time.time() <= 43200
        }
        skipped = self.unavailable_levels | waiting
        return linear_recovery_target(
            limit,
            history,
            skipped,
            getattr(self, "level", None),
            valid_fn=self.valid_stage,
        )

    def visit(self, target: int | None, *, blocked: bool = False) -> None:
        self.end_of_stages = False
        while True:
            if target is None:
                break
            if not blocked and self.enter(target):
                if getattr(self, "date_locked_stage", None) == target:
                    self.date_locked_stage = None
                if self.gate and self.gate[0] == target:
                    self.gate = None
                    self.unavailable_levels.discard(target)
                    self.failed.pop(target, None)
                self.checkpoint("advance", target)
                return
            blocked = False
            if getattr(self, "end_of_stages", False):
                if self.auto and not self.gate:
                    self.gate = (target, None)
                    target = self.pick_recovery(self.done)
                    continue
                break
            self.unavailable_levels.add(target)
            if self.required:
                reason = f"解锁需要 {self.required} 个条件"
            elif self.date_locked:
                self.date_locked_stage = target
                reason = "未到开放时间或排名赛阶段"
            else:
                reason = "未核实解锁条件"
            self.failed[target] = reason
            self.note(f"阶段 {target} · {self.done}/{self.total} · {reason}")
            self.checkpoint("locked", target)
            if not self.auto:
                self.level = None
                return
            if self.required and self.done < self.required:
                if not self.gate or target >= self.gate[0]:
                    self.gate = (target, self.required)
                target = self.pick_recovery(self.done)
                continue
            if self.date_locked:
                if not self.gate:
                    self.gate = (target, None)
                target = self.pick_recovery(self.done)
                continue
            self.level = None
            return

        if self.gate and self.gate[1]:
            level, self.required = self.gate
            self.checkpoint("locked", level)
            self.note(
                f"本轮已无可用回补项目 · {self.done}/{self.total} · 阶段 {level} 还差 {self.required - self.done}"
            )
        else:
            self.checkpoint("end", None)
            self.note(f"本轮可用阶段已检查 · {getattr(self, 'done', 0)}/{getattr(self, 'total', 0)}")
        self.level = None

    def advance(self) -> None:
        self.overview()
        self.refresh_empty()
        target = self.next_stage(self.level)
        if self.auto and (self.gate or not target):
            if not self.gate:
                self.gate = (31, None)
            target = self.pick_recovery(self.done)
            self.record(
                "recovery",
                done=self.done,
                target=target,
                gate=self.gate,
                excluded=sorted(self.unavailable_levels),
            )
        self.visit(target)

    def play(self):
        self.setup()
        self.recover()
        entered_car = open_season_event(
            self,
            kind="special_event",
            target_car=self.target_car,
            inside_predicate=lambda: self.is_overview() or self.condition_page(),
        )
        if entered_car:
            self._bind_featured_car(entered_car)

        previous = self.load_saved_state()
        if self.condition_page() and not self.hub():
            self.stable()
        if self.hub():
            self.level = self.stage()
            require(self.valid_stage(self.level), "未读到有效的条件阶段")
            if self.args.stage and self.level != self.args.stage:
                require(self.valid_stage(self.args.stage), "非法目标阶段")
                self.stable()
                self.back()
                self.visit(self.args.stage)
        else:
            done, total = self.overview()
            target = self.args.stage or 1
            if not self.args.stage and previous:
                cand = previous.get("resume")
                if (
                    self.valid_stage(cand)
                    and total == previous.get("total")
                    and done >= previous.get("done", 0)
                ):
                    target = cand
            self.visit(target)

        misses, visits = {}, {}
        while self.valid_stage(self.level):
            active_level = self.level
            self.hunt_resources = HuntResources()
            self.assigned = None
            self.skip_reason = "缺油"
            self.fuel_due = None
            self.ramps = []
            self.previous_run = (
                self.load_saved_state().get("history", {}).get(str(self.level), {}).get("last_race", {})
            )
            self.last_map = None
            self.ready = None
            self.required_stars = {}
            self.car_stars = None
            self.stage_price = self.default_hub_price
            self.unlimited_fuel = False

            goals = self.scan()
            initial = sum(a for a, b in goals.values())
            self.checkpoint("scanned", self.level, goals)
            available = available_goals(goals, self.required_stars, self.car_stars)
            self.note(
                f"阶段 {self.level} · 已达成 {initial}/{sum(b for a, b in goals.values())} · 尚有 {backfill_score(available)[0]} 项常规条件"
            )
            stale = misses.get(active_level, 0)
            stamp = (
                getattr(self, "done", None),
                self.remaining,
                getattr(self, "gate", None),
                active_level in getattr(self, "rechecked", ()),
            )
            repeated = self.racing and self.auto and visits.get(active_level) == stamp
            visits[active_level] = stamp

            if self.percent == 100 or all(a == b for a, b in goals.values()):
                self.skip_level("阶段完成")
            elif repeated:
                self.skip_level("连续无进展")
            elif not self.racing and getattr(self.args, "preview_car", False):
                if self.inspect_car():
                    self.leave_car_screen()
                    self.snapshot()
                else:
                    self.skip_level(self.skip_reason)
                    self.checkpoint("locked" if self.required else "skipped", self.level, goals)
                    return

            while self.remaining and self.percent != 100 and not repeated:
                if all(a == b for a, b in goals.values()):
                    self.skip_level("阶段完成")
                    break
                self.current_goals = goals
                available = available_goals(goals, self.required_stars, self.car_stars)
                effective_pct = self.percent if self.percent is not None else progress_percent(goals)
                self.targets = special_targets(goals, effective_pct)
                if not (pending(available) or "shockwave" in self.targets):
                    self.skip_level(
                        "仅余暂缓条件" if any(a < b for a, b in goals.values()) else "阶段完成"
                    )
                    break
                estimated = getattr(self, "done", 0) + sum(a for a, b in goals.values()) - initial
                if self.gate and self.pick_recovery(estimated) != self.level:
                    break
                self.hall = None
                if not self.play_one():
                    self.skip_level(self.skip_reason)
                    if self.no_tickets:
                        self.checkpoint("tickets", self.level, goals)
                        return
                    self.checkpoint("skipped", self.level, goals)
                    if getattr(self, "required", None):
                        self.visit(self.level, blocked=True)
                    break
                self.checkpoint("receipt", self.level, goals)
                newer = self.scan(goals)
                stale = (
                    0
                    if any(k in goals and v[0] > goals[k][0] for k, v in newer.items())
                    else stale + 1
                )
                misses[active_level] = stale
                goals = newer
                self.checkpoint("settled", self.level, goals)
                gained = [k for k, v in goals.items() if v[0] > self.current_goals[k][0]]
                self.rearm_fuel_check(gained)
                self.note(
                    f"阶段 {self.level} · 新增 {len(gained)} 个条件 · "
                    + ("、".join(gained) or "本场未增加进度")
                )
                if "shockwave" in self.targets and stale:
                    self.skip_level("氮气爆发试跑未增加进度")
                    break
                if stale >= 2 or (not self.unlimited_fuel and self.ready.fuel <= 1):
                    self.skip_level("连续无进展" if stale >= 2 else "已用完本次油量")
                    break
                if self.no_tickets:
                    break

            if not self.level:
                return
            if active_level != self.level:
                continue
            if not self.remaining:
                self.checkpoint("limit" if self.racing else "preview", self.level, goals)
                return
            if not self.auto and getattr(self.args, "stage", None):
                status = "end" if (self.percent == 100 or all(a == b for a, b in goals.values())) else "skipped"
                self.checkpoint(status, self.level, goals)
                return
            self.stable()
            self.checkpoint("advance", self.next_stage(self.level), goals)
            self.back()
            self.save()
            self.advance()


class WeekendRampageSession(DynamicSeasonBase):
    """Single-stage Weekend Rampage (周末爆冲, e.g. Mazda RX-7 Spirit R).

    Explicitly separated from Multiplayer Right ``周末对决``.
    """

    season_kind = "weekend_rampage"
    event_code = "WR"
    mode_label = "周末爆冲"
    tape_name = "season_rampage"
    default_hub_price = 2

    def valid_stage(self, level) -> bool:
        return level == 1

    def next_stage(self, level: int) -> int | None:
        return None

    def has_overview(self) -> bool:
        return False

    def stage(self):
        return 1 if self.condition_page() else None

    def return_label(self):
        return False

    def condition_page(self) -> bool:
        canvas, _ = try_to_height_720p(self.frame)
        if canvas is None:
            return False
        if is_mp_weekend_showdown(self.rows, frame=self.frame):
            return False
        if not _back_arrow(canvas) or not self.featured_header(overview=False):
            return False
        if self._car_detail_open() or self._in_car_list():
            return False
        if re.search(
            "红币|额外图纸|你获得了这些奖励|比赛结果|不再|广告|章节|进程|排行榜|系列赛分数|周末对决",
            self.text,
        ):
            return False
        bp = screen.text_in(self.rows, self._bounds((210, 150, 355, 196), "left", "top"), 0.78)
        if not re.fullmatch(r"\d{1,3}/\d{1,3}", bp):
            return False
        if not self.button("继续", self._bounds((975, 620, 1240, 710), "right", "bottom")):
            return False
        gx0, gy0, gx1, gy1 = self._bounds((981, 627, 1241, 700), "right", "bottom")
        green = cv2.inRange(canvas[gy0:gy1, gx0:gx1], (0, 172, 125), (97, 255, 255))
        if float((green > 0).mean()) < 0.45:
            return False
        return len(season_conditions(self.rows, canvas)) >= 2

    def wait_return_animation(self):
        from .screen_evidence import compact

        for _ in range(7):
            if not self.condition_page():
                return
            if not any(compact(r["text"]) == "¥" for r in self.rows):
                require(not condition_dialog(self.rows), "unsafe settlement")
                return
            self.read(0.55)
        raise RuntimeError("unsafe settlement")

    def play(self):
        self.setup()
        self.level = 1
        self.long_strip_reset = True
        self.recover()
        if is_mp_weekend_showdown(self.rows, frame=self.frame):
            from .n74_entry import season_label

            if not season_label(self.rows, frame=self.frame):
                raise RuntimeError("season_mp_showdown_mismatch: 当前页面为多人游戏『周末对决』，非赛季赛事『周末爆冲』")

        entered_car = open_season_event(
            self,
            kind="weekend_rampage",
            target_car=self.target_car,
            inside_predicate=self.condition_page,
        )
        if entered_car:
            self._bind_featured_car(entered_car)

        self.stable(expected=1)
        require(self.condition_page(), "未确认周末爆冲条件页")

        self.hunt_resources = HuntResources()
        self.assigned = None
        self.skip_reason = "缺油"
        self.fuel_due = None
        self.ramps = []
        self.previous_run = (
            self.load_saved_state().get("history", {}).get("1", {}).get("last_race", {})
        )
        self.last_map = None
        self.ready = None
        self.required_stars = {}
        self.car_stars = None
        self.stage_price = self.default_hub_price
        self.unlimited_fuel = False

        goals = self.scan()
        self.done = sum(a for a, _ in goals.values())
        self.total = sum(b for _, b in goals.values())
        self.checkpoint("scanned", 1, goals)
        self.note(
            f"周末爆冲 · 已达成 {self.done}/{self.total} · 尚有 {backfill_score(goals)[0]} 项常规条件"
        )

        if not self.racing and getattr(self.args, "preview_car", False):
            if self.inspect_car():
                self.leave_car_screen()
                self.snapshot()
            else:
                self.skip_level(self.skip_reason)
                self.checkpoint("skipped", 1, goals)
                return

        stale = 0
        while self.remaining and not all(a == b for a, b in goals.values()):
            self.current_goals = goals
            effective_pct = progress_percent(goals)
            self.targets = special_targets(goals, effective_pct)
            if not (pending(goals) or "shockwave" in self.targets):
                self.skip_level("仅余暂缓条件")
                break
            self.hall = None
            if not self.play_one():
                self.skip_level(self.skip_reason)
                self.checkpoint("tickets" if self.no_tickets else "skipped", 1, goals)
                return
            self.checkpoint("receipt", 1, goals)
            newer = self.scan(goals)
            stale = (
                0
                if any(k in goals and v[0] > goals[k][0] for k, v in newer.items())
                else stale + 1
            )
            goals = newer
            self.done = sum(a for a, _ in goals.values())
            self.total = sum(b for _, b in goals.values())
            self.checkpoint("settled", 1, goals)
            gained = [k for k, v in goals.items() if v[0] > self.current_goals[k][0]]
            self.note(
                f"周末爆冲 · 新增 {len(gained)} 个条件（{self.done}/{self.total}）· "
                + ("、".join(gained) or "本场未增加进度")
            )
            if stale >= 2 or (not self.unlimited_fuel and self.ready.fuel <= 1):
                self.skip_level("连续无进展" if stale >= 2 else "已用完本次油量")
                break
            if self.no_tickets:
                break

        status = (
            "end"
            if all(a == b for a, b in goals.values())
            else ("limit" if self.racing else "preview")
        )
        self.checkpoint(status, 1, goals)


def season_event_options(context, raw, *, entry=None):
    """Decode MFA selections for ``赛季_特殊赛事入口`` and ``赛季_周末爆冲入口``."""
    from types import SimpleNamespace
    from .task_options import action_object, attachment

    params = action_object(raw, error="赛季赛事选项无效")
    kind = params.get("kind")
    if kind == "special":
        if entry is not None and entry != "赛季_特殊赛事入口":
            raise ValueError("赛季赛事选项无效")
        limits = {"preview": 0, "available": 0, "wait": 0, "once": 1, "five": 5}
        plan = params.get("plan")
        if set(params) != {"kind", "plan"} or type(plan) is not str or plan not in limits:
            raise ValueError("未知的特殊赛事模式或票券授权")
        pin_car = attachment(context, "赛季_特殊赛事_目标", keys=("pin",), error="赛季赛事选项无效").get("pin", False)
        pin_stage = attachment(context, "赛季_特殊赛事_阶段", keys=("pin_stage",), error="赛季赛事选项无效").get(
            "pin_stage", False
        )
        if type(pin_car) is not bool or type(pin_stage) is not bool:
            raise ValueError("赛季赛事选项无效")
        car = None
        if pin_car:
            car = attachment(context, "赛季_特殊赛事_指定车型", keys=("model",), error="赛季赛事选项无效").get("model")
            if not isinstance(car, str) or not car.strip() or car.strip() == "{model}":
                raise ValueError("请填写特殊赛事的完整英文车名")
            car = car.strip()
        stage = None
        if pin_stage:
            stage = attachment(context, "赛季_特殊赛事_指定阶段", keys=("stage",), error="赛季赛事选项无效").get("stage")
            if type(stage) is not int or not 1 <= stage <= 25:
                raise ValueError("请设置 1 至 25 的阶段序号")
        race = plan != "preview"
        auto = race and stage is None
        return SimpleNamespace(
            kind="special",
            event="hunt",
            mode="race" if race else "inspect",
            rounds=120 if race else 0,
            preview_car=not race,
            auto=auto,
            backfill=False,
            wait_minutes=60 if (plan == "wait" and auto) else 0,
            stage=stage,
            refill=limits[plan] > 0,
            refill_limit=limits[plan],
            car=car,
            stop_file=None,
            evidence=False,
        )

    if kind == "rampage":
        if entry is not None and entry != "赛季_周末爆冲入口":
            raise ValueError("赛季赛事选项无效")
        if set(params) - {"kind", "rounds"}:
            raise ValueError("赛季赛事选项无效")
        rounds = params.get("rounds", 0)
        if rounds == "available":
            return SimpleNamespace(
                kind="rampage",
                event="hunt",
                mode="race",
                rounds=15,
                preview_car=False,
                auto=False,
                backfill=False,
                wait_minutes=0,
                stage=None,
                refill=False,
                refill_limit=0,
                car=None,
                stop_file=None,
                evidence=False,
            )
        if rounds == "configured":
            rounds = attachment(context, "赛季_周末爆冲_局数", keys=("rounds",), error="赛季赛事选项无效").get("rounds")
            if rounds == "custom":
                rounds = attachment(
                    context, "赛季_周末爆冲_自定义局数", keys=("rounds",), error="赛季赛事选项无效"
                ).get("rounds")
            if type(rounds) is not int or not 1 <= rounds <= 30:
                raise ValueError("请设置 1 至 30 场的实战上限")
        elif type(rounds) is not int or rounds not in (0, 1, 3, 5, 15, 30):
            raise ValueError("赛季赛事选项无效")
        refill = False
        if rounds:
            refill = attachment(context, "赛季_周末爆冲_补票", keys=("refill",), error="赛季赛事授权无效").get(
                "refill", False
            )
            if type(refill) is not bool:
                raise ValueError("赛季赛事授权无效")
        pin_car = attachment(context, "赛季_周末爆冲_目标", keys=("pin",), error="赛季赛事选项无效").get("pin", False)
        if type(pin_car) is not bool:
            raise ValueError("赛季赛事选项无效")
        car = None
        if pin_car:
            car = attachment(context, "赛季_周末爆冲_指定车型", keys=("model",), error="赛季赛事选项无效").get("model")
            if not isinstance(car, str) or not car.strip() or car.strip() == "{model}":
                raise ValueError("请填写周末爆冲的完整英文车名")
            car = car.strip()
        race = rounds > 0
        return SimpleNamespace(
            kind="rampage",
            event="hunt",
            mode="race" if race else "inspect",
            rounds=rounds,
            preview_car=not race,
            auto=False,
            backfill=False,
            wait_minutes=0,
            stage=None,
            refill=refill and race,
            refill_limit=1 if (refill and race) else 0,
            car=car,
            stop_file=None,
            evidence=False,
        )

    raise ValueError("赛季赛事选项无效")


def run_season_event(context, root, log, args):
    kind = getattr(args, "kind", "special")
    cls = WeekendRampageSession if kind in ("rampage", "weekend_rampage") else SpecialEventSession
    s = cls(context, root, log, args)
    try:
        s.play()
        from .player_workflow import current, gui_line

        if current.get() is not None:
            from .mp_runtime import _emit_mp_gui_log

            gate = getattr(s, "gate", None)
            is_rampage = kind in ("rampage", "weekend_rampage") or getattr(s, "season_kind", "") == "weekend_rampage"
            date_stage = getattr(s, "date_locked_stage", None)
            if s.no_tickets:
                level, text = "正常停止", "活动票不足，进度已保存"
            elif gate and gate[1] and getattr(s, "done", None) is not None and s.done < gate[1]:
                level, text = "正常停止", f"阶段 {gate[0]} 还差 {gate[1] - s.done} 个条件"
            elif s.required and getattr(s, "done", None) is not None and s.done < s.required:
                level, text = "正常停止", f"解锁需要 {s.required} 个条件"
            elif not is_rampage and date_stage:
                level, text = "正常停止", f"阶段 {date_stage} 未到开放时间"
            else:
                done_label = "本轮条件已检查" if is_rampage else "本轮可用阶段已检查"
                level, text = "完成", done_label if s.racing else "预演完成，未开赛"
            detail = f"本次结算 {args.rounds - s.remaining} 场" if s.racing else ""
            _emit_mp_gui_log(context, gui_line(s.mode_label, text, detail, level=level))
        return True
    except Exception as exc:
        s.record("stopped", reason=str(exc), stage=getattr(s, "level", None))
        (log / "stop.txt").write_text(str(exc), encoding="utf8")
        if hasattr(s, "state") and s.state.is_file():
            try:
                last = json.loads(s.state.read_bytes())
            except (OSError, ValueError):
                last = None
            if isinstance(last, dict) and last.get("log") == log.name:
                s.write_report(last, stop=str(exc))
        raise
    finally:
        if s.n:
            s.save()


run = run_season_event
