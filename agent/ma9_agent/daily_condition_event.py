"""Reusable Condition-Reward Daily Event runtime (每日条件赛事, e.g. 冬至庆典 / 节日庆典 / 主题条件赛).

Designed so newly rotated condition-reward events inside ``每日赛事`` work automatically without
rebuilding or hardcoding event names:
1. Dynamically scans ``每日赛事`` gallery cards, skipping dedicated built-in modes (``限时充值奖励``、
   ``每日车辆战利品``、``D..S级杯``、``寻车赛事``) and ranking-only time trials (``排名奖励/排行榜`` without
   ``单人奖励``, such as ``冬至挑战``).
2. Parses both general condition cards (``完成比赛``、``氮气爆发:5``、``累计旋转360度:4``、``漂移``) and
   multi-line vehicle-specific condition cards (``使用 <车型> 打破 <时间> 纪录``), using the pill's
   physical ``badge(frame, cx)`` chroma (``blue`` = unlocked vs ``red`` = star/ownership-locked) so
   star-locked cards are never chased blindly.
3. Prioritizes fueled cars in ``车辆选择`` that satisfy unlocked unfinished vehicle-specific conditions
   (progressing vehicle + general conditions in one ticket), then falls back to remaining fueled trial/
   owned cars in the pool to finish general conditions (e.g. ``完成比赛 0/60`` blue tokens).
4. Adapts driving plans via ``daily_stunt_plan`` (injecting ``double_tap_360`` spins even on Race #1
   before ramp discovery + ``auto_sw`` purple Shockwaves, while self-switching a timed car to pure
   speed if a stunt run misses its target clock).
"""
from __future__ import annotations

from copy import deepcopy
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import time
from types import SimpleNamespace
from typing import Any, Iterable

import cv2

from . import daily_event_screen as screen
from .daily_condition_helpers import (
    CarTimedStopLoss, apply_perfect_nitro_policy, parse_daily_counter,
    read_header_text, record_post_race_adaptation, sort_ocr_lines,
)
from .daily_events import DailyEvents, Hub, HuntResources, guard_reason, read_balances, require
from .daily_loot import Loot
from .mp_event_screen import _back_arrow
from .n74 import (
    backfill_score,
    candidate_car,
    condition_dialog,
    fuel_seconds,
    local_plan,
    progress_percent,
    ramp_ends,
)
from .n74_cards import badge, condition_count
from .race_strategy_schema import validate_track_strategy_v2
from .screen_risk import event_menu_warning
from .season_entry import match_catalog_car
from .season_special import DynamicSeasonBase
from .viewport import layout_of_frame, try_to_height_720p


_OCR_BRAND_FIXES: tuple[tuple[str, str], ...] = (
    ("auiumubili", "automobili"),
    ("auiumiub", "automobili"),
    ("lutomobili", "automobili"),
    ("batista", "battista"),
    ("eoizione", "edizione"),
    ("ineninofarina", "edizionenino farina"),
    ("nindfarina", "ninofarina"),
    ("gtr50byitaldesign", "gtr50italdesign"),
)


def _norm_car_key(raw: str) -> str:
    k = screen.key(raw).replace("0", "o")
    # Restore digits that belong to model codes after normalization via screen.vehicle_key
    base = screen.vehicle_key(raw).lower()
    for wrong, right in _OCR_BRAND_FIXES:
        base = base.replace(wrong, right)
    return re.sub(r"[^a-z0-9]", "", base)


def identify_condition_car(raw_name: str, vehicles: Iterable[dict]) -> str | None:
    """Match a condition caption or ``车辆选择`` card title (including model-only or long OCR names)."""
    if not raw_name:
        return None
    veh_list = tuple(vehicles)
    if not veh_list:
        return None

    direct = match_catalog_car(raw_name, veh_list) or screen.identify(raw_name, veh_list)
    if direct:
        return direct

    norm = _norm_car_key(raw_name)
    if len(norm) < 4:
        return None

    # 1. Exact full key after OCR brand/edition typo normalization
    exact = [
        v["title"]
        for v in veh_list
        if _norm_car_key(v["title"]).replace("o", "0") == norm.replace("o", "0")
    ]
    if len(exact) == 1:
        return exact[0]

    # 2. Exact unique model-without-brand match (e.g. cursive brand skipped on "VENOM GT")
    want_lego = "lego" in norm
    model_hits = []
    for v in veh_list:
        title = v["title"]
        if ("lego" in title.lower()) != want_lego:
            continue
        _brand, _sep, model = title.partition(" ")
        if model and _norm_car_key(model).replace("o", "0") == norm.replace("o", "0"):
            model_hits.append(title)
    if len(model_hits) == 1:
        return model_hits[0]

    # 3. High-confidence fuzzy match for long multi-word names (e.g. Battista Edizione Nino Farina)
    if len(norm) >= 13:
        scored: list[tuple[float, str]] = []
        for v in veh_list:
            title = v["title"]
            if ("lego" in title.lower()) != want_lego:
                continue
            cand = _norm_car_key(title)
            ratio = SequenceMatcher(None, norm, cand).ratio()
            if cand.startswith(norm) and len(norm) >= 16:
                ratio = max(ratio, 0.90)
            if ratio >= 0.80:
                scored.append((ratio, title))
        scored.sort(reverse=True)
        if len(scored) == 1 and scored[0][0] >= 0.82:
            return scored[0][1]
        if len(scored) >= 2 and scored[0][0] >= 0.82 and (scored[0][0] - scored[1][0]) >= 0.06:
            return scored[0][1]
    return None


def is_excluded_daily_title(title: str, desc: str = "") -> bool:
    """Return True for built-in dedicated daily modes or paid recharge promos."""
    t = screen.compact(title or "")
    d = screen.compact(desc or "")
    if not t:
        return True
    if any(k in t or k in d for k in ("充值", "购买", "特惠", "礼包商城")):
        return True
    if "车辆战利品" in t:
        return True
    if re.fullmatch(r"[DCBAS]级杯", t) or "周末杯赛" in t:
        return True
    if t.startswith((*screen.HUNT_TITLES, "寻车暴动", "巅峰赛事", "寻车竞赛", "周末爆冲", "狂飙寻宝", "新年登录礼")):
        return True
    return t.endswith("巅峰赛") or any(k in d for k in (*screen.HUNT_TITLES, "寻车竞赛", "专属排名赛事"))


