"""Check the actual swipe lane and dialog geometry. A swipe never grants a tap."""
from dataclasses import dataclass, field, replace
from pathlib import Path

import cv2
import numpy as np

from ..viewport import action_layout, capture_overlay, layout_of_frame
from .chart import Fail, Go, Press, Wait
from .evidence import Risk
from .gateway import Effect
from .recovery import Fault
from .canvas_gestures import (
    correction, gallery_purchase_button, horizontal_drag, horizontal_shift, settled_frame, swipe_canvas, swipe_veto,
)

CARD_WAIT = .55


def hunt_key(title, obs, *, gallery):
    """Use the verified model and heading, independent of the carousel's screen position."""
    from ..daily_event_screen import event_heading_bounds, text_in, vehicle_key

    model = vehicle_key(title)
    if not model or getattr(obs, "frame", None) is None:
        return model
    heading = text_in(obs.rows, event_heading_bounds(layout_of_frame(obs.frame), gallery))
    for variant in ("史诗寻车", "通行证寻车", "传奇寻车"):
        if variant in heading:
            return f"{variant}:{model}"
    return model


@dataclass
class GalleryRecovery:
    poster: bool = False
    poster_moves: int = 0
    stalls: int = 0
    exits: int = 0
    leaving: bool = False
    visit: int = -1

    def reset(self, memo):
        self.poster = self.leaving = False
        self.poster_moves = self.stalls = memo.gallery_sweeps = 0
        memo.reset_approach()
        port = memo.port
        if isinstance(sweep := getattr(port, "_sweep", None), GallerySweep):
            sweep.reset()
            if isinstance(tiles := getattr(port, "_inspected_tiles", None), list):
                tiles.clear()
            port.last_error_facts = {}

    def escape(self, run, seen):
        from .menu_evidence import button_risk

        if self.leaving:
            return Wait("leaving_gallery") if run.watched < 6 else Fail(Fault.HOST, "gallery_uncertain")
        layout = action_layout(seen.obs.frame)
        if (self.exits >= 2 or not layout or not _fresh_gallery(seen) or gallery_blocked(seen)
                or not can_scroll_gallery(seen) or seen.risk.level > Risk.OFFER):
            return Fail(Fault.HOST, "gallery_uncertain")
        for name in ("返回", "主页"):
            ctrl = seen.read.controls.get(name)
            if not ctrl or ctrl.label not in (name, "<"):
                continue
            x, y = ctrl.point
            if (layout.active_left + layout.safe_inset_left <= x < layout.active_right - layout.safe_inset_right
                    and 0 <= y < layout.y_to_canvas(80, "top")
                    and not button_risk(seen.obs, ctrl.point, size=ctrl.size, label=ctrl.label)):
                def dispatched(_facts, _sent):
                    self.exits += 1
                    self.leaving = True
                return Press(name, Effect.BACK, on_dispatch=dispatched)
        return Fail(Fault.HOST, "gallery_uncertain")


def hub_home(run, now):
    memo = getattr(run, "memo", None)
    recovery = getattr(memo, "recovery", None)
    if recovery is not None and getattr(now, "page", None) == "home":
        recovery.reset(memo)
    return Go("approach")


def gallery_approach(state, targets):
    """A return from a sweep must retain its cursor. A relocated hub must not."""
    def guard(handler):
        def handle(run, now):
            memo = getattr(run, "memo", None)
            recovery = getattr(memo, "recovery", None)
            if recovery is None:
                return handler(run, now)
            visits = getattr(run, "state_visits", 0)
            page = getattr(now, "page", None)
            facts = getattr(now, "facts", None) or {}
            # A new round can start in the same verified garage. Only relocation invalidates it.
            relocated = recovery.visit not in (-1, visits) and (
                getattr(memo, "hub_seen", False) or getattr(memo, "garage_request_input", None) is not None)
            if page == "home" or relocated:
                recovery.reset(memo)
            recovery.visit = visits
            if page == "daily_gallery" and not facts.get("guide"):
                if now.risk.level > Risk.OFFER:
                    return Fail(Fault.HOST, "gallery_risk")
                target = targets.intersection(now.read.controls)
                if target:
                    recovery.stalls = 0
                    port = memo.port
                    sweep = getattr(port, "_sweep", None)
                    if isinstance(sweep, GallerySweep) and getattr(port, "host", None):
                        sweep.observe(port.host, now, port if hasattr(port, "cup_grade") else None)
                escape = recovery.leaving or not target and (recovery.stalls >= 3 or recovery.poster_moves >= 16)
                poster = now.risk.level == Risk.OFFER and not target
                if (escape or poster) and (getattr(run, "launched", False) or getattr(run, "permit", None)):
                    return Wait("nav_start_pending")
                if escape:
                    return recovery.escape(run, now)
                if poster:
                    if "blue_tokens" in facts or "coins" in facts:
                        run.purse.read(facts)
                    recovery.poster = True
                    return Go("gallery_seek")
                recovery.poster_moves = 0
            return handler(run, now)
        return handle
    return replace(state, on={k: guard(fn) for k, fn in state.on.items()})


