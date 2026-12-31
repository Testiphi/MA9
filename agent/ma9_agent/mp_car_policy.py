"""Classic car orders, fuel priorities, rewards and stop rules."""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence

from .mp_classic_screen import parse_league_from_text
from .mp_car_exclusions import normalized_exclusions
from .mp_card_screen import _norm_car_key, match_priority_car_index
from .models import League
from .mp_detail_match import list_glyph_hint, performance_gate
from .mp_event_screen import CLASSIC_LIMIT

FULL_AND_LEAGUE = "series_full_and_league"
FULL_SCORE_RULES = frozenset(("series_full", "series_full_or_legend", FULL_AND_LEAGUE))


def combined_goal(league: League) -> str:
    return f"{CLASSIC_LIMIT} 分且达到{league.label}或以上"


def load_mp_car_selection_strategy(path_or_root: str | Path | None = None) -> dict[str, Any]:
    """Load user-customizable per-league car priority config (with current rating fallback).

    When ``path_or_root`` is a directory, prefers user overrides in
    ``config/mp_car_selection_strategy.json`` over the bundled
    ``data/sources/mp_car_selection_strategy.json``.
    """
    default_doc: dict[str, Any] = {
        "schema_version": 1,
        "fallback_mode": "rating_reverse",
        "allow_lower_league_fallback": True,
        "zero_swipe_fast_reuse": True,
        "leagues": {},
        "disabled_by_league": {},
        "name_aliases": {},
    }
    if path_or_root is None:
        return default_doc
    p = Path(path_or_root)
    if p.is_dir():
        user_override = p / "config/mp_car_selection_strategy.json"
        p = user_override if user_override.is_file() else (p / "data/sources/mp_car_selection_strategy.json")
    if not p.is_file():
        return default_doc
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {**default_doc, **raw}
    except Exception:
        pass
    return default_doc


def parse_custom_priority_cars(raw: str | Sequence[str] | None) -> list[str]:
    """Parse user-entered car names separated by commas, semicolons, or newlines."""
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = re.split(r"[,，;；\r\n]+", raw)
    else:
        parts = [str(item) for item in raw]
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        cleaned = re.sub(r"\s+", " ", str(part).strip())
        key = cleaned.upper()
        if cleaned and key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out


def resolve_rank_fallback(strategy, rank_fallback_policy: str | None = None) -> str:
    policy = strategy.get("rank_fallback_policy") if rank_fallback_policy is None else rank_fallback_policy
    if policy is not None:
        if policy not in ("low_garage_auto", "strict_90", "always"):
            raise ValueError("unknown multiplayer rank fallback policy")
        return policy
    legacy = strategy.get("allow_rank_fallback")
    if legacy is True:
        return "always"
    if legacy is False and strategy.get("rank_fallback_explicit", True):
        return "strict_90"
    return "low_garage_auto"


