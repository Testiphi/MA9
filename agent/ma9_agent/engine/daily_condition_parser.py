"""Pure declarative dual-condition card parser & adaptation policy for ``engine/``.

Implements the PS Dragon dual-condition card rules (from ``1583cd8``) inside
``agent/ma9_agent/engine/`` with zero ``maa`` imports and zero dependencies on
legacy ``daily_*.py`` runners:
1. Visual-row left-to-right clustering (``sort_ocr_lines``) and extended ``x=980``
   header reading (``read_header_text``) so long titles like
   ``LEGO TECHNIC BUGATTI CHIRON PUR SPORT: 试驾赛事 / 惊艳亮相`` never clip or invert.
2. Repeat-arrow prefix normalization (``2``/``3``/``5``/``6``) gated on zero spend
   words and verified ``blue``/``red`` pill chroma (``parse_daily_counter``).
3. Widened multi-line caption parsing (``y in [495+dy, 618+dy]``) separating
   ``car_timed``, ``car_finish``, ``timed``, ``shockwave``, ``spin``, ``drift``,
   ``perfect``, and ``finish`` cards with physical locked-pill state.
4. Post-race adaptation: ``apply_perfect_nitro_policy`` and ``CarTimedStopLoss``.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
import re
from typing import Any, Iterable, Mapping

from .. import daily_event_screen as screen
from ..race_strategy_schema import validate_track_strategy_v2
from ..n74_cards import badge, condition_count
from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND
from ..viewport import layout_of_frame

_REPEAT_ARROW_PREFIXES = ("2", "3", "5", "6")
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
_STUNT_KINDS = frozenset({"shockwave", "spin", "drift", "perfect"})


def condition_header(text: str) -> str:
    """Drop a neighbouring refill timer label, never the event suffix."""
    raw = re.sub(r"^补充[:：]?", "", screen.compact(text or ""))
    from .live_events import DEFAULT_LIVE_EVENTS
    for ev in DEFAULT_LIVE_EVENTS.active_events():
        if ev.prefix and ev.suffix and ev.identity.endswith(":" + ev.suffix):
            head = ev.identity.removesuffix(":" + ev.suffix)
            # OCR can collapse adjacent identical letters. Only restore a full known header.
            pattern = re.sub(r"([A-Z])\1", r"\1{1,2}", re.escape(head))
            if match := re.match(pattern + "[:：]?", raw, re.I):
                return head + ":" + raw[match.end():]
    return raw


@dataclass(frozen=True)
class ConditionCard:
    """One parsed condition card on a Daily Condition Event hub."""

    label: str
    done: int
    total: int
    kind: str
    locked: bool = False
    car: str | None = None
    clock: str | None = None
    cx: float = 0.0
    cy: float = 0.0
    pill_color: str | None = None

    @property
    def pending(self) -> bool:
        return self.done < self.total

    @property
    def actionable(self) -> bool:
        return self.pending and not self.locked

    @property
    def target_ms(self) -> int | None:
        return clock_to_ms(self.clock)


@dataclass(frozen=True)
class ConditionPlan:
    """Pure round-level target selection derived from parsed ``ConditionCard`` items."""

    all_done: bool
    priority_cars: tuple[str, ...]
    stunt_targets: frozenset[str]
    preserve_speed: bool
    pending_unlocked: int
    pending_locked: int
    target_clock_by_car: Mapping[str, int]
    general_pending: bool = False


def sort_ocr_lines(
    words: Iterable[tuple[float, float, str]],
    *,
    line_tol: float = 10.0,
) -> list[tuple[float, float, str]]:
    """Cluster OCR fragments by visual row, then sort left-to-right within each row."""
    ordered = sorted(words, key=lambda item: (item[0], item[1]))
    lines: list[list[tuple[float, float, str]]] = []
    for item in ordered:
        if not lines or abs(item[0] - lines[-1][0][0]) > line_tol:
            lines.append([item])
        else:
            lines[-1].append(item)
    return [word for line in lines for word in sorted(line, key=lambda item: item[1])]


def read_header_text(
    rows: Iterable[Mapping[str, Any]],
    rect: tuple[float, float, float, float],
    minimum: float = 0.78,
    *, left_aligned: bool = False,
) -> str:
    """Read a single- or multi-box event title left-to-right without vertical jitter inversion."""
    words = screen.region(list(rows), rect, minimum)
    if left_aligned:
        # A tight OCR crop may include the bottom of the refill timer as a
        # separate right-only line. Keep split suffixes on the title baseline.
        midpoint = (rect[0] + rect[2]) / 2
        anchors = [y for y, x, _ in words if x < midpoint]
        words = [word for word in words if any(abs(word[0] - y) <= 14 for y in anchors)]
    if not words:
        return ""
    return "".join(text for _, _, text in sort_ocr_lines(words, line_tol=14.0))


def parse_daily_counter(
    raw: str,
    frame: Any,
    directory: Path | None,
    column: float,
    tick_band: tuple[int, int],
    *,
    counter_y: float | None = None,
) -> tuple[int, int] | None:
    """Parse one daily condition counter pill while tolerating repeat-arrow OCR prefixes."""
    pair = condition_count(raw, frame, directory, column, tick_band, daily=True)
    if pair is not None:
        return pair
    upper = raw.upper()
    if SPEND.search(upper) or PRICE_OR_CONFIRMATION.search(upper):
        return None
    m = re.fullmatch(r"[^\d]*(\d{1,3})/(\d{1,3})", raw)
    if not m:
        return None
    num_str, total_str = m.groups()
    done, total = int(num_str), int(total_str)
    if total < 1 or done <= total or len(num_str) < 2 or num_str[0] not in _REPEAT_ARROW_PREFIXES:
        return None
    trimmed = int(num_str[1:])
    if trimmed > total:
        return None
    if frame is not None and badge(frame, round(column), counter_y=counter_y) not in ("blue", "red"):
        return None
    return trimmed, total


def _norm_car_key(raw: str) -> str:
    base = screen.vehicle_key(raw).lower()
    for wrong, right in _OCR_BRAND_FIXES:
        base = base.replace(wrong, right)
    return re.sub(r"[^a-z0-9]", "", base)


def identify_condition_car(raw_name: str, vehicles: Iterable[Mapping[str, Any]]) -> str | None:
    """Match a condition caption car name against ``vehicle_catalog.json`` entries."""
    if not raw_name:
        return None
    veh_list = tuple(vehicles)
    if not veh_list:
        return None
    direct = screen.identify(raw_name, veh_list)
    if direct:
        return direct
    norm = _norm_car_key(raw_name)
    if len(norm) < 4:
        return None
    norm_zero = norm.replace("o", "0")
    exact = [v["title"] for v in veh_list if _norm_car_key(v["title"]).replace("o", "0") == norm_zero]
    if len(exact) == 1:
        return exact[0]
    want_lego = "lego" in norm
    model_hits = []
    for v in veh_list:
        title = v["title"]
        if ("lego" in title.lower()) != want_lego:
            continue
        _brand, _sep, model = title.partition(" ")
        if model and _norm_car_key(model).replace("o", "0") == norm_zero:
            model_hits.append(title)
    if len(model_hits) == 1:
        return model_hits[0]
    if len(norm) >= 13:
        scored = []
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


def is_excluded_condition_title(title: str, desc: str = "") -> bool:
    """Return True for built-in dedicated daily modes or paid recharge promos."""
    t = screen.compact(title or "")
    d = screen.compact(desc or "")
    if not t:
        return True
    if any(k in t or k in d for k in ("充值", "购买", "特惠", "礼包商城")):
        return True
    if "车辆战利品" in t or re.fullmatch(r"[DCBAS]级杯", t) or "周末杯赛" in t:
        return True
    if t.startswith((*screen.HUNT_TITLES, "寻车暴动", "巅峰赛事", "寻车竞赛", "周末爆冲", "狂飙寻宝", "新年登录礼")):
        return True
    return t.endswith("巅峰赛") or any(s in d for s in (*screen.HUNT_TITLES, "寻车竞赛", "专属排名赛事"))


def normalize_clock(raw_clock: str) -> str | None:
    c = raw_clock.strip().removesuffix("秒")
    if re.fullmatch(r"[1-5]\d", c):
        return f"00:{c}"
    if re.fullmatch(r"\d{1,2}:[0-5]\d(?:\.\d{3})?", c):
        mins, rest = c.split(":", 1)
        return f"{int(mins):02d}:{rest}"
    return None


def clock_to_ms(clock_str: str | None) -> int | None:
    if not clock_str:
        return None
    m = re.fullmatch(r"(\d{2}):([0-5]\d)(?:\.(\d{3}))?", clock_str.strip())
    if not m:
        return None
    return (int(m.group(1)) * 60 + int(m.group(2))) * 1000 + int(m.group(3) or 0)


def parse_race_time_ms(raw: Any) -> int | None:
    text = str(raw or "").strip()
    parts = text.split(":")
    if len(parts) == 3 and len(parts[2]) == 3 and all(p.isdigit() for p in parts):
        text = f"{int(parts[0]):02d}:{parts[1]}.{parts[2]}"
    return clock_to_ms(text)


def _classify_caption(
    caption: str,
    veh_tuple: tuple[Mapping[str, Any], ...],
) -> tuple[str, str, str | None, str | None] | None:
    """Return ``(label, kind, car, clock)`` or ``None`` for clipped/unparseable captions."""
    m_car_time = re.fullmatch(r"使用(.+?)打破(\d{1,2}:[0-5]\d(?:\.\d{3})?|[1-5]\d)秒?纪录", caption)
    if m_car_time:
        car = identify_condition_car(m_car_time.group(1), veh_tuple)
        clock = normalize_clock(m_car_time.group(2))
        return (f"使用{car}打破{clock}纪录", "car_timed", car, clock) if (car and clock) else None
    m_car_fin = re.fullmatch(r"使用(.+?)(完成比赛|赢得比赛)", caption)
    if m_car_fin:
        car = identify_condition_car(m_car_fin.group(1), veh_tuple)
        return (f"使用{car}{m_car_fin.group(2)}", "car_finish", car, None) if car else None
    if "使用" in caption or ("打破" in caption and not caption.startswith("打破比赛用时纪录")):
        return None
    if "用时" in caption or "纪录" in caption:
        m_gen = re.fullmatch(r"打破比赛用时纪录[:：]?(\d{1,2}:[0-5]\d(?:\.\d{3})?|[1-5]\d)秒?", caption)
        clock = normalize_clock(m_gen.group(1)) if m_gen else None
        return (f"打破比赛用时纪录:{clock}", "timed", None, clock) if clock else None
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
    return norm_label, kind, None, None


def parse_daily_condition_cards(
    rows: Iterable[Mapping[str, Any]],
    frame: Any = None,
    vehicles: Iterable[Mapping[str, Any]] = (),
    directory: Path | None = None,
) -> tuple[ConditionCard, ...]:
    """Parse all visible dual-condition cards on a Daily Condition Event hub."""
    row_list = list(rows)
    veh_tuple = tuple(vehicles)
    layout = layout_of_frame(frame)
    canvas_w = layout.canvas_width
    dy = int(round(layout.y_to_canvas(456, "center") - 456))

    pill_tokens: list[tuple[float, float, str, float]] = []
    for r in row_list:
        box = r.get("box")
        if not box or len(box) != 4 or float(r.get("confidence", 0)) < 0.65:
            continue
        x, y, w, h = box
        cx, cy = x + w / 2.0, y + h / 2.0
        if 80 <= cx <= canvas_w - 30 and 456 + dy <= cy <= 509 + dy:
            txt = screen.compact(str(r.get("text", "")))
            if txt and (re.search(r"\d|[/／]", txt) or txt in ("√", "✓", "✔")):
                pill_tokens.append((cx, float(x), txt, cy))
    pill_tokens.sort(key=lambda item: item[1])

    merged_pills: list[tuple[float, str, float]] = []
    for cx, _left_x, txt, cy in pill_tokens:
        if merged_pills and abs(cx - merged_pills[-1][0]) <= 64:
            prev_cx, prev_txt, prev_cy = merged_pills[-1]
            merged_pills[-1] = ((prev_cx + cx) / 2.0, prev_txt + txt, (prev_cy + cy) / 2.0)
        else:
            merged_pills.append((cx, txt, cy))

    cards: dict[str, ConditionCard] = {}
    for mid, raw_counter, counter_y in merged_pills:
        if not (135 <= mid <= canvas_w - 45):
            continue
        pair = parse_daily_counter(raw_counter, frame, directory, mid, (456 + dy, 513 + dy), counter_y=counter_y)
        if pair is None:
            continue
        # On taller panels a nominal caption ROI includes the counter itself.
        # Measure the caption below its own pill and keep the next column out.
        half = min(166, round(148 * layout.canvas_height / 720))
        words = screen.region(row_list, (max(18, mid - half), max(495 + dy, round(counter_y+15)),
                                         min(canvas_w - 4, mid + half), 618 + dy), 0.55)
        if not words:
            continue
        caption = "".join(t for _, _, t in sort_ocr_lines(words))
        if not caption or caption.endswith(":"):
            continue
        classified = _classify_caption(caption, veh_tuple)
        if classified is None:
            continue
        label, kind, car, clock = classified
        pill_color = badge(frame, round(mid), counter_y=counter_y) if frame is not None else None
        locked = bool(frame is not None and pair[0] == 0 and pill_color != "blue")
        cards[label] = ConditionCard(label, pair[0], pair[1], kind, locked, car, clock, mid, counter_y, pill_color)
    return tuple(cards.values())


def _select_spin_points(actions: list[dict[str, Any]], *, max_spins: int = 5) -> list[int]:
    busy: list[tuple[int, int]] = []
    for act in actions:
        p0 = int(act.get("progress_gte", 0))
        p1 = int(act.get("until_progress_gte", p0 + 3))
        busy.append((max(0, p0 - 2), min(100, p1 + 2)))
    picks: list[int] = []
    for p in (18, 34, 50, 66, 82, 26, 42, 58, 74, 88):
        if len(picks) >= max_spins:
            break
        if any(lo <= p <= hi for lo, hi in busy):
            continue
        if any(abs(p - prev) < 10 for prev in picks):
            continue
        picks.append(p)
    return sorted(picks)


def adapt_condition_strategy(doc: Mapping[str, Any] | None, plan: ConditionPlan | None) -> Any:
    """Adapt a track strategy purely inside ``engine/`` for condition stunts & speed targets."""
    if not doc or plan is None or not plan.stunt_targets:
        return doc
    targets = set(plan.stunt_targets)
    if not (targets & {"spin", "shockwave", "perfect"}):
        return doc
    variant = deepcopy(dict(doc))
    if "shockwave" in targets:
        variant.setdefault("nitro_policy", {}).update(auto_sw=True, auto_perfect_blue=False, sw_suppress_ranges=[])
    else:
        apply_perfect_nitro_policy(variant, targets)
    if "spin" in targets:
        actions = list(variant.get("actions") or ())
        for p in _select_spin_points(actions, max_spins=5):
            actions.append({"id": f"dc_spin_{p}", "action": "double_tap_360", "progress_gte": p,
                            "not_after": min(98, p + (2 if plan.preserve_speed else 1))})
        actions.sort(key=lambda a: a["progress_gte"])
        variant["actions"] = actions
    if variant == doc:
        return doc
    validate_track_strategy_v2(variant)
    return variant


def apply_perfect_nitro_policy(variant: dict[str, Any], targets: Iterable[str]) -> bool:
    """Space blue taps on existing boosts and drift exits without adding stops or routes."""
    target_set = set(targets)
    if "perfect" not in target_set or "shockwave" in target_set:
        return False
    policy = variant.setdefault("nitro_policy", {})
    policy.update(auto_sw=False, auto_perfect_blue=True, blue_suppress_ranges=[])
    for command in variant.get("actions", ()):
        if command.get("action") in ("nitro_yellow", "nitro_orange", "nitro_sw"):
            command["action"] = "nitro_blue"
            command.pop("require_sw", None)
        for field in ("exit_nitro", "post_nitro"):
            if command.get(field) in ("orange", "yellow", "sw"):
                command[field] = "blue"
        if (command.get("action") == "nitro_blue" or command.get("exit_nitro") == "blue"
                or command.get("post_nitro") == "blue"):
            # Cyan marks where the charge must drain to. It appears well
            # before that instant. Never let a second, automatic tap preempt it.
            command["pair_delay_ms"] = 760
            policy.update(auto_perfect_blue=False, fallback_nitro_interval_ms=30000, min_nitro_for_fallback=1.)
    return True


class CarTimedStopLoss:
    """Track consecutive pure-speed misses on unlocked ``car_timed`` goals per car."""

    def __init__(self, max_misses: int = 2) -> None:
        if type(max_misses) is not int or max_misses < 1:
            raise ValueError("max_misses must be a positive integer")
        self.max_misses = max_misses
        self._misses: dict[str, int] = {}
        self.blocked_cars: set[str] = set()

    def reset(self) -> None:
        self._misses.clear()
        self.blocked_cars.clear()

    def is_blocked(self, car: str | None) -> bool:
        return bool(car and car in self.blocked_cars)

    def misses_of(self, car: str | None) -> int:
        return self._misses.get(car, 0) if car else 0

    def observe_race(
        self,
        car: str | None,
        *,
        pure_speed: bool,
        before_cards: Iterable[ConditionCard],
        after_cards: Iterable[ConditionCard],
    ) -> bool:
        """Record one settled race. Returns True when ``car`` newly triggers stop-loss."""
        if not car or not pure_speed:
            return False
        before_map = {c.label: c for c in before_cards}
        after_map = {c.label: c for c in after_cards}
        pending_own = [
            c for c in before_map.values()
            if c.actionable and c.kind == "car_timed" and c.car == car
        ]
        if not pending_own:
            return False
        advanced_own = any(
            (after_map.get(c.label) is not None and after_map[c.label].done > c.done)
            for c in pending_own
        )
        if advanced_own:
            self._misses[car] = 0
            return False
        count = self._misses.get(car, 0) + 1
        self._misses[car] = count
        if count >= self.max_misses and car not in self.blocked_cars:
            self.blocked_cars.add(car)
            return True
        return False


def plan_condition_round(
    cards: Iterable[ConditionCard],
    *,
    stop_loss: CarTimedStopLoss | None = None,
    speed_only_cars: Iterable[str] = (),
) -> ConditionPlan:
    """Derive priority cars, stunt targets, and speed-preservation mode from visible cards."""
    card_list = tuple(cards)
    speed_only = set(speed_only_cars)
    pending_unlocked = [c for c in card_list if c.actionable]
    pending_locked = [c for c in card_list if c.pending and c.locked]
    priority_cars: list[str] = []
    target_clock_by_car: dict[str, int] = {}
    for c in pending_unlocked:
        if c.car and (stop_loss is None or not stop_loss.is_blocked(c.car)):
            if c.car not in priority_cars:
                priority_cars.append(c.car)
            if c.kind == "car_timed" and c.target_ms is not None:
                prev = target_clock_by_car.get(c.car)
                target_clock_by_car[c.car] = min(prev, c.target_ms) if prev is not None else c.target_ms
    active_car = priority_cars[0] if priority_cars else None
    raw_stunts = {c.kind for c in pending_unlocked if c.kind in _STUNT_KINDS}
    stunts = frozenset() if (active_car and active_car in speed_only) else frozenset(raw_stunts)
    preserve_speed = bool(
        (active_car and active_car in target_clock_by_car)
        or any(c.kind == "timed" for c in pending_unlocked)
    )
    all_done = bool(card_list) and not pending_unlocked
    return ConditionPlan(
        all_done=all_done,
        priority_cars=tuple(priority_cars),
        stunt_targets=stunts,
        preserve_speed=preserve_speed,
        pending_unlocked=len(pending_unlocked),
        pending_locked=len(pending_locked),
        target_clock_by_car=target_clock_by_car,
        general_pending=any(not card.car for card in pending_unlocked),
    )


def record_condition_adaptation(
    car: str | None,
    *,
    had_stunts: bool,
    actual_ms: int | None,
    target_ms: int | None,
    before_cards: Iterable[ConditionCard],
    after_cards: Iterable[ConditionCard],
    speed_only_cars: set[str],
    stop_loss: CarTimedStopLoss,
) -> tuple[bool, bool]:
    """Update ``speed_only_cars`` & ``stop_loss`` after a settled race. Returns ``(switched_speed, stopped_loss)``."""
    if not car:
        return False, False
    switched = False
    if had_stunts and target_ms is not None and actual_ms is not None and actual_ms > target_ms:
        if car not in speed_only_cars:
            speed_only_cars.add(car)
            switched = True
    stopped = stop_loss.observe_race(
        car,
        pure_speed=not had_stunts,
        before_cards=before_cards,
        after_cards=after_cards,
    )
    return switched, stopped


__all__ = [
    "CarTimedStopLoss",
    "ConditionCard",
    "ConditionPlan",
    "apply_perfect_nitro_policy",
    "clock_to_ms",
    "identify_condition_car",
    "is_excluded_condition_title",
    "normalize_clock",
    "parse_daily_condition_cards",
    "parse_daily_counter",
    "plan_condition_round",
    "read_header_text",
    "record_condition_adaptation",
    "sort_ocr_lines",
]
