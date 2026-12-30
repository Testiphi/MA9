"""Read the Multiplayer hub by series and layout, independently of the rotating rule name."""
from __future__ import annotations

from dataclasses import dataclass
import re

from .engine.semantic_catalog import catalog, home_neighbor_count
from .mp_event_pool import Event, TRIAL_SUBTITLES, TRIAL_TITLES, UPPER_TITLES
from .screen_evidence import Evidence, Word, only
from .viewport import ViewportLayout, action_layout, snapshot_canvas

_CLOCK = re.compile(r"(?:(\d{1,2})天(\d{1,2})小时|(\d{1,2})小时(\d{1,2})分(?:钟)?)")


def selected_tab_fractions(frame):
    """White MP tab and neighboring club tab, measured on this capture's control pixels."""
    import cv2
    from .viewport import try_to_height_720p
    from .vision import control_pixels

    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return 0., 1.

    def fraction(area):
        x, y, w, h = layout.roi_xywh_to_canvas(area, "center", v_anchor="bottom")
        patch = control_pixels(canvas, canvas[y:y+h, x:x+w])
        if not patch.size:
            return None
        return cv2.countNonZero(cv2.inRange(patch, (220, 220, 220), (255, 255, 255))) / (w*h)

    tab, club = fraction((690, 630, 120, 55)), fraction((875, 630, 135, 55))
    return (tab, club) if tab is not None and club is not None else (0., 1.)