class ClassicRankScan:
    """Keep first-pass ownership evidence independent of priority order and relocation."""

    def __init__(self, strategy, catalog, exclusions, player, rank_fallback_policy=None):
        self.policy = resolve_rank_fallback(strategy, rank_fallback_policy)
        self.catalog = catalog
        self.exclusions = exclusions
        self.floors = strategy.get("_stock_ranks", {})
        self.hints = {}
        self.pool = {}  # Preserve scan order on rating ties.
        self.ready = set()
        self.dry = {}
        self.weak_dry = {}
        self.incomplete = False
        self.counts = dict(pages=0, complete=0, fuel_known=0, has_oil=0, no_oil=0, fuel_unknown=0,
                           below_floor=0, uncertain_detail=0, locked_or_star_up=0,
                           above_floor_ready=0, owned_above_floor_dry=0, rank_unknown=0)
        for (league, model), (card, at) in strategy.get("_last_units", {}).items():
            target = card.get("league") or league
            if (league != player or not catalog or card.get("is_event_free_try")
                    or target != player and not strategy.get("allow_lower_league_fallback", True)
                    or exclusions.excludes(target, model)):
                continue
            info = performance_gate(catalog, model, card.get("rating"))
            if info["reason"] is None:
                self.dry[info["model"]] = (card, at)
            elif info["reason"] == "below_rank_floor" and self.plausible(info):
                self.weak_dry[info["model"]] = (card, at)

    def plausible(self, info):
        rating, maximum = info["rating"], info["max_rank"]
        base = self.floors.get(info["model"])
        return bool(base and base <= rating <= maximum and (rating >= 1000 or rating + 1000 > maximum))

    def glyph_hint(self, card):
        if not card.vehicle_title or not card.rating or card.rating < 1000:
            return None
        if card.vehicle_title not in self.hints:
            self.hints[card.vehicle_title] = list_glyph_hint(card.vehicle_title, self.catalog)
        return self.hints[card.vehicle_title]

    def performance(self, card):
        info = performance_gate(self.catalog, card.vehicle_title, card.rating)
        if info["reason"] == "unknown_max_rank" and (hinted := self.glyph_hint(card)):
            info = performance_gate(self.catalog, hinted, card.rating)
            info["list_glyph_hint"] = True
        return info

    def observe(self, cards, league):
        counts = self.counts
        counts["pages"] += 1
        if not any(c.fully_visible for c in cards):
            self.incomplete = True
        for card in cards:
            if not card.fully_visible:
                continue
            counts["complete"] += 1
            if self.exclusions.excludes(league, card.vehicle_title):
                continue
            info = self.performance(card) if self.catalog and not card.is_event_free_try else None
            if info and self.exclusions.excludes(league, info.get("model")):
                continue
            if card.fuel_status not in ("NO_OIL", "HAS_OIL"):
                counts["fuel_unknown"] += 1
                continue
            counts["fuel_known"] += 1
            dry = card.fuel_status == "NO_OIL"
            counts["no_oil" if dry else "has_oil"] += 1
            if not info:
                continue
            if info["reason"] not in (None, "below_rank_floor"):
                counts["rank_unknown"] += 1
                continue
            model = info["model"]
            if dry:
                group = self.dry if info["reason"] is None else self.weak_dry
                group.setdefault(model, (dict(card.to_dict(), vehicle_title=model), None))
            elif info["reason"] is None:
                self.ready.add(model)
                self.dry.pop(model, None)
            else:
                self.weak_dry.pop(model, None)
        counts.update(above_floor_ready=len(self.ready), owned_above_floor_dry=len(self.dry))

    def can_fallback(self):
        return self.policy == "always" or (self.policy == "low_garage_auto" and not (
            self.dry or self.ready or self.incomplete or self.counts["fuel_unknown"]
            or self.counts["rank_unknown"] or self.counts["uncertain_detail"]))

    def dry_cars(self):
        dry = dict(self.dry)
        if self.can_fallback():
            dry.update(self.weak_dry)
        if dry:
            self.counts["no_oil"] = max(self.counts["no_oil"], len(dry))
        return list(dry.values())


def build_effective_car_strategy(
    base_strategy: Mapping[str, Any],
    *,
    car_selection_mode: str = "smart_priority",
    custom_priority_cars: str | Sequence[str] | None = None,
    zero_swipe_fast_reuse: bool | None = None,
    allow_lower_league_fallback: bool | None = None,
    rank_fallback_policy: str | None = None,
    allow_rank_fallback: bool | None = None,
    rank_fallback_explicit: bool | None = None,
) -> dict[str, Any]:
    """Build runtime car-selection strategy dict from base config + GUI overrides."""
    eff = dict(base_strategy)
    if allow_rank_fallback is not None:
        eff["allow_rank_fallback"] = allow_rank_fallback
    if rank_fallback_explicit is not None:
        eff["rank_fallback_explicit"] = rank_fallback_explicit
    eff["rank_fallback_policy"] = resolve_rank_fallback(eff, rank_fallback_policy)
    if "disabled_by_league" in eff:
        eff["disabled_by_league"] = normalized_exclusions(eff["disabled_by_league"])
    base_leagues = eff.get("leagues") if isinstance(eff.get("leagues"), Mapping) else {}
    mode = str(car_selection_mode or "smart_priority").strip().lower()
    if mode == "ordered_list":
        eff["cross_page_priority"] = True
    if mode in ("full_star_reverse", "rating_reverse"):
        eff["cross_page_priority"] = False
        eff["leagues"] = {}
    elif mode == "custom_inline":
        custom = parse_custom_priority_cars(custom_priority_cars)
        if custom:
            merged_leagues: dict[str, list[str]] = {}
            for lg in League:
                existing = list(base_leagues.get(lg.label, ()))
                seen_u = {c.upper() for c in custom}
                merged_leagues[lg.label] = [*custom, *(c for c in existing if c.upper() not in seen_u)]
            eff["leagues"] = merged_leagues
        else:
            eff["leagues"] = {str(k): list(v) for k, v in base_leagues.items()}
    else:
        eff["leagues"] = {str(k): list(v) for k, v in base_leagues.items()}

    if zero_swipe_fast_reuse is not None:
        eff["zero_swipe_fast_reuse"] = bool(zero_swipe_fast_reuse)
    if allow_lower_league_fallback is not None:
        eff["allow_lower_league_fallback"] = bool(allow_lower_league_fallback)
    return eff