def _normalize_clock(raw_clock: str) -> str | None:
    c = raw_clock.strip().removesuffix("秒")
    if re.fullmatch(r"[1-5]\d", c):
        return f"00:{c}"
    if re.fullmatch(r"\d{1,2}:[0-5]\d(?:\.\d{3})?", c):
        parts = c.split(":", 1)
        return f"{int(parts[0]):02d}:{parts[1]}"
    return None


def _time_to_ms(clock_str: str | None) -> int | None:
    if not clock_str:
        return None
    m = re.fullmatch(r"(\d{2}):([0-5]\d)(?:\.(\d{3}))?", clock_str.strip())
    if not m:
        return None
    return (int(m.group(1)) * 60 + int(m.group(2))) * 1000 + int(m.group(3) or 0)


def parse_daily_condition_cards(
    rows: list[dict],
    frame=None,
    vehicles: Iterable[dict] = (),
    directory: Path | None = None,
) -> tuple[dict[str, list[int]], dict[str, dict[str, Any]]]:
    """Parse condition cards on a Daily Condition Event hub.

    Returns ``(goals, meta_by_goal)`` where:
    - ``goals[label] = [done, total]``
    - ``meta_by_goal[label] = {"locked": bool, "car": str | None, "clock": str | None, "kind": str}``
    """
    veh_tuple = tuple(vehicles)
    layout = layout_of_frame(frame)
    canvas_w = layout.canvas_width
    dy = int(round(layout.y_to_canvas(456, "center") - 456))

    # 1. Collect and merge split counter fragments along the pill band y in (458..508)
    pill_tokens: list[tuple[float, float, str, float]] = []
    for r in rows:
        box = r.get("box")
        if not box or len(box) != 4 or r.get("confidence", 0) < 0.65:
            continue
        x, y, w, h = box
        cx, cy = x + w / 2.0, y + h / 2.0
        if 80 <= cx <= canvas_w - 30 and 456 + dy <= cy <= 509 + dy:
            txt = screen.compact(r.get("text", ""))
            if txt:
                pill_tokens.append((cx, float(x), txt, cy))
    pill_tokens.sort(key=lambda item: item[1])

    merged_pills: list[tuple[float, str, float]] = []
    for cx, left_x, txt, cy in pill_tokens:
        if merged_pills and abs(cx - merged_pills[-1][0]) <= 64:
            prev_cx, prev_txt, prev_cy = merged_pills[-1]
            merged_pills[-1] = ((prev_cx + cx) / 2.0, prev_txt + txt, (prev_cy + cy) / 2.0)
        else:
            merged_pills.append((cx, txt, cy))

    goals: dict[str, list[int]] = {}
    meta: dict[str, dict[str, Any]] = {}

    for mid, raw_counter, counter_y in merged_pills:
        if not (135 <= mid <= canvas_w - 45):
            continue
        pair = parse_daily_counter(raw_counter, frame, directory, mid, (456 + dy, 513 + dy), counter_y=counter_y)
        if pair is None:
            continue
        a, b = pair

        # Sort caption lines top-to-bottom first, then left-to-right within the same line!
        words = screen.region(rows, (max(18, mid - 148), 495 + dy, min(canvas_w - 4, mid + 148), 618 + dy), 0.55)
        if not words:
            continue
        caption = "".join(t for _, _, t in sort_ocr_lines(words))
        if not caption or caption.endswith(":"):
            continue

        pill_color = badge(frame, round(mid), counter_y=counter_y) if frame is not None else None
        locked = bool(frame is not None and a == 0 and pill_color != "blue")

        # Case A: Vehicle-specific timed record ("使用 <CAR> 打破 <TIME> 纪录")
        m_car_time = re.fullmatch(
            r"使用(.+?)打破(\d{1,2}:[0-5]\d(?:\.\d{3})?|[1-5]\d)秒?纪录",
            caption,
        )
        if m_car_time:
            car = identify_condition_car(m_car_time.group(1), veh_tuple)
            clock = _normalize_clock(m_car_time.group(2))
            if not car or not clock:
                continue
            label = f"使用{car}打破{clock}纪录"
            goals[label] = [a, b]
            meta[label] = {"locked": locked, "car": car, "clock": clock, "kind": "car_timed"}
            continue

        # Case B: Vehicle-specific finish/win ("使用 <CAR> 完成比赛/赢得比赛")
        m_car_fin = re.fullmatch(r"使用(.+?)(完成比赛|赢得比赛)", caption)
        if m_car_fin:
            car = identify_condition_car(m_car_fin.group(1), veh_tuple)
            if not car:
                continue
            verb = m_car_fin.group(2)
            label = f"使用{car}{verb}"
            goals[label] = [a, b]
            meta[label] = {"locked": locked, "car": car, "clock": None, "kind": "car_finish"}
            continue

        # Reject clipped vehicle cards near screen edges (e.g. "使用NIS", "PININFARINABAT...01:36秒纪录")
        if "使用" in caption or ("打破" in caption and not caption.startswith("打破比赛用时纪录")):
            continue

        # Case C: General timed record ("打破比赛用时纪录:<TIME>")
        if "用时" in caption or "纪录" in caption:
            m_gen_time = re.fullmatch(r"打破比赛用时纪录[:：]?(\d{1,2}:[0-5]\d(?:\.\d{3})?|[1-5]\d)秒?", caption)
            if not m_gen_time:
                continue
            clock = _normalize_clock(m_gen_time.group(1))
            if not clock:
                continue
            label = f"打破比赛用时纪录:{clock}"
            goals[label] = [a, b]
            meta[label] = {"locked": locked, "car": None, "clock": clock, "kind": "timed"}
            continue

        # Case D: General stunt / finish / nitro / drift goal
        norm_label = caption.replace("：", ":")
        if "氮气爆发" in norm_label:
            kind = "shockwave"
        elif re.search(r"360|水平螺旋", norm_label):
            kind = "spin"
        elif "漂移" in norm_label:
            kind = "drift"
        elif "完美氮气" in norm_label:
            kind = "perfect"
        elif norm_label in ("完成比赛", "赢得比赛"):
            kind = "finish"
        else:
            kind = "other"
        goals[norm_label] = [a, b]
        meta[norm_label] = {"locked": locked, "car": None, "clock": None, "kind": kind}

    return goals, meta