def gallery_search(search, targets):
    """Recheck a poster independently and bypass every card-preview path, including rotations."""
    def seek(run):
        memo = getattr(run, "memo", None)
        recovery = getattr(memo, "recovery", None)
        if recovery is None:
            return search(run)
        port = getattr(memo, "port", None)
        sweep = getattr(port, "_sweep", None)
        if not recovery.poster or not isinstance(sweep, GallerySweep):
            recovery.poster = False
            decision = search(run)
            if (isinstance(sweep, GallerySweep) and sweep.blocked == "gallery_uncertain"
                    and (getattr(port, "last_error_facts", None) or {}).get("phase") == "gallery_uncertain"):
                recovery.stalls += 1
                return Go("approach")
            recovery.stalls = 0
            return decision
        recovery.poster = False
        recovery.poster_moves += 1
        host = port.host
        seen = host.gateway.look(force_full=True, force_ocr=True)
        if not _fresh_gallery(seen) or targets.intersection(seen.read.controls):
            return Go("approach")
        if seen.risk.level > Risk.OFFER or gallery_blocked(seen) or not can_scroll_gallery(seen):
            return Fail(Fault.HOST, "gallery_risk")
        facts = getattr(seen, "facts", None) or {}
        if "blue_tokens" in facts or "coins" in facts:
            host.gateway.purse.read(facts)
        sweep.observe(host, seen, port if hasattr(port, "cup_grade") else None)
        if not sweep.edges and not sweep.directed:
            sweep.direction = 1
        sweep.pending_art = None
        moved = sweep.scroll(host, seen, 480, poster=True)
        if sweep.blocked and sweep.blocked != "gallery_uncertain":
            return Fail(Fault.HOST, sweep.blocked)
        recovery.stalls = 0 if moved else recovery.stalls + 1
        return Go("approach")
    return seek


def _kind(text):
    from ..daily_event_screen import GRADES
    for grade in GRADES:
        if grade+"级杯" in text:
            return grade
    if "金币争夺战" in text or "金币赛" in text:
        return "credits"
    if "热带天堂" in text:
        return "tropical"
    if "促销" in text or "限时特惠" in text:
        return "poster"
    if "战利品" in text:
        return "loot"
    if "寻车" in text:
        return "hunt"
    if any(t in text for t in ("条件赛", "独家赛事", "试驾赛事", "惊艳亮相")):
        return "condition"


