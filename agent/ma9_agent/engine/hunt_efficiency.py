"""Per-task car-hunt decisions. No inventory, wallet, reward count or input authority."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable

from .car_picker.policy import canonical_car_key

if TYPE_CHECKING:
    from .hunt_objectives import HuntObjective


_CAR = ("car_timed", "car_finish")
_TIMED = ("car_timed", "timed")
_STUNT = ("spin", "drift")
_UNKNOWN = "未能核实寻车条件或本局结果，已停止连跑和补票。"
_UPGRADE = "本轮未找到能满足全部车包条件的可用车辆，已停止寻车。请先升级车辆。"
_NO_PROGRESS = "指定车图纸进度未增加，已停止寻车。请先升级车辆。"


def _positive(value) -> bool:
    return type(value) is int and value > 0


def _valid_target(value, required: bool) -> bool:
    return _positive(value) if required else value is None


def _key(car) -> str:
    return canonical_car_key(car) if isinstance(car, str) else ""


@dataclass(frozen=True)
class HuntPlan:
    """Garage ranking constraints. Only previously successful cars bypass the score floor."""
    priority_cars: tuple[str, ...] = ()
    excluded_keys: frozenset[str] = frozenset()
    min_score: int | None = None
    allow_any_fallback: bool = False
    stop: bool = False
    reason: str = ""
    message: str = ""
    full_keys: frozenset[str] = frozenset()

    def accepts(self, car: str | None, score: int | None) -> bool:
        key = _key(car)
        if self.stop or not key or key in self.excluded_keys or not _positive(score):
            return False
        if self.min_score is not None and score <= self.min_score and key not in self.full_keys:
            return False
        return self.allow_any_fallback or any(_key(title) == key for title in self.priority_cars)


@dataclass(frozen=True)
class HuntResult:
    """Counts conditions estimated to be met, never packs granted."""
    met: int | None
    total: int | None
    shortfall_ms: int | None
    blueprint_progress: bool
    stop: bool
    reason: str
    message: str


def _identity(card: HuntObjective) -> tuple:
    return (card.reward, card.kind, _key(card.car), card.target_ms or 0,
            getattr(card, "amount", None) or 0, card.total or 0)


def _read(cards: Iterable[HuntObjective], complete: bool) -> tuple[HuntObjective, ...] | None:
    """Retain distinct repeat cards with the same condition. Never count a locked key."""
    if complete is not True:
        return None
    active = []
    for c in cards or ():
        if getattr(c, "locked", False) is True or getattr(c, "reward", None) == "key":
            continue
        if getattr(c, "reward", None) not in ("blueprint", "pack"):
            return None
        if c.kind not in (*_CAR, "timed", "finish", *_STUNT) or (c.kind in _CAR) != bool(_key(c.car)):
            return None
        if not _valid_target(c.target_ms, c.kind in _TIMED):
            return None
        if not _valid_target(getattr(c, "amount", None), c.kind in _STUNT):
            return None
        if c.reward == "blueprint":
            if not _positive(c.total) or type(c.done) is not int or not 0 <= c.done <= c.total:
                return None
        elif c.done is not None or c.total is not None or (c.kind not in _TIMED and type(c.met) is not bool):
            return None
        active.append(c)
    return tuple(sorted(active, key=lambda c: (_identity(c), c.done or 0))) or None


def _pending(card: HuntObjective) -> bool:
    return card.reward == "blueprint" and card.done < card.total


def _same_objectives(before, after) -> bool:
    return len(before) == len(after) and all(
        _identity(a) == _identity(b) and (a.done is None or b.done >= a.done)
        for a, b in zip(before, after)
    )


def _gap(actual_ms: int, target_ms: int) -> int:
    # 打破 is strict. An equal time still needs one millisecond.
    return max(0, actual_ms - target_ms + 1)


def _estimate(cards, car_key, actual_ms):
    met, total, shortfall = 0, 0, 0
    stunts = []
    for c in cards:
        if c.reward != "pack":
            continue
        total += 1
        if c.kind in _CAR and _key(c.car) != car_key:
            continue
        if c.kind in _TIMED:
            gap = _gap(actual_ms, c.target_ms)
            shortfall = max(shortfall, gap)
            met += int(gap == 0)
        else:
            # A finish alone proves neither a win nor a stunt. Use the post-race badge.
            met += int(c.met)
            if not c.met and c.kind in _STUNT:
                stunts.append(f"旋转 360 度 {c.amount} 次" if c.kind == "spin" else f"漂移 {c.amount} 米")
    return met, total, shortfall, stunts


def _summary(actual_ms, met, total, shortfall, stunts) -> str:
    text = f"本局用时 {actual_ms / 1000:.3f} 秒"
    if total:
        text += f"，预计满足 {met}/{total} 项车包条件"
    if met < total:
        text += f"，还差 {total - met} 项"
    if shortfall:
        text += f"，达成全部限时条件还需快 {shortfall / 1000:.3f} 秒"
    if stunts:
        text += "，未达成" + "、".join(stunts)
    return text + "。"


class HuntEfficiency:
    """One instance per hunt in a task. Call record once after a reconciled finish."""

    def __init__(self) -> None:
        self._poor: set[str] = set()
        self._missed: set[str] = set()
        self._top_misses: set[str] = set()
        self._full: dict[str, tuple[str, int]] = {}
        self._advanced: set[str] = set()
        self._min_score: int | None = None
        self._switch_from = ""
        self._seek_highest = False
        self._last = ()
        self._halt: HuntPlan | None = None

    def _stop(self, reason: str, message: str) -> HuntPlan:
        self._halt = HuntPlan(stop=True, reason=reason, message=message)
        return self._halt

    def exhausted(self) -> HuntPlan:
        """Call only after the garage has confirmed that no eligible choice remains."""
        if self._halt:
            return self._halt
        if self._poor:
            return self._stop("hunt_stop_loss", _UPGRADE)
        if self._missed:
            return self._stop("hunt_stop_loss", _NO_PROGRESS)
        return self._stop("empty", "未找到符合寻车条件的可用车辆，已停止。")

    def plan(self, cards: Iterable[HuntObjective], *, complete: bool = False) -> HuntPlan:
        if self._halt:
            return self._halt
        board = _read(cards, complete)
        if not board or self._last and not _same_objectives(self._last, board):
            return HuntPlan(stop=True, reason="hunt_unknown", message=_UNKNOWN)
        pending = [c for c in board if _pending(c)]
        repeat = any(c.reward == "pack" for c in board)
        if not pending and not repeat:
            return HuntPlan(stop=True, reason="goal", message="寻车图纸目标已完成。")
        excluded = frozenset(self._poor | ({self._switch_from} if self._switch_from else set()))
        targets = [c for c in pending if c.kind in _CAR and _key(c.car) not in self._missed | excluded]
        targets.sort(key=lambda c: (_key(c.car) not in self._advanced, c.target_ms is not None, -(c.target_ms or 0)))
        priority = {} if self._seek_highest else {_key(c.car): c.car for c in targets}
        general = repeat or any(c.kind not in _CAR for c in pending)
        # After a blueprint-only miss, exhaust the remaining independent goals and
        # let the garage compare all eligible scores before preferring a known car.
        if repeat and (not self._switch_from or self._seek_highest):
            for key, (name, _) in sorted(self._full.items(), key=lambda pair: -pair[1][1]):
                if key not in excluded:
                    priority.setdefault(key, name)
        if not priority and not general:
            return HuntPlan(stop=True, reason="hunt_stop_loss", message=_NO_PROGRESS)
        return HuntPlan(tuple(priority.values()), excluded, self._min_score, general,
                        reason="hunt_priority" if priority else "hunt_highest",
                        full_keys=frozenset(self._full) - excluded)

    def _blocked(self) -> HuntResult:
        halt = self._halt or self._stop("hunt_unknown", _UNKNOWN)
        return HuntResult(None, None, None, False, True, halt.reason, halt.message)

    def record(self, before_cards: Iterable[HuntObjective], after_cards: Iterable[HuntObjective], *,
               car: str | None, score: int | None, actual_ms: int | None, top: bool,
               complete: bool = False) -> HuntResult:
        before, after = _read(before_cards, complete), _read(after_cards, complete)
        key = _key(car)
        if (self._halt or not before or not after or not _same_objectives(before, after)
                or not _positive(actual_ms) or not _positive(score) or not key or type(top) is not bool):
            return self._blocked()
        plan = self.plan(before, complete=True)
        if not plan.accepts(car, score):
            if top and not plan.stop and plan.min_score is not None and score <= plan.min_score:
                self._stop("hunt_stop_loss", _UPGRADE)
            return self._blocked()
        met, total, shortfall, stunts = _estimate(after, key, actual_ms)
        own = [(a, b) for a, b in zip(before, after) if _pending(a) and _key(a.car) == key]
        if any(_pending(a) and a.car and _key(a.car) != key and b.done != a.done for a, b in zip(before, after)):
            return self._blocked()
        advanced = any(b.done > a.done for a, b in own)
        text = _summary(actual_ms, met, total, shortfall, stunts)
        self._last = after
        self._switch_from = ""
        self._seek_highest = met < total
        if advanced:
            self._advanced.add(key)
            text += "指定车图纸进度已增加。"
        elif own and key not in self._missed:
            self._missed.add(key)
            self._switch_from = key
            text += "指定车图纸进度未增加。"
            gaps = [_gap(actual_ms, a.target_ms) for a, _ in own if a.target_ms]
            if gaps and min(gaps):
                text += f"图纸限时还需快 {min(gaps) / 1000:.3f} 秒。"
        if met < total:
            self._poor.add(key)
            self._full.pop(key, None)
            if top:
                self._top_misses.add(key)
                if len(self._top_misses) >= 2:
                    self._stop("hunt_stop_loss", _UPGRADE)
            else:
                self._min_score = max(score, self._min_score or 0)
        elif total:
            self._full[key] = (car, score)
        plan = self.plan(after, complete=True)
        if plan.stop:
            self._halt = plan
            return HuntResult(met, total, shortfall, advanced, True, plan.reason, text + plan.message)
        switch = bool(self._switch_from or self._seek_highest)
        if switch:
            text += "下一局换车。"
        return HuntResult(met, total, shortfall, advanced, False,
                          "hunt_switch" if switch else "hunt_full", text)