def _select_spin_points(actions: list[dict], ramps: list[int], *, max_spins: int = 5) -> list[int]:
    """Choose non-overlapping progress percentages for ``double_tap_360`` inputs."""
    def _in_drift(act: dict, p: int) -> bool:
        return (
            act["action"] == "hold_drift"
            and act["progress_gte"] <= p <= act.get("until_progress_gte", act["progress_gte"] + 2)
        )

    def _strict_conflict(p: int, chosen: list[int]) -> bool:
        return any(abs(c - p) < 7 for c in chosen) or any(
            abs(a["progress_gte"] - p) <= 1 or _in_drift(a, p) for a in actions
        )

    chosen: list[int] = []
    for p in ramps:
        if 5 <= p <= 96 and not _strict_conflict(p, chosen):
            chosen.append(p)
            if len(chosen) >= max_spins:
                return sorted(chosen)

    if ramps and len(chosen) >= 3:
        return sorted(chosen)

    # Dynamic straightaway gap scan when Race #1 has no mapped flat-ramp icons yet
    for min_gap in (14, 9, 7):
        for p in range(8, 95):
            if len(chosen) >= max_spins:
                break
            if any(abs(c - p) < min_gap for c in chosen):
                continue
            if not any(abs(a["progress_gte"] - p) <= 1 or _in_drift(a, p) for a in actions):
                chosen.append(p)
        if len(chosen) >= 4:
            return sorted(chosen)

    # Ultra-dense plan fallback: avoid drifts, swipes, and exact progress collisions
    for p in range(8, 95):
        if len(chosen) >= max_spins:
            break
        if any(abs(c - p) < 7 for c in chosen):
            continue
        if any(
            a["progress_gte"] == p
            or _in_drift(a, p)
            or (a["action"].startswith("swipe_") and abs(a["progress_gte"] - p) <= 1)
            for a in actions
        ):
            continue
        chosen.append(p)

    return sorted(chosen)


def daily_stunt_plan(
    plan: dict | None,
    targets: set[str],
    ramps: list[int],
    *,
    preserve_speed: bool = False,
) -> dict | None:
    """Adapt a track strategy for ``spin`` (360°) and/or ``shockwave`` (氮气爆发) conditions.

    - Supplies safe straightaway fallback spin points when ``ramps`` have not been mapped yet (Race #1).
    - When ``preserve_speed=True`` (an active vehicle timed goal is also being chased), injects compact
      ``double_tap_360`` spins + ``auto_sw=True`` without adding 7×5.1s heavy brake-drifts.
    """
    if not plan or not targets:
        return plan

    if preserve_speed and (targets & {"spin", "shockwave", "perfect"}):
        variant = deepcopy(plan)
        if "shockwave" in targets:
            variant.setdefault("nitro_policy", {}).update(auto_sw=True, auto_perfect_blue=False, sw_suppress_ranges=[])
        else:
            apply_perfect_nitro_policy(variant, targets)
        if "spin" in targets:
            actions = variant["actions"]
            for p in _select_spin_points(actions, ramps, max_spins=5):
                actions.append(
                    {"id": f"dc_spin_{p}", "action": "double_tap_360", "progress_gte": p, "not_after": min(98, p + 2)}
                )
            actions.sort(key=lambda a: a["progress_gte"])
        if variant == plan:
            return plan
        validate_track_strategy_v2(variant)
        return variant

    base_targets = targets - {"spin", "perfect"}
    variant = deepcopy(local_plan(plan, base_targets, [])) if base_targets else deepcopy(plan)
    apply_perfect_nitro_policy(variant, targets)
    if "spin" in targets:
        actions = variant["actions"]
        for p in _select_spin_points(actions, ramps, max_spins=5):
            actions.append(
                {"id": f"dc_spin_{p}", "action": "double_tap_360", "progress_gte": p, "not_after": min(98, p + 1)}
            )
        actions.sort(key=lambda a: a["progress_gte"])
    if variant == plan:
        return plan
    validate_track_strategy_v2(variant)
    return variant