def configure_fuel_policy(strategy: dict, override: str | None = None) -> None:
    """Operate on the private per-run strategy, never the saved order."""
    policy = override or strategy.get("fuel_policy", "auto")
    if policy not in ("auto", "smart", "drain", "rotate"):
        raise ValueError("unknown multiplayer fuel policy")
    if policy in ("drain", "rotate"):
        if not any(strategy["leagues"].values()):
            raise ValueError("按车单用油需要至少一个非空段位车单，请关闭性能分倒序或改用默认用油方式")
        strategy["cross_page_priority"] = True
    strategy["fuel_policy"] = policy
    strategy.pop("_fuel_hint", None)
    strategy.pop("_position_hint", None)


def _remember_position(strategy, row):
    """One settled race, one relative offset. Never persist input coordinates."""
    strategy.pop("_position_hint", None)
    if (strategy.get("fuel_policy") not in ("drain", "smart") or row.get("status") != "completed"
            or not all(row.get(k) is True for k in ("settled", "returned", "result_confirmed"))):
        return
    sel = row["selection"]
    page = sel.get("page")
    if page == -1 and sel.get("position_probe", {}).get("hit") == "current":
        page = sel["position_probe"]["page"]
    fuel = row["final_detail"].get("fuel_cur")
    perf = sel.get("performance") or {}
    if (type(page) is not int or page < 1 or not sel.get("owned_anchor")
            or type(fuel) is not int or fuel <= 1 or not perf.get("model")
            or type(perf.get("rating")) is not int or sel["card"].get("is_event_free_try")
            or sel["league"] != row.get("player_league")
            or sel["league"] != (row.get("post_lobby") or {}).get("league")):
        return
    strategy["_position_hint"] = dict(league=sel["league"], page=page,
                                      model=perf["model"], rating=perf["rating"])


def _fuel_rank(card, strategy, league):
    """Break scheduling ties using one settled race, never infer live fuel."""
    hint = strategy.get("_fuel_hint") or {}
    adjustment = 0
    if (strategy.get("fuel_policy") == "smart" and hint.get("league") == league
            and card.fuel_status == "HAS_OIL" and card.rating == hint.get("rating")
            and _norm_car_key(card.vehicle_title) in (hint["model"], hint.get("card_title"))):
        adjustment = -1 if hint["last_unit"] else 1
    # A reusable fallback must not outrank a newly visible priority car.
    return (int(adjustment >= 0), int(card.priority_index is not None),
            adjustment, card.rank_sort_key())


def advance_fuel_order(strategy: dict, row: dict) -> None:
    """Advance only a completed round, using the actually selected league and slot."""
    _remember_position(strategy, row)
    policy = strategy.get("fuel_policy", "auto")
    if policy == "auto" or row.get("status") != "completed":
        return
    selected = row["selection"]
    league = selected["league"]
    if policy == "smart":
        strategy.pop("_fuel_hint", None)
        fuel = row["final_detail"].get("fuel_cur")
        capacity = row["final_detail"].get("fuel_max")
        performance = selected.get("performance") or {}
        model = performance.get("model")
        rating = performance.get("rating")
        if (not all(row.get(k) is True for k in ("settled", "returned", "result_confirmed"))
                or type(fuel) is not int or type(capacity) is not int or not 1 <= fuel <= capacity
                or type(rating) is not int or not model or selected["card"].get("is_event_free_try")
                or strategy.get("cross_page_priority")):
            return
        hint = dict(league=league, model=model, rating=rating, last_unit=fuel == 1)
        card_title = _norm_car_key(selected["card"].get("vehicle_title"))
        if len(card_title) >= 8 and model.endswith(card_title):
            hint["card_title"] = card_title
        strategy["_fuel_hint"] = hint
        row["fuel_order"] = dict(policy=policy, before=fuel, **hint)
        return
    order = strategy["leagues"].get(league, [])
    index = selected["card"].get("priority_index")
    if type(index) is not int or not 0 <= index < len(order):
        return
    # A positive reading is only a scheduling hint. Check real fuel next round.
    move = policy == "rotate" or row["final_detail"].get("fuel_cur") == 1
    offset = index + int(move)
    next_order = order[offset:] + order[:offset]
    # A saved catalog title and a built-in shorthand may name the same car.
    # Keep its other matching entries at the back, preserving variant guards.
    if move:
        model = (selected.get("performance") or {}).get("model") or selected["card"].get("vehicle_title")
        if model:
            next_order.sort(key=lambda name: match_priority_car_index(
                model, [name], aliases=strategy.get("name_aliases")) is not None)
    strategy["leagues"][league] = next_order
    row["fuel_order"] = dict(policy=policy, league=league, used=order[index], next=next_order[0])


def build_dynamic_reward_picker(
    mode: str = "avoid_red_trade",
    slot: int = 1,
    preferred_cars: str | Sequence[str] | None = None,
) -> Callable[[list[dict[str, Any]]], int | None] | None:
    """Return a ``dynamic_reward_picker`` callback for milestone dynamic-reward screens."""
    norm = str(mode or "avoid_red_trade").strip().lower()
    if norm == "leftmost":
        return lambda _candidates: 0
    if norm == "fixed_slot":
        idx = max(0, min(4, int(slot) - 1))
        return lambda candidates: min(idx, max(0, len(candidates) - 1)) if candidates else 0
    if norm == "by_car_name":
        wanted = [t for c in parse_custom_priority_cars(preferred_cars) if (t := _norm_car_key(c))]
        if wanted:
            return _RewardPriority(wanted)
    return None