@dataclass
class GalleryOrder:
    """Session-local strip coordinates. Unconnected views never imply an order."""
    positions: dict = field(default_factory=dict)
    artwork: list = field(default_factory=list)

    def marks(self, seen):
        from ..daily_event_screen import event_heading_bounds, timed_centers
        obs, frame = seen.obs, seen.obs.frame
        layout = layout_of_frame(frame)
        for name in ("战利品卡片", "战利品入口"):
            if ctrl := seen.read.controls.get(name):
                yield "loot", ctrl.point[0]
        left, right = layout.active_left, layout.active_right
        footer = layout.y_to_canvas(620, "bottom")
        if entry := obs.evidence.unique((left, footer, right, layout.canvas_height), {"进入"}):
            title = event_heading_bounds(layout, True)
            if key := _kind("".join(w.text for w in obs.evidence.region(title))):
                yield key, entry.point[0]
        band = left, layout.y_to_canvas(510, "bottom"), right, footer
        for word in obs.evidence.region(band):
            if key := _kind(word.text):
                yield key, word.x
        # Overlapping unselected artwork links views even when only the poster has a name.
        y = round(layout.y_to_canvas(575, "bottom"))
        for x in timed_centers(frame):
            tile = cv2.resize(frame[y-30:y+30, x-48:x+48], (16, 10), interpolation=cv2.INTER_AREA)
            if tile.std(axis=(0, 1)).max() < 12:
                continue
            hits = [i for i, old in enumerate(self.artwork) if cv2.absdiff(old, tile).mean() < 9]
            if not hits and len(self.artwork) < 48:
                hits.append(len(self.artwork))
                self.artwork.append(tile)
            if len(hits) == 1:
                yield hits[0], x

    def locate(self, seen, origin, targets):
        marks = {}
        for key, x in self.marks(seen):
            marks.setdefault(key, []).append(x)
        unique = {k: xs[0] for k, xs in marks.items() if max(xs)-min(xs) < 48}
        votes = [(group, pos-unique[k]) for k, (group, pos) in self.positions.items() if k in unique]
        if votes:
            group, offset = votes[0]
            if any(g != group or abs(x-offset) > 70 for g, x in votes):
                self.positions.clear()  # Conflicting artwork or a reordered event list.
                origin = None
            else:
                origin = group, offset
        group, offset = origin or (object(), 0)
        self.positions.update({k: (group, offset+x) for k, x in unique.items()})
        width = seen.obs.frame.shape[1]
        if marks.keys() & set(targets):
            return (group, offset), 0

        def nearest(keys):
            xs = [pos-offset for k, (g, pos) in self.positions.items() if g is group and k in keys]
            if xs:
                x = min(xs, key=lambda x: abs(x-width/2))
                return -1 if x < 0 else 1 if x > width else 0

        hint = nearest(targets)
        if hint is not None:
            return (group, offset), hint
        left = {"loot", "condition"}
        right = {"D", "C", "B", "A", "S", "cups", "credits", "tropical", "hunt"}
        neighbours = left if left.intersection(targets) else right
        hint = nearest(neighbours)
        if not hint:
            visible = set(marks) | {_kind(seen.obs.text)}
            if seen.facts.get("cup_cards"):
                visible.add("cups")
            if "poster" in visible and min(marks.get("poster", [0])) < width/2:
                hint = 1
            elif neighbours is left and visible & right:
                hint = -1
            elif neighbours is right and visible & left:
                hint = 1
        return (group, offset), hint or 0


def gallery_blocked(seen):
    from . import menu_evidence
    return (menu_evidence.navigation_blocked(seen)
            or gallery_purchase_button(seen.obs, layout_of_frame(seen.obs.frame)))


def _fresh_gallery(seen):
    facts = getattr(seen, "facts", None)
    return (getattr(seen, "page", None) == "daily_gallery" and facts is not None and not facts.get("guide")
            and getattr(seen, "complete", False)
            and not seen.obs.ocr_reused and seen.obs.reused_from is None and not seen.read.provisional)


def gallery_failure(seen, sweep):
    if gallery_blocked(seen):
        return "gallery_risk"
    if not _fresh_gallery(seen):
        return "gallery_search_unconfirmed"
    return None if sweep.confirm_preview(seen) else "gallery_input_unconfirmed"