class DailyConditionEventSession(DynamicSeasonBase):
    """Generic single-hub Condition-Reward Daily Event runner (e.g. 冬至庆典 / 节日庆典)."""

    season_kind = "daily_condition"
    event_code = "DC"
    mode_label = "条件赛事"
    tape_name = "daily_condition"
    default_hub_price = 1

    def __init__(self, ctx, root, log, args):
        self.event_title_zh: str | None = None
        self.target_keyword: str | None = getattr(args, "event_keyword", None)
        self.goal_meta: dict[str, dict[str, Any]] = {}
        self.exhausted_cars: set[str] = set()
        self.speed_only_cars: set[str] = set()
        self.car_stop_loss = CarTimedStopLoss()
        super().__init__(ctx, root, log, args)
        self.base_state_dir = self.root / "debug/daily_condition"
        self.base_state_dir.mkdir(parents=True, exist_ok=True)
        self.state = self.base_state_dir / "default/resume.json"
        self.state.parent.mkdir(parents=True, exist_ok=True)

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

    def _bind_event_title(self, title_zh: str) -> None:
        clean = title_zh.strip()
        if clean and self.event_title_zh != clean:
            self.event_title_zh = clean
            slug = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", clean).strip("_") or "default"
            state_dir = self.base_state_dir / slug
            state_dir.mkdir(parents=True, exist_ok=True)
            self.state = state_dir / "resume.json"
            self.label = f"条件赛事·{clean}"
            self.record("daily_condition_bound", event_title=clean, state=self.state.relative_to(self.base_state_dir.parent).as_posix())

    def featured_header(self, *, overview: bool = False) -> bool:
        del overview
        if self._car_detail_open() or self._in_car_list():
            return False
        hdr = read_header_text(self.rows, self._bounds((35, 112, 980, 178), "left", "top"), 0.78)
        if not hdr or is_excluded_daily_title(hdr):
            return False
        if self.target_keyword and self.target_keyword not in hdr:
            return False
        self._bind_event_title(hdr)
        return True

    def condition_page(self) -> bool:
        canvas, _ = try_to_height_720p(self.frame)
        if canvas is None:
            return False
        if not _back_arrow(canvas):
            return False
        if self._car_detail_open() or self._in_car_list() or self.gallery():
            return False
        if not screen.solo_panel(self.rows, self.layout()):
            return False
        if not self.featured_header(overview=False):
            return False
        if not self.button("比赛", self._bounds((965, 615, 1240, 710), "right", "bottom")):
            return False
        if re.search(r"你获得了这些奖励|比赛结果|确认消费|是否购买|点券不足", self.text):
            return False
        goals, _meta = parse_daily_condition_cards(self.rows, canvas, self.vehicles, self.directory)
        return len(goals) >= 1

    def _clipped_pack_caption(self, rows, edge, packs):
        """Prove a clipped reward by two visible copies, never by its suffix alone."""
        from .screen_risk import price_near
        x, y, w, h = edge["box"]
        layout = self.layout()
        top = layout.y_to_canvas(250, "center")
        bottom = layout.y_to_canvas(312, "center")
        if (len(packs) < 2 or x not in (0, 1) or not 22 <= w <= 56 or not 14 <= h <= 38
                or not top <= y+h/2 <= bottom or edge.get("confidence", 0) < .90
                or price_near(rows, edge, frame=self.frame)
                or not screen.solo_panel(rows, layout)
                or not self.button("比赛", self._bounds((965, 615, 1240, 710), "right", "bottom"))
                or screen.ticket_cost(self.frame, self.directory) not in (1, 2)
                or not read_balances(self.frame, rows)):
            return False

        def match(patch, search):
            if (min(patch.shape[:2]) < 12 or patch.std() < 12
                    or any(a > b for a, b in zip(patch.shape[:2], search.shape[:2]))):
                return 0., (0, 0)
            scores = cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED)
            _, score, _, pos = cv2.minMaxLoc(scores)
            return score, pos

        # Templates come from this very frame, so no resizing is needed.
        # Derive each translation from the title. Locked cards can have a
        # different pitch. Verify the same translation on the progress bar.
        frame = self.frame
        header = frame[y:y+h, x:x+w]
        band = self._bounds((0, 451, 82, 496), "left", "center")
        peers, aligned = {}, set()
        for other in packs:
            l, t, b, a = other["box"]
            if (other.get("confidence", 0) < .90 or l < 140 or b < w+15 or abs(t+a/2-y-h/2) > 4):
                continue
            left = l+b-w-8
            score, (dx, dy) = match(header, frame[y-3:y+h+3, left:l+b+8])
            if score < .91 or abs(dy-3) > 1:
                continue
            offset = left+dx-x
            cx = round(l+b/2)
            if abs(cx-offset) > 18:
                continue
            pills = screen.region(rows, (cx-46, band[1], cx+46, band[3]+12), .80)
            if not 1 <= len(pills) <= 3 or pills[-1][0]-pills[0][0] > 4:
                continue
            raw = "".join(t for _, _, t in sorted(pills, key=lambda item: item[1]))
            if (not re.fullmatch(r"\d{1,3}/[1-9]\d{0,2}", raw)
                    or not condition_count(raw, frame, self.directory, cx, (band[1], band[3]+12), daily=True)):
                continue
            key = screen.compact(other["text"])
            peers.setdefault(key, set()).add(cx)
            cy = round(pills[0][0])
            if score < .95 or not badge(frame, cx, counter_y=cy):
                continue
            patch = frame[cy-26:cy+13, :band[2]]
            score, (dx, dy) = match(patch, frame[cy-28:cy+15, offset-3:offset+band[2]+3])
            if score >= .95 and abs(dx-3) <= 1 and abs(dy-2) <= 1:
                aligned.add(key)
        return any(max(peers[k])-min(peers[k]) > 180 for k in aligned)

    def _filter_verified_blue_reward_rows(self, rows: list[dict]) -> list[dict]:
        """Exclude verified card reward captions (e.g. ``28 蓝币``, ``冬至礼包``) on a verified condition hub."""
        if self.frame is None or not _back_arrow(self.frame):
            return rows
        from .screen_risk import PRICE_OR_CONFIRMATION, SPEND, price_near

        layout = self.layout()
        canvas_w = layout.canvas_width
        dy_c = int(round(layout.y_to_canvas(262, "center") - 262))
        pill_cxs = [
            r["box"][0] + r["box"][2] / 2.0
            for r in rows
            if len(r.get("box") or ()) == 4
            and 454 + dy_c <= (r["box"][1] + r["box"][3] / 2.0) <= 510 + dy_c
            and "/" in screen.compact(r.get("text", ""))
        ]
        packs = []
        out: list[dict] = []
        for row in rows:
            box = row.get("box")
            if not box or len(box) != 4:
                out.append(row)
                continue
            x, y, w, h = box
            cx, cy = x + w / 2.0, y + h / 2.0
            cap = screen.compact(row.get("text", ""))
            if (
                cap == "蓝币"
                and w <= 58
                and h <= 26
                and 262 + dy_c <= cy <= 298 + dy_c
                and cx > 135
                and screen.match(
                    self.frame,
                    self.directory,
                    "token",
                    (max(0, int(cx) - 135), 275 + dy_c, min(canvas_w, int(cx) + 45), 432 + dy_c),
                    0.90,
                )
            ):
                continue
            if (
                re.fullmatch(r"\d{1,3}蓝币", cap)
                and w <= 95
                and h <= 32
                and 262 + dy_c <= cy <= 298 + dy_c
                and 140 <= cx <= canvas_w - 60
                and screen.match(self.frame, self.directory, "earned_token", (int(cx) - 72, 310 + dy_c, int(cx) + 72, 430 + dy_c), 0.92)
            ):
                continue
            if (
                re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9]{1,8}礼包", cap)
                and "充值" not in cap
                and "购买" not in cap
                and "特惠" not in cap
                and not PRICE_OR_CONFIRMATION.search(cap.upper())
                and not SPEND.search(cap[:-2].upper())
                and w <= 170
                and h <= 38
                and 250 + dy_c <= cy <= 312 + dy_c
                and any(abs(pcx - cx) <= 85 for pcx in pill_cxs)
                and not price_near(rows, row, frame=self.frame)
            ):
                packs.append(row)
                continue
            out.append(row)
        edges = [r for r in out if screen.compact(r.get("text", "")) == "礼包"]
        if (len(edges) == 1 and len(edges[0].get("box") or ()) == 4
                and self._clipped_pack_caption(rows, edges[0], packs)):
            out.remove(edges[0])
        return out

    def safe(self, cup=False):
        require(not event_menu_warning(self.frame, self.rows), "条件赛事有价格、确认提示或商店，未操作")
        if "精选奖励" in self.text and self.gallery():
            return self.check_gallery()
        if "车辆选择" in self.text or (cup and self.any_hub() and self.title() in tuple(screen.GRADES)):
            return DailyEvents.safe(self, cup=cup)
        rows = self._filter_verified_blue_reward_rows(self.rows)
        reason = guard_reason(self.frame, rows)
        if reason in ("1元", "¥") and self.list_recheck(reason):
            return super().safe(False)
        require(not reason, f"检测到{reason}，未操作")

    def _recheck_star_panel(self, mark, state):
        """Read a second full view. A star candidate itself never clears a warning."""
        from .n74_cards import daily_star_column
        from .ocr_regions import padded_frame_rows

        x, count, balance, title = state
        _, y, _, h = mark["box"]
        if (not getattr(self, "reader", None) or not 0 < mark.get("confidence", 0) < .60
                or daily_star_column(self.frame, x, mark_y=y+h/2, strict=True) != count):
            return False
        verified = padded_frame_rows(self.reader, self.ctx, self.frame)
        if not verified:
            return False
        reason = guard_reason(self.frame, self._filter_verified_blue_reward_rows(verified))
        require(not event_menu_warning(self.frame, verified) and not condition_dialog(verified),
                "星级复核发现价格、商店或确认提示")
        if reason == "¥":
            return False
        require(not reason, f"星级复核发现{reason}，未操作")
        tickets = screen.tickets(self.frame, self.rows, self.directory)
        if (tickets is None or screen.tickets(self.frame, verified, self.directory) != tickets
                or screen.ticket_cost(self.frame, self.directory) is None
                or read_balances(self.frame, verified) != balance
                or read_header_text(verified, self._bounds((35, 112, 980, 178), "left", "top"), .78) != title):
            return False
        original = parse_daily_condition_cards(self.rows, self.frame, self.vehicles, self.directory)
        if not original[0] or parse_daily_condition_cards(verified, self.frame, self.vehicles, self.directory) != original:
            return False
        self.rows = verified
        self.text = "".join(r["text"].replace(" ", "") for r in verified)
        self.record("star_panel_verified", frame=self.n, count=count, cards=len(original[0]))
        return True

    def stable(self, expected=None):
        """Require two fresh, clean readings even when a star is mistaken for a price."""
        from .n74_cards import daily_star_column
        from .screen_risk import isolated_symbols, review_delay
        from .vision import stable_control
        from .viewport import snapshot_canvas

        previous = wallet = held = None
        for attempt in range(8):
            if attempt:
                self.read(review_delay(.28, attempt) if held else .35)
            require(not event_menu_warning(self.frame, self.rows), "条件赛事有价格、确认提示或商店，未操作")
            rows = self._filter_verified_blue_reward_rows(self.rows)
            reason = guard_reason(self.frame, rows)
            require(not condition_dialog(rows), "检测到确认对话框，未操作")
            bal = read_balances(self.frame, self.rows)
            if reason == "¥" and bal and self.condition_page():
                marks = isolated_symbols(self.frame, rows)
                if len(marks) == 1:
                    l, t, w, h = marks[0]["box"]
                    x = round(l+w/2)
                    count = daily_star_column(self.frame, x, mark_y=t+h/2)
                    state = (x, count, bal, self.event_title_zh)
                    if (count and 15 <= w <= 34 and 15 <= h <= 34 and held in (None, state)
                            and wallet in (None, bal)):
                        repeat = held is not None
                        held = state
                        self.record("star_recheck", frame=self.n, count=count)
                        if not repeat or not self._recheck_star_panel(marks[0], state):
                            previous = None
                            continue
                        reason = guard_reason(self.frame, self._filter_verified_blue_reward_rows(self.rows))
            require(not reason, f"检测到{reason}，未操作")
            if not bal or not self.condition_page():
                previous = None
                continue
            if held:
                x, count, before, title = held
                require(bal == before and self.event_title_zh == title
                        and daily_star_column(self.frame, x) == count, "星级复核时页面变化")
            require(wallet in (None, bal), "条件赛事余额变化")
            wallet = bal
            if previous is not None:
                x0, y0, x1, y1 = self._bounds((988, 628, 1208, 695), "right", "bottom")
                if stable_control((previous, self.frame), (y0, x0, x1-x0, y1-y0)):
                    return bal
            previous = snapshot_canvas(self.frame)
        raise RuntimeError("未连续确认每日条件赛事页与余额")

    def wait_return_animation(self):
        for _ in range(7):
            if not self.condition_page():
                return
            rows = self._filter_verified_blue_reward_rows(self.rows)
            if not guard_reason(self.frame, rows):
                require(not condition_dialog(rows), "unsafe settlement")
                return
            self.read(0.55)
        raise RuntimeError("unsafe settlement")

    def scan_pages(self) -> dict[str, list[int]]:
        from .viewport import snapshot_canvas
        from .vision import changed_fraction, stable_control

        wallet = self.stable()
        event = self.event_title_zh
        goals: dict[str, list[int]] = {}
        merged_meta: dict[str, dict[str, Any]] = {}

        def move(start, end, duration):
            before = snapshot_canvas(self.frame)
            self._scroll_cards(start, end, duration)
            require(self.stable() == wallet and self.event_title_zh == event, "扫描时赛事或余额变化")
            x0, y0, x1, y1 = self._bounds((55, 452, 1225, 583), "stretch", "center")
            # A pale counter sliding across another pale card can have very
            # few high-contrast changes. Check its low-contrast strokes too.
            return (stable_control((before, self.frame), (y0, x0, x1-x0, y1-y0))
                    and changed_fraction(before[y0:y1,x0:x1], self.frame[y0:y1,x0:x1], 23) <= .035)

        # A fixed swipe count misses the last cards of long festivals and
        # wastes time when the strip is already at the beginning.
        for _ in range(16):
            if move(260, 1120, 520):
                break
        else:
            raise RuntimeError("未确认条件卡首屏")

        fixed = False
        previous = None
        for step in range(18):
            page_goals, page_meta = parse_daily_condition_cards(
                self.rows, self.frame, self.vehicles, self.directory
            )
            require(page_goals, "当前页条件卡未确认")
            require(all(goals[k] == page_goals[k] for k in goals.keys() & page_goals.keys()),
                    "扫描时条件计数不一致")
            self.record("daily_condition_cards", page=step, goals=page_goals)
            if getattr(self.args, "evidence", False):
                self.save()
            goals.update(page_goals)
            for k, m in page_meta.items():
                if k not in merged_meta or m.get("locked"):
                    merged_meta[k] = m
            if fixed and previous == page_goals:
                break
            previous = page_goals
            fixed = move(1080, 240, 780)
        else:
            raise RuntimeError("未确认条件卡末页")

        self.goal_meta = merged_meta
        self.percent = None
        cost = screen.ticket_cost(self.frame, self.directory)
        require(cost in (1, 2), "未确认条件赛事单场票价")
        self.default_hub_price = self.stage_price = cost
        return goals

    def scan(self, prior=None) -> dict[str, list[int]]:
        goals = self.scan_pages()
        require(bool(goals), "未识别到每日条件赛事卡片")
        if prior:
            for k in prior.keys() & goals.keys():
                require(goals[k][1] == prior[k][1] and goals[k][0] >= prior[k][0], "条件进度异常回退")
        return goals

    def unlocked_unfinished_goals(self, goals: dict[str, list[int]]) -> dict[str, list[int]]:
        return {
            k: v
            for k, v in goals.items()
            if v[0] < v[1] and not self.goal_meta.get(k, {}).get("locked", False)
        }

    def wanted_vehicle_Pool(self, goals: dict[str, list[int]]) -> tuple[list[str], bool]:
        """Return ``(priority_cars_with_unlocked_goals, has_general_unlocked_goals)``."""
        unlocked = self.unlocked_unfinished_goals(goals)
        stop_loss = getattr(self, "car_stop_loss", None)
        prio_cars: list[str] = []
        has_general = False
        for k in unlocked:
            car = self.goal_meta.get(k, {}).get("car")
            if car:
                if car not in self.exhausted_cars and not (stop_loss and stop_loss.is_blocked(car)) and car not in prio_cars:
                    prio_cars.append(car)
            else:
                has_general = True
        return prio_cars, has_general

    def _pick_from_car_list(self) -> bool:
        """Select a fueled car prioritizing unlocked vehicle-specific goals, then general fueled cars."""
        prio_cars, has_general = self.wanted_vehicle_Pool(getattr(self, "current_goals", {}))
        if not prio_cars and not has_general:
            self.skip_reason = "已解锁条件均已完成"
            return False

        # Two passes: Pass 0 looks strictly for prio_cars (if any); Pass 1 accepts any non-exhausted fueled car
        passes = [True, False] if (prio_cars and has_general) else ([True] if prio_cars else [False])

        for strict_prio in passes:
            # Scroll to leftmost edge of 车辆选择 first
            for _ in range(2):
                if not self.car_list():
                    break
                self.swipe(self._pt((260, 340), "center", "center"), self._pt((1050, 340), "center", "center"), 460)

            previous = None
            for step in range(6):
                self.safe()
                require(self.car_list(), "车辆列表未出现或已变化")
                require(read_balances(self.frame, self.rows) == self.base.balance, "选车时余额不一致")
                cards = screen.fueled_cards(self.frame, self.rows)
                matched_cards = []
                for c in cards:
                    car_name = identify_condition_car(c.title, self.vehicles)
                    if car_name and car_name in self.exhausted_cars:
                        continue
                    if strict_prio:
                        if car_name in prio_cars:
                            matched_cards.append((prio_cars.index(car_name), c, car_name))
                    else:
                        matched_cards.append((0, c, car_name))
                matched_cards.sort(key=lambda item: item[0])

                if matched_cards:
                    _, chosen, chosen_car = matched_cards[0]
                    verified = self._recheck_fueled_card(
                        chosen, identify=identify_condition_car, expected=chosen_car)
                    if verified:
                        self._selected_car = chosen_car
                        self.tap(verified.x, verified.y, f"选择条件赛车辆 {chosen_car or verified.title}")
                        self.read(2.0)
                        return True
                    continue

                bx0, by0, bx1, by1 = self._bounds((72, 215, 1215, 655), "stretch", "center")
                body = self.frame[by0:by1, bx0:bx1]
                if previous is not None and body.shape == previous.shape and cv2.absdiff(body, previous).mean() < 4.0:
                    break
                previous = body.copy()
                self.swipe(self._pt((1020, 340), "center", "center"), self._pt((260, 340), "center", "center"), 580)

        self.skip_reason = "可用车辆油量已耗尽"
        return False

    def inspect_car(self) -> bool:
        """Click ``比赛`` on the Daily Condition Event hub and verify a fueled playable car detail."""
        for _retry in range(5):
            self.last_unit_due = None
            self.car_stars = None
            self.opened_from_car_list = False
            self._selected_car = None
            self.assigned = None
            self.base = self.snapshot()
            pos = self.button("比赛", self._bounds((965, 615, 1240, 710), "right", "bottom"))
            require(pos, "比赛按钮未确认")
            self.tap(*pos, "打开每日条件赛选车")
            self.read(1.5)
            for _ in range(4):
                if self.car_list() or self._car_detail_open():
                    break
                self.read(0.4)
            if self.car_list():
                self.opened_from_car_list = True
                if not self._pick_from_car_list():
                    self.back()
                    return False
            self.safe()
            # A list match nominates a candidate only. Full, independent
            # detail-name coverage and two agreeing readings remain mandatory.
            car = self._selected_car or candidate_car(self.rows, self.vehicles, frame=self.frame)
            for _ in range(6):
                if car:
                    break
                self.read(0.45)
                self.safe()
                car = candidate_car(self.rows, self.vehicles, frame=self.frame)
            require(car, "每日条件赛车型未确认")
            self.assigned = car
            if self.unavailable() or not self.verify_car(car):
                self.exhausted_cars.add(car)
                self.leave_car_screen()
                if not self.opened_from_car_list:
                    self.skip_reason = "单车油量已耗尽"
                    return False
                continue
            return True
        self.skip_reason = "可用车辆油量已耗尽"
        return False

    def _compute_active_targets(self, car: str | None) -> tuple[set[str], bool, int | None]:
        """Determine active stunt targets (``spin``/``shockwave``/``drift``/``perfect``) & car target clock."""
        unlocked = self.unlocked_unfinished_goals(getattr(self, "current_goals", {}))
        targets: set[str] = set()
        car_target_ms: int | None = None
        for k in unlocked:
            m = self.goal_meta.get(k, {})
            req_car = m.get("car")
            kind = m.get("kind")
            if req_car and car and req_car == car and m.get("clock"):
                ms = _time_to_ms(m["clock"])
                if ms is not None:
                    car_target_ms = min(car_target_ms, ms) if car_target_ms else ms
            elif req_car is None:
                if kind in ("shockwave", "spin", "drift", "perfect"):
                    targets.add(kind)
                elif kind == "timed" and m.get("clock"):
                    ms = _time_to_ms(m["clock"])
                    if ms is not None:
                        car_target_ms = min(car_target_ms, ms) if car_target_ms else ms

        if car and car in self.speed_only_cars and car_target_ms is not None:
            return set(), True, car_target_ms
        return targets, (car_target_ms is not None), car_target_ms

    def bind_map(self, expected):
        plan = Loot.bind_map(self, expected)
        targets, preserve_speed, _target_ms = self._compute_active_targets(self.assigned)
        self.targets = targets
        if not plan or not targets:
            return plan
        try:
            variant = daily_stunt_plan(plan, targets, self.ramps, preserve_speed=preserve_speed)
        except (ValueError, KeyError, TypeError) as exc:
            self.record("variant_rejected", reason=str(exc))
            return plan
        if variant is not plan:
            tag = "speed_stunt" if preserve_speed else "stunt"
            self.variant = f"dc_{tag}_" + "_".join(sorted(targets))
            self.record("local_strategy", name=self.variant, ramps=self.ramps, preserve_speed=preserve_speed)
        return variant

    def discover_from_gallery(self, skip_titles: set[str]) -> bool:
        """Navigate to ``每日赛事`` gallery and enter the next eligible Condition-Reward Daily Event."""
        if self.condition_page():
            if self.event_title_zh not in skip_titles:
                return True
            self.back()
            self.read(1.8)

        if not self.gallery():
            # Enter from the main menu through the same checked route as cups.
            # A return from a scanned event must still land on the daily list.
            DailyEvents.home_to_gallery(self, allow_hub=not skip_titles)
        require(self.gallery(), "未进入每日赛事列表")

        def title():
            hdr = read_header_text(self.rows, self._bounds((50, 185, 980, 268), "left", "top"), .78)
            desc = screen.text_in(self.rows, self._bounds((50, 255, 810, 340), "left", "top"), .72)
            if (not hdr or is_excluded_daily_title(hdr, desc) or hdr in skip_titles
                    or (self.target_keyword and self.target_keyword not in hdr)):
                return None
            return hdr

        def check_list():
            require(self.gallery(), "扫描每日赛事列表时离开页面")
            self.leave_promo()
            self.safe()
            require(self.gallery(), "未核实每日赛事卡片列表")

        # Share the PC cup / hunt selection protocol. Previously this branch
        # used stale countdown coordinates after the selected card expanded.
        from .daily_recovery import GallerySweep
        sweep = GallerySweep(1)
        inspected = []
        visited = set()
        for _ in range(48):
            check_list()
            hdr = title()
            if hdr and hdr not in visited:
                ent = self._active_enter_button()
                if ent:
                    fresh = self._confirm_gallery_entry(ent, hdr, title, self._active_enter_button)
                    visited.add(hdr)
                    self.tap(*fresh, f"进入每日条件赛 {hdr}")
                    self.read(2.1)
                    if self.condition_page():
                        require(self.event_title_zh == hdr, "条件赛标题与入口不一致")
                        return True
                    # A ranking-only hub must not become a condition race.
                    if not self.gallery():
                        self.safe()
                        require(_back_arrow(self.frame), "非条件赛事未确认返回箭头")
                        self.tap(*self._pt((40, 28), "left", "top"), "退出非条件类每日赛事")
                        self.read(2.)
                    continue
            if self.preview_gallery_card(inspected, allow_slots=sweep.edges > 0, condition=True):
                sweep.reset_view()
                continue
            sweep.observe(self.frame)
            if sweep.edges > 2:
                break
            first, last = (260, 1040) if sweep.direction > 0 else (1040, 260)
            self.swipe(self._pt((first, 585), "center", "bottom"),
                       self._pt((last, 585), "center", "bottom"), 500)
        return False

    def play(self):
        self.setup()
        self.level = 1
        self.recover()
        skip_titles: set[str] = set()

        while True:
            if not self.discover_from_gallery(skip_titles):
                require(bool(skip_titles), "未在每日赛事中找到开放的条件奖励活动")
                break

            self.exhausted_cars.clear()
            self.speed_only_cars.clear()
            self.car_stop_loss.reset()
            self.hunt_resources = HuntResources()
            self.assigned = None
            self.skip_reason = "缺油"
            self.ramps = []
            self.last_map = None
            self.ready = None
            self.required_stars = {}
            self.car_stars = None
            self.stage_price = self.default_hub_price
            self.unlimited_fuel = False

            goals = self.scan()
            unlocked = self.unlocked_unfinished_goals(goals)
            self.done = sum(a for a, _ in goals.values())
            self.total = sum(b for _, b in goals.values())
            locked_cnt = sum(1 for m in self.goal_meta.values() if m.get("locked"))
            self.checkpoint("scanned", 1, goals)
            self.note(
                f"{self.event_title_zh} · 已达成 {self.done}/{self.total} · "
                f"可刷 {len(unlocked)} 项（星级锁定 {locked_cnt} 项）"
            )

            if not self.racing:
                self.current_goals = goals
                if getattr(self.args, "preview_car", True):
                    if self.inspect_car():
                        self.leave_car_screen()
                        self.snapshot()
                self.checkpoint("preview", 1, goals)
                return

            if not unlocked:
                skip_titles.add(self.event_title_zh or "")
                if self.target_keyword:
                    break
                self.tap(*self._pt((40, 28), "left", "top"), "当前条件赛事已刷完，返回检查下一项")
                self.read(2.0)
                continue

            stale = 0
            while self.remaining and self.unlocked_unfinished_goals(goals):
                self.current_goals = goals
                before_meta = self.goal_meta
                self.targets = set()
                self.hall = None
                if not self.play_one():
                    self.checkpoint("tickets" if self.no_tickets else "skipped", 1, goals)
                    if self.no_tickets:
                        return
                    break
                had_stunts = bool(self.targets)
                _, _, post_target_ms = self._compute_active_targets(self.assigned)
                if not self.unlimited_fuel and self.ready and self.ready.fuel <= 1:
                    self.exhausted_cars.add(self.ready.car)
                newer = self.scan(goals)
                gained = [k for k, v in newer.items() if k in goals and v[0] > goals[k][0]]
                record_post_race_adaptation(
                    self, had_stunts=had_stunts, actual_ms=_time_to_ms(self.race_time),
                    post_target_ms=post_target_ms, before_goals=goals, gained=gained, before_meta=before_meta)
                stale = 0 if gained else (stale + 1)
                goals = newer
                self.done = sum(a for a, _ in goals.values())
                self.total = sum(b for _, b in goals.values())
                self.checkpoint("settled", 1, goals)
                self.note(
                    f"{self.event_title_zh} · 新增 {len(gained)} 项（{self.done}/{self.total}）· "
                    + ("、".join(gained) or "本场未增加进度")
                )
                if stale >= 3 or self.no_tickets:
                    break

            if not self.remaining or self.no_tickets or self.target_keyword:
                break
            skip_titles.add(self.event_title_zh or "")
            self.tap(*self._pt((40, 28), "left", "top"), "切换检查下一个每日条件活动")
            self.read(2.0)