class _RewardPriority:
    """Keep the old callback interface and allow priority comparison across pages."""
    def __init__(self, wanted):
        self.keys = tuple(t.replace(" ", "") for t in wanted)

    def rank(self, model, maker="", kind="blueprint"):
        if kind != "blueprint":
            return len(self.keys)
        name = _norm_car_key(model).replace(" ", "")
        full = _norm_car_key(maker).replace(" ", "") + name
        for rank, key in enumerate(self.keys):
            # Short car names such as GT must not select a GT3 or a CLK-GTR.
            if key in (name, full) or (len(key) >= 4 and key in full):
                return rank
        return len(self.keys)

    def __call__(self, candidates):
        matches = [(self.rank(" ".join(c.get("texts") or ())), int(c["index"]))
                   for c in candidates if not c.get("has_red_trade_badge")]
        best = min(matches,default=None)
        return best[1] if best and best[0] < len(self.keys) else None


def _coerce_league(value: League | str | None) -> League | None:
    if value is None or isinstance(value, League):
        return value
    text = str(value).strip()
    if not text:
        return None
    parsed = parse_league_from_text(text)
    if parsed is not None:
        return parsed
    try:
        return League.from_label(text)
    except Exception:
        return None


def check_mp_stop_condition(
    *,
    stop_rule: str = "none",
    league: League | str | None = None,
    rating: int | None = None,
    milestone_score: int | None = None,
    rank_position: int | None = None,
    target_league: League | str | None = None,
    target_rating: int | None = None,
    target_milestone: int | None = None,
    target_rank: int | None = None,
) -> tuple[bool, str | None]:
    """Evaluate Multiplayer auto-stop target rules against live Intro readings."""
    rule = str(stop_rule or "none").strip().lower()
    if rule in ("", "none"):
        return False, None

    cur_lg = _coerce_league(league)
    tgt_lg = _coerce_league(target_league)
    lg_hit = cur_lg is not None and tgt_lg is not None and int(cur_lg) >= int(tgt_lg)
    if rule in FULL_SCORE_RULES:
        # Both facts must come from the same current lobby, not earlier rounds.
        full = type(milestone_score) is int and milestone_score >= CLASSIC_LIMIT
        if rule == FULL_AND_LEAGUE:
            if full and lg_hit:
                return True, combined_goal(tgt_lg)
            return False, None
        if full:
            return True, f"多人上系列赛分数已达 {CLASSIC_LIMIT}"
        if rule == "series_full_or_legend" and cur_lg == League.LEGEND:
            return True, "已达到传奇联赛"
        return False, None
    rating_hit = (
        rating is not None
        and target_rating is not None
        and int(target_rating) > 0
        and int(rating) >= int(target_rating)
    )
    milestone_hit = (
        milestone_score is not None
        and target_milestone is not None
        and int(target_milestone) > 0
        and int(milestone_score) >= int(target_milestone)
    )
    rank_hit = (
        rank_position is not None
        and target_rank is not None
        and int(target_rank) > 0
        and int(rank_position) <= int(target_rank)
    )

    if rule == "target_league" and lg_hit and cur_lg is not None and tgt_lg is not None:
        return True, f"段位达标（当前 {cur_lg.label} >= 目标 {tgt_lg.label}）"
    if rule == "target_rating" and rating_hit:
        return True, f"评级分达标（当前 {int(rating):,} >= 目标 {int(target_rating):,}）"
    if rule == "target_milestone" and milestone_hit:
        return True, f"里程碑分达标（当前 {int(milestone_score):,} >= 目标 {int(target_milestone):,}）"
    if rule == "target_rank" and rank_hit:
        return True, f"排行榜排名达标（当前 #{int(rank_position):,} <= 目标 #{int(target_rank):,}）"
    if rule == "league_or_rank":
        if lg_hit and cur_lg is not None and tgt_lg is not None:
            return True, f"段位达标（当前 {cur_lg.label} >= 目标 {tgt_lg.label}）"
        if rank_hit:
            return True, f"排行榜排名达标（当前 #{int(rank_position):,} <= 目标 #{int(target_rank):,}）"
    if rule == "league_and_rank" and lg_hit and rank_hit and cur_lg is not None and tgt_lg is not None:
        return (
            True,
            f"段位与排名双达标（{cur_lg.label} >= {tgt_lg.label} 且 #{int(rank_position):,} <= #{int(target_rank):,}）",
        )
    return False, None
