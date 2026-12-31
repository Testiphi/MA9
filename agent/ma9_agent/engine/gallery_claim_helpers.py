"""Identify event cards and track their positions across gallery views."""
from __future__ import annotations

from dataclasses import dataclass, field
import cv2
from ..currency_guard import has_blue_token_pixels
from ..viewport import action_layout, capture_overlay, layout_of_frame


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
            if x-48 < left or x+48 > right:
                continue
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

def claim_region(layout, start, stop, anchor="left", *, v_anchor="top", end_anchor=None):
    """Project a half-open region. A scrollable table has a fixed top and bottom-pinned end."""
    left, top = layout.point_to_canvas(start, anchor, v_anchor=v_anchor)
    right = min(layout.canvas_width, round(layout.x_to_canvas(stop[0], anchor)))
    bottom = min(layout.canvas_height, round(layout.y_to_canvas(stop[1], end_anchor or v_anchor)))
    return left, top, right, bottom


def clear_claim_face(frame, evidence, label, face, *, margin=4):
    """Require the entire canvas XYWH face and price margins, including weak overlapping OCR."""
    layout = action_layout(frame)
    if not layout:
        return False
    # Unlocated text stays in all_text. A price without a valid box has no safe location.
    if "".join(word.text for word in evidence.words).upper() != evidence.all_text:
        return False
    x, y, w, h = face
    l, t, r, b = x-margin, y-margin, x+w+margin, y+h+margin
    left, right = layout.safe_content_bounds()
    if not (left <= l < r <= right and 0 <= t < b <= layout.canvas_height
            and (label is None or x <= label.x < x+w and y <= label.y < y+h)):
        return False
    overlay = capture_overlay(frame)
    if overlay and overlay[0] < r and overlay[2] > l and overlay[1] < b and overlay[3] > t:
        return False
    if any(word is not label and word.x+word.width/2 > l and word.x-word.width/2 < r
           and word.y+word.height/2 > t and word.y-word.height/2 < b for word in evidence.words):
        return False
    return not has_blue_token_pixels(frame, (l, t, r-l, b-t), step_x=1, step_y=1, min_hits=1)[0]


def gold_cta_patch(frame, point):
    layout = action_layout(frame)
    if not layout:
        return False
    x, y = point
    left, right = layout.safe_content_bounds()
    if not (left+72 <= x <= right-72 and 20 <= y <= layout.canvas_height-20):
        return False
    b, g, r = cv2.split(frame[y-20:y+20, x-72:x+72])
    return ((b < 95) & (g > 155) & (r > 195)).mean() >= .25


def gold_claim_control(obs):
    """An OCR centre alone cannot exclude a price on the far edge of a gold button."""
    from ..screen_evidence import only
    from .evidence import Control
    from .menu_evidence import _button_face, button_risk

    layout = action_layout(obs.frame)
    if not layout or not obs.complete or obs.ocr_reused or obs.reused_from is not None:
        return None
    area = claim_region(layout, (920, 600), (1268, 715), "right", v_anchor="bottom")
    word = only(obs.evidence.region(area, 0))
    if not word or word.text != "自动领取" or word.score < .85:
        return None
    face = _button_face(obs.frame, *word.point)
    if not face or not clear_claim_face(obs.frame, obs.evidence, word, face, margin=8):
        return None
    x, y, w, h = face
    if (not 135 <= w <= 335 or not 32 <= h <= 98 or not 2 <= w/h <= 6
            or not area[0] <= x < x+w <= area[2] or not area[1] <= y < y+h <= area[3]
            or abs(word.x-x-w/2) > .13*w or abs(word.y-y-h/2) > .22*h
            or button_risk(obs, word.point, button_rect=face, label=word.text)):
        return None
    b, g, r = cv2.split(obs.frame[y:y+h, x:x+w])
    if ((b < 120) & (g > 155) & (r > 195)).mean() < .62:
        return None
    return Control(word.text, (x+w//2, y+h//2), (w, h))


def gallery_claim(obs, read_line=None, *, images=None, preview=False):
    from dataclasses import replace
    from .. import daily_event_screen as screen
    from .common_pages import _wallet
    from .evidence import Control, PageRead
    from .loot_pages import _is_dimmed_claim_guide
    from .loot_wallet import page_wallet
    from .rank_claim_gallery import _clean_gallery, _marker, _preview, _timer, _untimed
    from .rank_claim_hub import _ENDED, _lime_marker

    layout = action_layout(obs.frame)
    candidates = [r for r in obs.rows if screen.compact(r.get("text")) == "领取"]
    if not layout or not candidates or "可领取" in obs.text or _is_dimmed_claim_guide(obs, images, layout):
        return None
    directory = images / "daily_events" if images else None
    explained = _clean_gallery(obs, layout, directory, read_line, browsing=True)
    if explained is None:
        return None
    scale = layout.canvas_height / 720
    timed = tuple(screen.timed_centers(obs.frame))
    markers = []
    for row in candidates:
        m = _marker(obs, row, layout, scale) or _lime_marker(obs, row, layout, scale)
        if not m or not _untimed(obs, m, scale, timed):
            continue
        markers.append(m)
    selected = [m for m in markers if m.selected]
    if len(selected) > 1:
        return None
    choices = []
    if selected:
        left, top, right, bottom = screen.event_heading_bounds(layout, True)
        countdown = left, 2*top-bottom, left + (right-left)*2//5, top
        # A literal end caption replaces the timer on some cups. Preserve timer pixels and all other rows.
        rows = tuple(r for r in obs.rows if not _ENDED.fullmatch(screen.compact(r.get("text"))))
        heading = replace(obs, rows=rows) if len(rows) < len(obs.rows) else obs
        if _timer(heading, countdown, heading=True):
            return None
        m = selected[0]
        choices.append(("领取结算入口", Control("领取", m.point, m.size, navigates=True)))
    # Credits supplies the event assets and shares this reader without a scrolling sweep.
    if preview or directory:
        choices.extend(("预览结算卡", target) for m in markers if not m.selected
                       and (target := _preview(obs, m, scale)))
    if not choices:
        return None

    def candidate(key, target):
        facts = dict(gallery_claim=True, claim_x=target.point[0])
        return PageRead((key, target.point), facts, {key: target}, explained)
    first = candidate(*choices[0])
    facts = dict(page_wallet(obs, obs.once(_wallet), read_line), **first.facts)
    if len(choices) > 1:
        facts["alternatives"] = tuple(candidate(*pair) for pair in choices[1:])
    return replace(first, facts=facts)