def _hub_sweep(frame):
    """Identify the painted MP tab and purple end-card animation before OCR."""
    from .currency_guard import is_forbidden_purchase_visual
    from .mp_closed import _gold_button, _pulsing_closed_badge
    layout = action_layout(frame)
    if not layout:
        return None
    # Keep this cheap outside the hub. No price, text or control is edited.
    dx = round(layout.x_to_canvas(0, "center"))
    band = frame[-118:-109,694+dx:835+dx,:3]
    if not band.size:
        return None
    b,g,r = band.transpose(2,0,1)
    if ((r>220) & (g<108) & (b<172)).mean() < .32:
        return None
    tab, club = selected_tab_fractions(frame)
    point = layout.point_to_canvas((925,527), "center", v_anchor="center")
    if club >= .68 or is_forbidden_purchase_visual(frame):
        return None
    if tab <= .28:
        # The selected tab can fade through cream before becoming white.
        # Discard this frame only. Never count it as a selected tab or use
        # its colours to reinterpret a currency glyph or authorize a tap.
        b, g, r = frame[-90:-35,690+dx:810+dx,:3].transpose(2,0,1)
        pale = (r >= 248) & (g >= 235) & (b >= 190) & (b < 220)
        if club <= .35 and pale.mean() >= .80 and _pulsing_closed_badge(frame,point):
            return True
        return None
    if _pulsing_closed_badge(frame,point,require_glint=True):
        return True
    if not _pulsing_closed_badge(frame,point):
        return None
    # Midway through its bob, the trial crest rasterizes a star as a yen
    # sign. Wait for a different phase before reading the whole screen.
    # Neither a price read nor a tap is ever cleared by these pixels.
    from .screen_risk import trial_star_tops
    if trial_star_tops(frame, 640+dx, layout.extra_height // 2) == (6, 6):
        return True
    return bool(tab < .88 or club > .35 or not _gold_button(frame,point))


def settled_hub_capture(frame, capture, wait):
    """Wait out the timed sweep. No frame from here authorizes any input.

    Read the next whole frame through the normal OCR and currency guards.
    A different page or visible purchase panel interrupts the wait immediately.
    """
    from time import monotonic
    from .vision import stable_control
    if _hub_sweep(frame) is not True:
        return frame
    # The tab reflection, rank stars and reward button animate independently.
    # Sample at different intervals and bound slow captures as well as retries.
    deadline = monotonic() + 4.0
    ready = None
    for i in range(24):
        if monotonic() >= deadline:
            return None
        wait((.11, .15, .12, .17)[i % 4])
        fresh = capture()
        sweep = _hub_sweep(fresh)
        if sweep is None:
            return fresh
        if monotonic() >= deadline:
            return None
        if sweep:
            ready = None
            continue
        if ready is not None and fresh.shape == ready.shape:
            layout = action_layout(fresh)
            dx, dy = layout.point_to_canvas((0, 0), "center", "center")
            regions = ((layout.canvas_height-118, 690+dx, 147, 85), (501+dy, 797+dx, 256, 52))
            if all(stable_control((ready,fresh),rect) for rect in regions):
                return fresh
        ready = snapshot_canvas(fresh)
    return None


def _countdown(words):
    def valid(text):
        match = _CLOCK.fullmatch(text)
        if not match:
            return False
        days, hours, h, m = map(int, (v or 0 for v in match.groups()))
        return hours < 24 and m < 60 and days + hours + h + m > 0
    return only(t for t, _, _ in words if valid(t))


COUNTDOWN_RECHECK_SECONDS = 12


def adjacent_countdown(before: str, after: str, elapsed: float) -> bool:
    """A single elapsed display unit is a reason to recheck, never a stable pair."""
    if (not isinstance(before, str) or not isinstance(after, str)
            or not 0 <= elapsed <= COUNTDOWN_RECHECK_SECONDS):
        return False
    old, new = _CLOCK.fullmatch(before), _CLOCK.fullmatch(after)
    if not old or not new or (old[1] is None) != (new[1] is None):
        return False

    def units(match):
        if match[1] is not None:
            days, hours = int(match[1]), int(match[2])
            return days * 24 + hours if days and hours < 24 else 0
        hours, minutes = int(match[3]), int(match[4])
        return hours * 60 + minutes if hours < 24 and minutes < 60 else 0

    return units(old) - 1 == units(new) > 0


def hub_canvas(frame, rows):
    """Project source pixels and absolute OCR boxes together, preserving every risk label."""
    from dataclasses import replace
    from .screen_evidence import center
    from .viewport import try_to_height_720p

    canvas, layout = try_to_height_720p(frame)
    if canvas is None or canvas.shape == frame.shape:
        return frame, rows
    sx, sy = layout.raw_per_canvas_pixel
    if isinstance(rows, Evidence):
        words = tuple(replace(w, x=w.x/sx, y=w.y/sy, width=w.width/sx, height=w.height/sy)
                      for w in rows.words)
        return canvas, Evidence(words, rows.all_text)
    projected = []
    for row in rows:
        if isinstance(row, dict) and center(row.get("box"), max_width=layout.raw_width, max_height=layout.raw_height):
            x, y, w, h = row["box"]
            row = dict(row, box=[x/sx, y/sy, w/sx, h/sy])
        projected.append(row)
    return canvas, projected


def _hub_context(rows, frame=None) -> tuple[Evidence, int, int, int]:
    """Return ``(evidence, dx_center, dy_center, dy_bottom)`` for 16:9, 20:9, and 16:10/3:2."""
    if frame is not None and getattr(frame, "ndim", 0) == 3:
        frame, rows = hub_canvas(frame, rows)
        layout = action_layout(frame) or ViewportLayout.from_frame(frame)
        ev = rows if isinstance(rows, Evidence) else Evidence.for_frame(rows, frame)
        dx = int(layout.x_to_canvas(0, "center"))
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

    rules = catalog()
    dy_bot, hints = 0, rules.tab_hints
    tall_tabs = [w.y for w in ev.words if w.text in hints and w.score >= 0.85 and w.y >= 705]
    if tall_tabs:
        mp_tabs = [w.y for w in ev.words if w.text in rules.tabs[0] and w.score >= 0.85 and w.y >= 705]
        anchor_y = min(mp_tabs) if mp_tabs else min(tall_tabs)
        dy_bot = max(0, min(300, int(round(anchor_y - 655))))

    dx = 0
    wide_arenas = [w.x for w in ev.words if w.text in rules.arena_titles and w.score >= 0.90 and w.x > 1101]
    if wide_arenas and any(w.x > 1280 for w in ev.words):
        # 4-card ultrawide arena sits at 1067 + dx; 3-card ultrawide arena only exceeds 1101 when dx > 176
        dx = max(0, wide_arenas[0] - 1067)

    return ev, dx, dy_bot // 2, dy_bot


def card_unavailable(rows, x, frame=None):
    """Only veto the covered panel. Its neighbor can have a live countdown."""
    rules = catalog()
    ev, _, dy_mid, _ = _hub_context(rows, frame)
    return any(rules.card_unavailable(w.text)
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


def _world_and_arena(rows, arena, dx, dy_mid, dy_bot):
    """Two cards only. Never infer the absent series from a partial three/four-card read."""
    rules = catalog()
    x, right = 497 + dx, 783 + dx
    if (abs(arena.x - right) > 24 or abs(arena.y - (413 + dy_mid)) > 18
            or not rows.unique((615 + dx, 605 + dy_bot, 948 + dx, 720 + dy_bot),
                               rules.tabs[0], .85)):
        return None
    body = tuple(rows.region((dx, 63 + dy_mid, 1280 + dx, 568 + dy_mid), 0))
    if any(rules.card_unavailable(w.text) or any(s in w.text for s in
           (*rules.trial_labels, "周末", "未开放", "资格赛")) for w in body):
        return None
    world = only(w for w in body if w.text in rules.upper_subtitles)
    zone = only(w for w in body if w.text.startswith("赛区"))
    left = only(w for w in body if abs(w.x - x) <= 55 and abs(w.y - arena.y) <= 19)
    if (not left or left.text not in rules.upper_titles or not world or not zone
            or zone.text not in {"赛区IV", "赛区V"} or min(left.score, world.score, zone.score) < .90
            or not 21 <= world.y - left.y <= 55 or not 21 <= zone.y - arena.y <= 55
            or abs(world.y - zone.y) > 16 or abs(left.x - x) > 24 or abs(world.x - left.x) > 20
            or abs(zone.x - arena.x) > 20 or abs(arena.x - left.x - 286) > 24):
        return None
    if any(w not in (world, left, arena, zone) and
           ("系列赛" in w.text or w.text in (*rules.upper_titles, *rules.arena_titles)) for w in body):
        return None
    clocks = sorted((w for w in body if _CLOCK.fullmatch(w.text)), key=lambda w: w.x)
    if len(clocks) != 2 or abs(clocks[0].y - clocks[1].y) > 8:
        return None
    for word, card in zip(clocks, (left, arena)):
        if (word.score < .90 or not _countdown([(word.text, *word.point)])
                or abs(word.x - card.x) > 24 or abs(word.y - 91 - dy_mid) > 15):
            return None
    return Hub(left, arena, {None: x}, True)


def read_hub(rows, frame=None):
    rules = catalog()
    rows, dx, dy_mid, dy_bot = _hub_context(rows, frame)
    arena_r = 1240 + dx if dx > 0 else 1160 + dx
    arena = rows.unique((735 + dx, 355 + dy_mid, arena_r, 476 + dy_mid), rules.arena_titles, .90)
    if arena and "赛事结束" in rows.all_text and any(
            w.text in {"赛事结束", "奖励已就绪", "领取"} for w in rows.region(
                (arena.x-110, 64+dy_mid, arena.x+111, 564+dy_mid), 0)):
        return None
    if arena and arena.x < 850 + dx:
        return _world_and_arena(rows, arena, dx, dy_mid, dy_bot)
    if not arena:
        return None
    strip = (30 + dx if dx == 0 else 60, 355 + dy_mid, arena.x + 120 if dx > 0 else 1250 + dx, 492 + dy_mid)
    worlds = [w for w in rows.region(strip, 0) if w.text in rules.upper_subtitles]
    centers = columns(arena.x, dx)
    if not centers and dx > 0 and len(worlds) == 1:
        step = (arena.x - worlds[0].x) / 3.0
        if 260 <= step <= 355 and abs(worlds[0].x - (211 + dx)) <= 70:
            wx = round(worlds[0].x)
            centers = {None: wx, Event.TRIAL: round(wx + step), Event.WEEKEND: round(wx + 2 * step)}
        else:
            step2 = (arena.x - worlds[0].x) / 2.0
            if 260 <= step2 <= 355 and abs(worlds[0].x - (355 + dx)) <= 70:
                wx = round(worlds[0].x)
                centers = {None: wx, Event.TRIAL: round(wx + step2)}
    if not centers:
        return None
    x = centers[None]
    if worlds:
        world = only(worlds)
        if (not world or world.score < .90 or abs(world.x - x) > 42
                or not 19 <= world.y - arena.y <= 62):
            return None
        left = only(w for w in rows.region((x - 50, arena.y - 18, x + 51, arena.y + 21), .90))
        if (not left or not re.fullmatch(r"[一-鿿A-Za-z0-9·+\-]{2,24}", left.text)
                or left.text.isdigit() or left.text in rules.upper_subtitles
                or left.text in (*rules.trial_titles, rules.weekend_titles[0], *rules.arena_titles)
                or not 19 <= world.y - left.y <= 55 or abs(left.x - world.x) > 36):
            return None
        # Reject a moving carousel, a mislabeled panel or a cropped four-card screen.
        body_l = 60 if dx > 0 else 30 + dx
        body_r = arena.x + 120 if dx > 0 else 1250 + dx
        for w in rows.region((body_l, 140 + dy_mid, body_r, 492 + dy_mid), 0):
            if w.text in rules.trial_labels and abs(w.x - centers[Event.TRIAL]) > 48:
                return None
            if w.text in rules.weekend_titles and (
                    Event.WEEKEND not in centers or abs(w.x - centers[Event.WEEKEND]) > 48):
                return None
    else:
        # Without a subtitle only a registered title can establish the first panel.
        left = rows.unique((x - 48, 355 + dy_mid, x + 49, 462 + dy_mid), rules.upper_titles, .90)
    if not left or abs(left.y - arena.y) > 25:
        return None
    # A weak second title can be the first visible edge of a moving card.
    # Weekend rules may reuse the World title, but a trial never does.
    trial_x = centers[Event.TRIAL]
    for word in rows.region(strip, 0):
        if word.text in rules.upper_titles and (abs(word.x - trial_x) <= 90
                                        or (abs(word.x - x) <= 90 and word is not left)):
            return None
    if any(w.text in {*rules.trial_labels, *rules.weekend_titles, *rules.arena_titles}
           for w in rows.region((x - 94, 140 + dy_mid, x + 95, 492 + dy_mid), 0)):
        return None
    return Hub(left, arena, centers, bool(worlds))


def world_with_closed_neighbor(rows, frame):
    """Prove the world column even if the adjacent panel is an ended reward."""
    rules = catalog()
    if frame is None or isinstance(rows, Evidence):
        return None
    from .mp_closed import ended_right_card
    if ended_right_card(frame, rows, allow_pulse=True) != 2:
        return None
    ev, dx, dy, _ = _hub_context(rows, frame)
    body = tuple(ev.region((dx, 63+dy, 1280+dx, 568+dy), 0))
    if any(any(tag in w.text for tag in (*rules.trial_labels, "周末", "资格赛", "尚未开放")) for w in body):
        return None
    left = only(w for w in body if w.text in rules.upper_titles)
    world = only(w for w in body if w.text in rules.upper_subtitles)
    if (not left or not world or abs(left.x-497-dx)>22 or abs(left.x-world.x)>20
            or not 21 <= world.y-left.y <= 55 or card_unavailable(ev,left.x,frame=frame)):
        return None
    return left


def active_pair_before_reward(rows, frame):
    """The right reward hides its title. Prove both live columns independently."""
    if frame is None or isinstance(rows, Evidence):
        return None
    from .mp_closed import ended_right_card
    if ended_right_card(frame, rows, allow_pulse=True) != 3:
        return None
    return _active_pair_labels(rows, frame)


def _active_pair_labels(rows, frame):
    """Only the two series labels. Entry also requires a verified selected tab."""
    rules = catalog()
    ev, dx, dy, _ = _hub_context(rows, frame)
    body = tuple(ev.region((dx, 63+dy, 1280+dx, 568+dy), 0))
    if any(any(tag in w.text for tag in ("周末", "资格赛", "尚未开放", *rules.arena_titles)) for w in body):
        return None
    def named(names):
        return only(w for w in body if w.text in names)
    left, world = named(rules.upper_titles), named(rules.upper_subtitles)
    trial = only(w for w in body if w.text in rules.trial_titles and left and abs(w.y-left.y) <= 17)
    master = only(w for w in body if w.text in rules.trial_subtitles and world and abs(w.y-world.y) <= 15)
    clock = only(w for w in body if abs(w.x-640-dx) < 55 and 65+dy <= w.y <= 130+dy
                 and _CLOCK.fullmatch(w.text))
    if (not clock or clock.score < .90 or not _countdown([(clock.text,*clock.point)])
            or not all(w and w.score >= .90 for w in (left, world, trial, master))):
        return None
    for x, title, subtitle in ((355, left, world), (640, trial, master)):
        if (abs(title.x-x-dx)>22 or abs(title.x-subtitle.x)>20 or not 21 <= subtitle.y-title.y <= 55
                or card_unavailable(ev,title.x,frame=frame)):
            return None
    if abs(left.y-trial.y)>17 or abs(world.y-master.y)>15:
        return None
    return left, trial, master, clock


def reward_neighbor_pending(words, frame):
    """A pulse is a reason to wait, never evidence for an entry."""
    rules = catalog()
    from .screen_risk import PRICE_OR_CONFIRMATION, risk_words, store_grid
    if frame is None or not action_layout(frame):
        return False
    rows, dx, dy, _ = _hub_context(words, frame)
    text = rows.all_text
    if ("赛事结束" not in text or "奖励已就绪" not in text or not any(t in text for t in rules.upper_subtitles)
            or any(t in text for t in rules.arena_titles) or text.count("领取") > 1
            or PRICE_OR_CONFIRMATION.search(text) or risk_words(words) or store_grid(words,frame=frame)):
        return False
    world = rows.unique((310+dx,430+dy,548+dx,480+dy), rules.upper_subtitles, .92)
    return bool(world and any(abs(world.x-dx-x) < 19 for x in (355,497)))


def stable_neighbor_entry(frame, words, read, locate, same):
    """Require consecutive clear reads of one identity, restarting on a missing label."""
    prior = seed = None
    for i in range(10):
        if i:
            observed = read()
            if not observed:
                return None
            frame, words = observed
        if not reward_neighbor_pending(words, frame):
            return None
        current = locate(words, frame=frame)
        if current is not None:
            if seed is not None and not same(seed, current):
                return None
            if prior is not None and same(prior, current):
                return current
            seed = current
        prior = current
    return None


def upper_entry(rows, frame=None):
    """Positive spatial evidence is required even for a familiar title."""
    rules = catalog()
    original = rows
    rows, dx, dy_mid, dy_bot = _hub_context(rows, frame)
    hub = read_hub(rows, frame=frame)
    if not hub:
        if "赛事结束" not in rows.all_text:
            return None
        pair = active_pair_before_reward(original, frame)
        return pair[0] if pair else world_with_closed_neighbor(original, frame)
    if Event.TRIAL not in hub.centers:
        return hub.left if not card_unavailable(rows, hub.left.x, frame=frame) else None
    x = hub.centers[Event.TRIAL]
    trial = rows.unique((x - 48, hub.left.y - 25, x + 49, hub.left.y + 26), rules.trial_titles, .90)
    trial_closed = False
    if not trial and frame is not None:
        from .mp_closed import closed_cards
        trial_closed = Event.TRIAL in closed_cards(original, frame=frame)
    if not trial_closed and (not trial or abs(trial.y - hub.left.y) > 25):
        return None
    if hub.world:
        tab_pad = 45 if dx else 0
        if not rows.unique((630 + dx - tab_pad, 605 + dy_bot, 908 + dx + tab_pad, 720 + dy_bot), rules.tabs[0], .85):
            return None
        if not trial_closed and not rows.unique((x - 48, trial.y + 19, x + 49, trial.y + 56), rules.trial_subtitles, .90):
            return None
    left = hub.left
    return None if card_unavailable(rows, left.x, frame=frame) else left
