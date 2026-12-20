"""Read the Multiplayer hub by series and layout, independently of the rotating rule name."""
from __future__ import annotations

from dataclasses import dataclass
import re

from .mp_event_pool import Event, UPPER_TITLES
from .screen_evidence import Evidence, Word, only
from .viewport import ViewportLayout

_UNAVAILABLE = re.compile("赛事结束|已结束|未开放|不可用|尚未开始|即将开始|距离开始|敬请期待|领取|解锁|奖励已就绪")
_TAB_HINTS = {"多人", "多人游戏", "赛季", "每日", "通行证", "单人", "俱乐部"}


def _hub_context(rows, frame=None) -> tuple[Evidence, int, int, int]:
    """Return ``(evidence, dx_center, dy_center, dy_bottom)`` for 16:9, 20:9, and 16:10/3:2."""
    if frame is not None and getattr(frame, "ndim", 0) == 3:
        layout = ViewportLayout.from_frame(frame)
        ev = rows if isinstance(rows, Evidence) else Evidence.for_frame(rows, frame)
        dx = layout.active_left + (layout.active_width - 1280) // 2
        return ev, dx, layout.extra_height // 2, layout.extra_height

    if isinstance(rows, Evidence):
        ev = rows
    else:
        raw_list = list(rows)
        max_r = 1280
        max_b = 720
        for item in raw_list:
            if isinstance(item, dict):
                box = item.get("box")
                if isinstance(box, (list, tuple)) and len(box) == 4:
                    r = int(round(float(box[0]) + float(box[2])))
                    b = int(round(float(box[1]) + float(box[3])))
                    if 1280 < r <= 2560:
                        max_r = max(max_r, r)
                    if 720 < b <= 1080:
                        max_b = max(max_b, b)
        ev = Evidence.read(raw_list, max_width=max_r, max_height=max_b)

    dy_bot = 0
    tall_tabs = [w.y for w in ev.words if w.text in _TAB_HINTS and w.score >= 0.85 and w.y >= 705]
    if tall_tabs:
        mp_tabs = [w.y for w in ev.words if w.text in {"多人", "多人游戏"} and w.score >= 0.85 and w.y >= 705]
        anchor_y = min(mp_tabs) if mp_tabs else min(tall_tabs)
        dy_bot = max(0, min(300, int(round(anchor_y - 655))))

    dx = 0
    wide_arenas = [w.x for w in ev.words if w.text in {"对决", "擂台"} and w.score >= 0.90 and w.x > 1101]
    if wide_arenas and any(w.x > 1280 for w in ev.words):
        # 4-card ultrawide arena sits at 1067 + dx; 3-card ultrawide arena only exceeds 1101 when dx > 176
        cand_4 = wide_arenas[0] - 1067
        dx = cand_4 if cand_4 > 0 else 0

    return ev, dx, dy_bot // 2, dy_bot


def card_unavailable(rows, x, frame=None):
    """Only veto the covered panel. Its neighbor can have a live countdown."""
    ev, _, dy_mid, _ = _hub_context(rows, frame)
    return any(_UNAVAILABLE.search(w.text)
               for w in ev.region((x - 120, 65, x + 121, 570 + dy_mid), 0))


@dataclass(frozen=True)
class Hub:
    left: Word
    arena: Word
    centers: dict[Event | None, int]
    world: bool


def columns(arena_x, dx: int = 0):
    # The arena is NOT the weekend card, even when it is the rightmost item.
    rel_x = arena_x - dx
    if abs(rel_x - 1067) <= 34:
        return {None: 211 + dx, Event.TRIAL: 497 + dx, Event.WEEKEND: 783 + dx}
    if abs(rel_x - 925) <= 34:
        return {None: 355 + dx, Event.TRIAL: 640 + dx}
    return {}


def read_hub(rows, frame=None):
    rows, dx, dy_mid, _ = _hub_context(rows, frame)
    arena = rows.unique((850 + dx, 355 + dy_mid, 1160 + dx, 476 + dy_mid), {"对决", "擂台"}, .90)
    if not arena or not (centers := columns(arena.x, dx)):
        return None
    x = centers[None]
    strip = (30 + dx, 355 + dy_mid, 1250 + dx, 492 + dy_mid)
    worlds = [w for w in rows.region(strip, 0) if w.text == "世界系列赛"]
    if worlds:
        world = only(worlds)
        if (not world or world.score < .90 or abs(world.x - x) > 42
                or not 19 <= world.y - arena.y <= 62):
            return None
        left = only(w for w in rows.region((x - 50, arena.y - 18, x + 51, arena.y + 21), .90))
        if (not left or not re.fullmatch(r"[一-鿿A-Za-z0-9·+\-]{2,24}", left.text)
                or left.text.isdigit() or left.text in {"试驾挑战", "周末对决", "对决", "擂台", "世界系列赛"}
                or not 19 <= world.y - left.y <= 55 or abs(left.x - world.x) > 36):
            return None
        # Reject a moving carousel, a mislabeled panel or a cropped four-card screen.
        for w in rows.region((30 + dx, 140 + dy_mid, 1250 + dx, 492 + dy_mid), 0):
            if w.text in {"大师系列赛", "试驾挑战"} and abs(w.x - centers[Event.TRIAL]) > 48:
                return None
            if w.text in {"周末系列赛", "周末对决"} and (
                    Event.WEEKEND not in centers or abs(w.x - centers[Event.WEEKEND]) > 48):
                return None
    else:
        # Older captures sometimes omit the subtitle. Only an already known
        # title can establish the first panel on that layout.
        left = rows.unique((x - 48, 355 + dy_mid, x + 49, 462 + dy_mid), UPPER_TITLES, .90)
    if not left or abs(left.y - arena.y) > 25:
        return None
    # A weak second title can be the first visible edge of a moving card.
    # Weekend rules may reuse the World title, but a trial never does.
    trial_x = centers[Event.TRIAL]
    for word in rows.region(strip, 0):
        if word.text in UPPER_TITLES and (abs(word.x - trial_x) <= 90
                                        or (abs(word.x - x) <= 90 and word is not left)):
            return None
    if any(w.text in {"大师系列赛", "试驾挑战", "周末对决", "周末系列赛", "对决", "擂台"}
           for w in rows.region((x - 94, 140 + dy_mid, x + 95, 492 + dy_mid), 0)):
        return None
    return Hub(left, arena, centers, bool(worlds))


def upper_entry(rows, frame=None):
    """Positive spatial evidence is required even for a familiar title."""
    rows, dx, dy_mid, dy_bot = _hub_context(rows, frame)
    hub = read_hub(rows, frame=frame)
    if not hub:
        return None
    x = hub.centers[Event.TRIAL]
    trial = rows.unique((x - 48, 355 + dy_mid, x + 49, 462 + dy_mid), {Event.TRIAL.value}, .90)
    if not trial or abs(trial.y - hub.left.y) > 25:
        return None
    if hub.world:
        tab_pad = 45 if dx else 0
        if not rows.unique((630 + dx - tab_pad, 605 + dy_bot, 908 + dx + tab_pad, 720 + dy_bot), {"多人", "多人游戏"}, .85):
            return None
        if not rows.unique((x - 48, 433 + dy_mid, x + 49, 483 + dy_mid), {"大师系列赛"}, .90):
            return None
    left = hub.left
    if card_unavailable(rows, left.x, frame=frame):
        return None
    return left