def daily_condition_options(context, raw, *, entry=None):
    """Decode MFA selections for ``每日条件_入口``."""
    from .task_options import action_object, attachment

    if entry is not None and entry != "每日条件_入口":
        raise ValueError("每日条件赛事选项无效")
    params = action_object(raw, error="每日条件赛事选项无效")
    if set(params) - {"rounds"}:
        raise ValueError("每日条件赛事选项无效")
    rounds = params.get("rounds", 0)
    refill = False
    if rounds == "available":
        return SimpleNamespace(
            kind="daily_condition",
            event="hunt",
            mode="race",
            rounds=20,
            preview_car=False,
            auto=False,
            backfill=False,
            wait_minutes=0,
            stage=None,
            refill=False,
            refill_limit=0,
            car=None,
            event_keyword=None,
            stop_file=None,
            evidence=False,
        )
    if rounds == "configured":
        rounds_val = attachment(context, "每日条件_局数", keys=("rounds",), error="每日条件赛事选项无效").get("rounds")
        if type(rounds_val) is not int or not 1 <= rounds_val <= 60:
            raise ValueError("请设置 1 至 60 场的实战上限")
        refill = attachment(context, "每日条件_补票", keys=("refill",), error="每日条件赛事授权无效").get(
            "refill", False
        )
        if type(refill) is not bool:
            raise ValueError("每日条件赛事授权无效")
    elif type(rounds) is int and rounds in (0, 1, 5, 10, 20, 60):
        rounds_val = rounds
    else:
        raise ValueError("每日条件赛事选项无效")

    pin_kw = attachment(context, "每日条件_目标", keys=("pin",), error="每日条件赛事选项无效").get("pin", False)
    if type(pin_kw) is not bool:
        raise ValueError("每日条件赛事选项无效")
    kw = None
    if pin_kw:
        kw = attachment(context, "每日条件_关键词", keys=("keyword",), error="每日条件赛事选项无效").get("keyword")
        if not isinstance(kw, str) or not kw.strip() or kw.strip() == "{keyword}":
            raise ValueError("请填写每日条件赛事名称关键词")
        kw = kw.strip()

    race = rounds_val > 0
    return SimpleNamespace(
        kind="daily_condition",
        event="hunt",
        mode="race" if race else "inspect",
        rounds=rounds_val,
        preview_car=not race,
        auto=False,
        backfill=False,
        wait_minutes=0,
        stage=None,
        refill=refill and race,
        refill_limit=1 if (refill and race) else 0,
        car=None,
        event_keyword=kw,
        stop_file=None,
        evidence=False,
    )


def run_daily_condition_event(context, root, log, args):
    s = DailyConditionEventSession(context, root, log, args)
    try:
        s.play()
        from .player_workflow import current, gui_line

        if current.get() is not None:
            from .mp_runtime import _emit_mp_gui_log

            if s.no_tickets:
                level, text = "正常停止", "活动票不足，进度已保存"
            elif not s.racing:
                level, text = "完成", "预演完成，未开赛"
            else:
                level, text = "完成", "本轮条件已检查"
            detail = f"本次结算 {args.rounds - s.remaining} 场" if s.racing else (s.event_title_zh or "")
            _emit_mp_gui_log(context, gui_line("条件赛事", text, detail, level=level))
        return True
    except Exception as exc:
        s.record("stopped", reason=str(exc))
        (log / "stop.txt").write_text(str(exc), encoding="utf8")
        raise
    finally:
        if s.n:
            s.save()


run = run_daily_condition_event