def _preview_art(frame):
    # Retain both the left title and the right prizes when sibling cups share art.
    h, w = frame.shape[:2]
    def band(top, bottom, rows):
        crop = frame[round(top*h):round(bottom*h), w//18:w-w//18]
        return cv2.resize(crop, (96, rows), interpolation=cv2.INTER_AREA)
    return np.vstack((band(.20, .56, 28), band(.90, .97, 5)))


def can_scroll_gallery(seen, read_line=None) -> bool:
    """A long drag on a known gallery does not select or buy a card."""
    return (seen.page == "daily_gallery" and not seen.facts.get("guide")
            and swipe_veto(seen) is None)


def _gallery_strip(frame: np.ndarray) -> np.ndarray | None:
    if frame is None or not hasattr(frame, "shape") or frame.ndim != 3:
        return None
    layout = layout_of_frame(frame)
    x0, y0, x1, y1 = layout.bounds_ltrb_to_canvas((100, 532, 1180, 619), "stretch", v_anchor="bottom")
    patch = frame[max(0, y0):min(frame.shape[0], y1), max(0, x0):min(frame.shape[1], x1)]
    return patch.copy() if patch.size else None


def _same_cards(before, after):
    """Confirm a wall through animated highlights only with stationary, textured card faces."""
    from ..daily_event_screen import timed_centers
    xs, ys = sorted(timed_centers(before)), sorted(timed_centers(after))
    if len(xs) < 2 or len(xs) != len(ys):
        return False
    y = round(layout_of_frame(before).y_to_canvas(575, "bottom"))
    for a, b in zip(xs, ys):
        if abs(a-b) > 3 or min(a, b) < 48 or max(a, b)+48 > before.shape[1]:
            return False
        old, new = before[y-30:y+30, a-48:a+48], after[y-30:y+30, b-48:b+48]
        if old.std(axis=(0, 1)).max() < 12 or cv2.absdiff(old, new).mean() >= 9:
            return False
    return True


def _risk_band(seen) -> str:
    """Coarse placement of matched cues only. No text, amounts, or coordinates leave the device."""
    frame = seen.obs.frame
    if frame is None or not hasattr(frame, "shape") or not seen.risk.words:
        return "unlocated"
    layout = layout_of_frame(frame)
    bands = set()
    for row in seen.obs.rows:
        box = row.get("box") or ()
        if len(box) != 4 or not any(word and word in str(row.get("text", "")) for word in seen.risk.words):
            continue
        y = box[1] + box[3] / 2
        limits = ((layout.y_to_canvas(140, "top"), "header"), (layout.y_to_canvas(455, "bottom"), "description"),
                  (layout.y_to_canvas(525, "bottom"), "tile_timer"))
        bands.add(next((name for end, name in limits if y < end), "tile_body"))
    return next(iter(bands)) if len(bands) == 1 else ("multiple" if bands else "unlocated")


@dataclass
class GallerySweep:
    direction: int = -1
    edges: int = 0
    blocked: str = ""
    complete: bool = False
    unconfirmed: bool = False
    pending_art: np.ndarray | None = None
    preview_slots: list[tuple[int | None, str]] = field(default_factory=list)
    cup_slots: bool = False
    targets: tuple = ("loot",)
    origin: tuple | None = None
    directed: bool = False
    observed_seq: int = -1
    cup_search: bool = False
    cup_directory: Path | None = None
    cups_seen: bool = False
    hunt_search: bool = False
    hunt_slots: list[tuple[object, int]] = field(default_factory=list)

    def can_preview(self, x, name=""):
        if self.hunt_search and self.origin:
            group, offset = self.origin
            if any(g is group and abs(pos - (offset + x)) <= 60 for g, pos in self.hunt_slots):
                return False
        return (self.hunt_search or len(self.preview_slots) < 2) and all(
            old is not None and abs(x-old) > 60 and (not name or name != key) for old, key in self.preview_slots)

    def observe(self, host, seen, port=None):
        if self.observed_seq == seen.obs.seq or not _fresh_gallery(seen) or not action_layout(seen.obs.frame):
            return
        self.observed_seq = seen.obs.seq
        if port is not None:
            if port.cups_rotation:
                self.targets = tuple(g for g in port.cups_rotation.target_grades if port.cups_rotation.accepts(g))
            else:
                self.targets = (port.cup_grade or ("condition" if port.condition_rotation else "hunt"),)
        owner = getattr(host, "context", None)
        space = getattr(owner, "__dict__", None)
        if space is None:
            space = vars(host)
        order = space.setdefault("_gallery_order", GalleryOrder())
        self.origin, hint = order.locate(seen, self.origin, self.targets)
        if hint and not self.directed and not self.edges:
            self.direction = hint
            self.directed = True

    def reset(self):
        self.origin, self.directed, self.observed_seq = None, False, -1
        self.edges, self.complete, self.unconfirmed = 0, False, False
        self.pending_art = None
        self.preview_slots.clear()
        self.hunt_slots.clear()
        self.cup_slots = self.cups_seen = False
        if self.cup_search or self.hunt_search:
            self.direction = 1
        self.blocked = ""

    def _fast_cups(self, seen):
        if not self.cup_search or self.direction != 1 or self.edges or self.cups_seen or self.cup_slots:
            return False
        from ..daily_event_screen import GRADES, gallery_cards

        self.cups_seen = (_kind(seen.obs.text) in tuple(GRADES)
                          or bool(self.cup_directory and any(
                              gallery_cards(seen.obs.frame, self.cup_directory, grade) for grade in GRADES)))
        return not self.cups_seen

    def _unsettled(self):
        # Permit a new observation, but never certify absence on this sweep.
        self.origin = None
        self.unconfirmed = True
        return True

    def _advance(self, shift):
        if self.origin is not None:
            group, offset = self.origin
            self.origin = (group, offset + shift) if shift is not None else None

    def _reject(self, reason):
        self.unconfirmed, self.blocked = True, reason
        return False

    def confirm_hub_return(self, seen):
        # Opening a hub proves the tap took effect. Back can restore the very same poster.
        if self.pending_art is not None and _fresh_gallery(seen) and not gallery_blocked(seen):
            self.pending_art = None

    def can_scan_cups(self, port, seen) -> bool:
        return (not self.cup_slots and self.pending_art is None and getattr(port, "cups_rotation", None) is not None
                and getattr(port, "_ev_dir", None) is not None and _fresh_gallery(seen)
                and getattr(port.host.observer, "last_roi_mode", None) == "full" and can_scroll_gallery(seen)
                and not gallery_blocked(seen))

    def scan_cups(self, port, seen):
        """Use the chart's current full read only for movement. Recheck all taps in the host."""
        def candidate(view):
            return (view.facts.get("gallery_claim") or port._match_gallery_entry(view.obs) is not None
                    or port.cups_rotation.preview_tile(view.obs.frame, port._ev_dir, port._inspected_tiles,
                                                       allow_slots=False, rows=list(view.obs.rows)) is not None)

        def stop_at(check):
            return check is not seen and _fresh_gallery(check) and candidate(check)

        if (not getattr(port, "_ev_dir", None) or not getattr(port, "cups_rotation", None)
                or self.cup_slots or self.pending_art is not None):
            return port.seek_gallery()
        host = port.host
        if host.observer.last_roi_mode != "full":
            seen = host.gateway.look(force_full=True)
            host.gateway.purse.read(seen.facts)
        if not self.can_scan_cups(port, seen) or seen.obs.seq != host.observer.seq or candidate(seen):
            return port.seek_gallery()
        port.last_error_facts = {}
        self.observe(host, seen, port)
        edges = self.edges
        moved = self.scroll(host, seen, 520, stop_at=stop_at)
        if moved and edges == 0 and self.edges == 1:
            # Reverse at the first boundary, but never drag from the pre-swipe observation.
            previous, seen = seen, host.gateway.look(force_full=True)
            if (not self.can_scan_cups(port, seen) or seen.obs.seq != host.observer.seq
                    or seen.obs.seq <= previous.obs.seq or action_layout(seen.obs.frame) != action_layout(previous.obs.frame)
                    or candidate(seen)):
                return True
            host.gateway.purse.read(seen.facts)
            moved = self.scroll(host, seen, 520, stop_at=stop_at)
        if self.blocked:
            port.last_error_facts = dict(phase=self.blocked)
        if self.complete:
            # Missing artwork is not proof of absence. Inspect generic slots on the return pass.
            self.complete, self.edges, self.cup_slots = False, 1, True
            return True
        return moved

    def confirm_preview(self, seen):
        if self.pending_art is None:
            return True
        # A confirmed unchanged slot stays excluded until the strip actually moves.
        previous, self.pending_art = self.pending_art, None
        if (not seen.complete or seen.obs.ocr_reused or seen.read.provisional
                or not self.preview_slots and cv2.absdiff(previous, _preview_art(seen.obs.frame)).mean() < 3.0):
            return self._reject("gallery_input_unconfirmed")
        return True

    def preview(self, port, seen, choice):
        from .menu_evidence import button_risk
        x, _, tile = choice
        if not self.can_preview(x):
            return False
        point = (int(x), round(layout_of_frame(seen.obs.frame).y_to_canvas(575, "bottom")))
        if (seen.page != "daily_gallery" or not seen.complete or seen.obs.ocr_reused
                or gallery_blocked(seen) or button_risk(seen.obs, point, artwork=True)):
            port.last_error_facts = dict(phase="gallery_risk")
            return self._reject("gallery_risk")
        self.preview_slots.append((x, ""))
        self.pending_art = _preview_art(seen.obs.frame)
        ok = bool(port.host.tap(*point))
        port.host.gateway.foreign_input()
        if not ok:
            port.last_error_facts = dict(phase="gallery_input_unconfirmed")
            return self._reject("gallery_input_unconfirmed")
        port.host.clock.sleep(CARD_WAIT)
        if self.hunt_search and self.origin:
            group, offset = self.origin
            self.hunt_slots.append((group, offset + x))
        else:
            port._inspected_tiles.append(tile.copy())
        return True

    def _drag(self, frame, layout, fast, duration_ms, poster):
        left = layout.point_to_canvas((160 if fast else 280, 585), "center", v_anchor="bottom")
        right = layout.point_to_canvas((1120 if fast else 1000, 585), "center", v_anchor="bottom")
        start, end = (right, left) if self.direction > 0 else (left, right)
        drag = horizontal_drag(frame, start, end, 280 if fast else duration_ms, gallery=True)
        if drag:
            a, b, _ = drag
            if (min(a[0], b[0]) < layout.active_left + layout.safe_inset_left
                    or max(a[0], b[0]) >= layout.active_right - layout.safe_inset_right):
                return None
            if poster and not layout.y_to_canvas(530, "bottom") <= a[1] <= layout.y_to_canvas(620, "bottom"):
                return None
        return drag

    def scroll(self, host, seen, duration_ms: int, *, stop_at=None, poster=False) -> bool:
        self.complete, self.blocked = False, ""
        for attempt in range(3):
            veto = swipe_veto(seen)
            if veto in ("session", "payment", "overlay"):
                self.unconfirmed = True
                self.blocked = "gallery_risk"
                host.journal("gallery_blocked", page=seen.page, risk=seen.risk.level.name,
                             risk_band=_risk_band(seen), reason=self.blocked)
                return False
            if seen.page == "daily_gallery":
                if veto == "layout":
                    self.blocked = "gallery_left"
                    return False
                break
            if attempt == 2 or seen.page not in (None, "menu"):
                self.blocked = "gallery_left"
                return False
            host.clock.sleep(.35)
            seen = host.gateway.look(force_full=True)
            if seen.page == "daily_gallery" and ("blue_tokens" in seen.facts or "coins" in seen.facts):
                host.gateway.purse.read(seen.facts)
        if stop_at or self.cup_search:
            self.observe(host, seen)
        if seen.facts.get("guide") or (stop_at and stop_at(seen)):
            return True  # Hand the control back to the chart for independent confirmation.
        frame, layout = seen.obs.frame, action_layout(seen.obs.frame)
        fast = self._fast_cups(seen)
        drag = self._drag(frame, layout, fast, duration_ms, poster)
        if not drag:
            self.blocked = "gallery_uncertain"
            host.journal("gallery_blocked", page=seen.page, risk=seen.risk.level.name,
                         risk_band=_risk_band(seen), reason=self.blocked)
            return False
        before = _gallery_strip(frame)
        p1, p2, duration_ms = drag
        for turn in range(2):
            try:
                ok = swipe_canvas(host, p1, p2, duration_ms)
            finally:
                host.gateway.foreign_input()
            host.journal("gallery_swipe", start=p1, end=p2, sent=ok)
            if not ok:
                return self._reject("gallery_input_unconfirmed")
            frame = settled_frame(host.observer, host.clock, _gallery_strip, threshold=2.2)
            if frame is None or action_layout(frame) != layout:
                return self._reject("gallery_uncertain") if poster else self._unsettled()
            after = _gallery_strip(frame)
            comparable = not turn and capture_overlay(frame) == capture_overlay(seen.obs.frame)
            shift = horizontal_shift(before, after, p1[0] - p2[0]) if comparable else None
            self._advance(shift)
            trim = None if fast or poster else correction(frame, p1, p2, shift)
            if not trim:
                break
            check = host.gateway.look(force_full=True)
            # Found the card during correction? Stop moving. The next chart visit rechecks it.
            if stop_at and stop_at(check):
                self.preview_slots.clear()
                self.observe(host, check)
                return True
            if (not check.complete or check.obs.ocr_reused
                    or check.obs.reused_from is not None or check.read.provisional
                    or not can_scroll_gallery(check) or action_layout(check.obs.frame) != layout
                    or capture_overlay(check.obs.frame) != capture_overlay(frame)):
                return self._unsettled()
            current = _gallery_strip(check.obs.frame)
            if current is None or current.shape != after.shape or cv2.absdiff(current, after).mean() >= 2.2:
                return self._unsettled()
            p1, p2, duration_ms = trim
        host.observer.invalidate_cache()
        if before is not None and after is not None and before.shape == after.shape:
            # Align sub-slot jitter before measuring glow across the whole strip.
            stationary = shift is not None and abs(shift) <= .003 * before.shape[1]
            if stationary and shift:
                width = before.shape[1] - abs(shift)
                left, right = max(shift, 0), max(-shift, 0)
                before, after = before[:, left:left+width], after[:, right:right+width]
            if cv2.absdiff(before, after).mean() < (8 if stationary else 2.2) or (
                    comparable and (stationary or shift is None) and _same_cards(seen.obs.frame, frame)):
                self.direction, self.edges = -self.direction, self.edges + 1
                if poster:
                    return False
                if self.edges >= 2:
                    self.complete = not self.unconfirmed
                    self.edges = 0
                    return False
                return True
            self.preview_slots.clear()
        return True
