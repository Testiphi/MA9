"""Read the Multiplayer hub by series and layout, independently of the rotating rule name."""
from __future__ import annotations

from dataclasses import dataclass
import re

from .mp_event_pool import Event, UPPER_TITLES
from .screen_evidence import Evidence, Word, only

_UNAVAILABLE = re.compile("赛事结束|已结束|未开放|不可用|尚未开始|即将开始|距离开始|敬请期待|领取|解锁|奖励已就绪")


def card_unavailable(rows, x):
    """Only veto the covered panel. Its neighbor can have a live countdown."""
    return any(_UNAVAILABLE.search(w.text)
               for w in Evidence.read(rows).region((x-120, 65, x+121, 570), 0))


@dataclass(frozen=True)
class Hub:
    left: Word
    arena: Word
    centers: dict[Event | None, int]
    world: bool


def columns(arena_x):
    # The arena is NOT the weekend card, even when it is the rightmost item.
    if abs(arena_x - 1067) <= 34:
        return {None: 211, Event.TRIAL: 497, Event.WEEKEND: 783}
    if abs(arena_x - 925) <= 34:
        return {None: 355, Event.TRIAL: 640}
    return {}


def read_hub(rows):
    rows = Evidence.read(rows)
    arena = rows.unique((850, 355, 1160, 476), {"对决", "擂台"}, .90)
    if not arena or not (centers := columns(arena.x)):
        return None
    x = centers[None]
    strip = (30, 355, 1250, 492)
    worlds = [w for w in rows.region(strip, 0) if w.text == "世界系列赛"]
    if worlds:
        world = only(worlds)
        if (not world or world.score < .90 or abs(world.x - x) > 42
                or not 19 <= world.y - arena.y <= 62):
            return None
        left = only(w for w in rows.region((x-50, arena.y-18, x+51, arena.y+21), .90))
        if (not left or not re.fullmatch(r"[一-鿿A-Za-z0-9·+\-]{2,24}", left.text)
                or left.text.isdigit() or left.text in {"试驾挑战", "周末对决", "对决", "擂台", "世界系列赛"}
                or not 19 <= world.y-left.y <= 55 or abs(left.x-world.x) > 36):
            return None
        # Reject a moving carousel, a mislabeled panel or a cropped four-card screen.
        for w in rows.region((30, 140, 1250, 492), 0):
            if w.text in {"大师系列赛", "试驾挑战"} and abs(w.x-centers[Event.TRIAL]) > 48:
                return None
            if w.text in {"周末系列赛", "周末对决"} and (
                    Event.WEEKEND not in centers or abs(w.x-centers[Event.WEEKEND]) > 48):
                return None
    else:
        # Older captures sometimes omit the subtitle. Only an already known
        # title can establish the first panel on that layout.
        left = rows.unique((x-48, 355, x+49, 462), UPPER_TITLES, .90)
    if not left or abs(left.y-arena.y) > 25:
        return None
    # A weak second title can be the first visible edge of a moving card.
    # Weekend rules may reuse the World title, but a trial never does.
    trial_x = centers[Event.TRIAL]
    for word in rows.region((30, 355, 1250, 492), 0):
        if word.text in UPPER_TITLES and (abs(word.x-trial_x) <= 90
                                        or (abs(word.x-x) <= 90 and word is not left)):
            return None
    if any(w.text in {"大师系列赛", "试驾挑战", "周末对决", "周末系列赛", "对决", "擂台"}
           for w in rows.region((x-94, 140, x+95, 492), 0)):
        return None
    return Hub(left, arena, centers, bool(worlds))


def upper_entry(rows):
    """Positive spatial evidence is required even for a familiar title."""
    rows = Evidence.read(rows)
    hub = read_hub(rows)
    if not hub:
        return None
    x = hub.centers[Event.TRIAL]
    trial = rows.unique((x-48, 355, x+49, 462), {Event.TRIAL.value}, .90)
    if not trial or abs(trial.y - hub.left.y) > 25:
        return None
    if hub.world:
        if not rows.unique((630, 605, 908, 720), {"多人", "多人游戏"}, .85):
            return None
        if not rows.unique((x-48, 433, x+49, 483), {"大师系列赛"}, .90):
            return None
    left = hub.left
    if card_unavailable(rows, left.x):
        return None
    return left
