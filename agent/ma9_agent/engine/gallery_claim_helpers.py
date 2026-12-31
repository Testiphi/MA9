"""Identify event cards and track their positions across gallery views."""
from __future__ import annotations

from dataclasses import dataclass, field
import cv2
from ..viewport import layout_of_frame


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
