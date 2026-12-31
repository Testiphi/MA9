"""Read-only gallery evidence for ended Cup and Car Hunt Riot rankings.

The gold caption opens a selected ranking. A different card can only be
previewed at its body. Neither result authorizes the award inside the hub.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Literal, Mapping

import cv2

from .. import daily_event_screen as screen
from ..screen_evidence import back_arrow_point, center, compact, confidence, only
from ..screen_risk import price_near, receipt_control_veto
from ..viewport import capture_overlay, layout_of_frame, template_scales
from .gallery_claim_helpers import claim_region, clear_claim_face
from ..vision import best_template_peak, control_pixels
from .evidence import Control, Observation, Risk, assess_risk
from .hunt_ranking import hunt_gallery_title
from .menu_evidence_helpers import wallet_row


@dataclass(frozen=True)
class RankClaimGallery:
    kind: Literal["cup", "hunt_rank"] | None = None
    title: str | None = None
    entry: Control | None = None
    preview: Control | None = None
    explained: tuple[Mapping, ...] = ()


@dataclass(frozen=True)
class _Marker:
    point: tuple[int, int]
    size: tuple[int, int]
    selected: bool


def _covered(frame, area):
    overlay = capture_overlay(frame)
    return bool(overlay and overlay[0] < area[2] and overlay[2] > area[0]
                and overlay[1] < area[3] and overlay[3] > area[1])


def _refill_countdown(obs, layout, directory):
    """The split 补充: MM分SS秒 caption must be next to the verified ticket meter."""
    from .menu_evidence import _button_face

    if not directory:
        return ()
    prefix = only(row for row in obs.rows if compact(row.get("text")) == "补充:")
    if not prefix:
        return ()
    area = claim_region(layout, (762, 71), (1060, 137), "right")
    words = sorted(obs.evidence.region(area, 0), key=lambda w: w.x)
    if len(words) != 2 or _covered(obs.frame, area):
        return ()
    label, timer = words
    if (label.text != "补充:" or min(label.score, timer.score) < .90
            or not re.fullmatch(r"[0-5]\d分[0-5]\d秒", timer.text)
            or abs(label.y-timer.y) > 5 or not 0 < timer.x-label.x-(label.width+timer.width)/2 <= 32
            or _button_face(obs.frame, *label.point) or _button_face(obs.frame, *timer.point)
            or screen.tickets(obs.frame, obs.rows, directory) is None):
        return ()
    return (prefix,)


def _clean_gallery(obs, layout, directory, read_line, *, browsing=False):
    if (not obs.complete or obs.ocr_reused or obs.reused_from is not None or not back_arrow_point(obs.frame)
            or not obs.word("精选奖励", (978, 138, 1265, 295), anchor="right", v_anchor="center")
            or not browsing and "每日车辆战利品" in obs.text
            or re.search("可领取|补充票券|解锁|俱乐部奖励|单人奖励|车辆选择|TOUCHDRIVE", obs.text)):
        return None
    if directory is not None:
        if not screen.gallery(obs.frame, obs.text, directory):
            return None
    elif float(obs.frame[:50, layout.active_left:layout.active_right].mean()) <= 85:
        return None
    explained = ()
    if "蓝币" in obs.text and directory is not None and callable(read_line):
        caption = screen.gallery_reward_caption(obs.frame, obs.rows, directory, lambda roi: read_line(obs.frame, roi))
        if caption is not None:
            explained = (caption,)
    explained += _refill_countdown(obs, layout, directory)
    explained += tuple(row for row in obs.rows if wallet_row(row, layout))
    kept = [row for row in obs.rows if not any(row is known for known in explained)]
    if receipt_control_veto(kept, obs.frame) or assess_risk(kept, obs.frame).level != Risk.CLEAR:
        return None
    return explained


def _timer(obs, area, *, heading=False):
    """Veto a live countdown even if the text or the clock icon was not read."""
    if _covered(obs.frame, area):
        return True
    for word in obs.evidence.region(area, 0):
        if heading and (word.score >= .83 or any(c.isdigit() for c in word.text)):
            return True
        if re.search(r"\d(?:天|小时|分|秒|:\d)|倒计时", word.text):
            return True
    l, t, r, b = area
    band = obs.frame[t:b, l:r]
    if not band.size:
        return True
    red = cv2.inRange(band, (0, 0, 181), (144, 104, 255))
    return any(w >= 70 and h >= 12 and w >= 2.6*h and n >= .45*w*h
               for _, _, w, h, n in cv2.connectedComponentsWithStats(red)[2][1:])


def _selection_bar(frame, layout, x, scale):
    """Unity can anchor the strip by width while scaling the artwork by height."""
    def ratio(factor):
        top = round(layout.y_to_canvas(720-19*factor, "bottom"))
        bottom = round(layout.y_to_canvas(720-14*factor, "bottom"))
        dx = round(77*factor)
        b, g, r = cv2.split(control_pixels(frame, frame[top:bottom, x-dx:x+dx]))
        return ((r > 145) & (g > 200) & (b < 91) & (cv2.subtract(g, r) > 20)).mean()

    return max(ratio(s) for s in template_scales(layout.canvas_height) if s <= scale)


def _marker(obs, row, layout, scale):
    """Bind a complete gold button and the separate green selection bar to one column."""
    frame = obs.frame
    h, w = frame.shape[:2]
    point = center(row.get("box"), max_width=w, max_height=h)
    if not point or confidence(row) < .89:
        return None
    x, y = map(round, point)
    width, height = row["box"][2:]
    px = lambda n: round(n * scale)
    left, right = layout.safe_content_bounds()
    min_w, min_h = (20, 10) if layout.extra_height else (26, 12)
    if (not min_w <= width <= px(68) or not min_h <= height <= px(31)
            or not h-px(58) <= y <= layout.y_to_canvas(686, "bottom")
            or x-px(95) < left
            or x+px(95) > right):
        return None
    bounds = (x-px(89), y-px(24), x+px(89), y+px(24))
    label = only(obs.evidence.region(bounds, 0))
    if (not label or label.text != "领取" or label.point != (x, y)
            or price_near(obs.rows, row, frame=frame)
            or _covered(frame, (bounds[0], y-px(232), bounds[2], h))):
        return None
    from .menu_evidence import _button_face
    face = _button_face(frame, x, y)
    if not face or not clear_claim_face(frame, obs.evidence, label, face):
        return None
    l, t, fw, fh = face
    if (not 166 <= fw <= px(216) or not 28 <= fh <= px(58)
            or abs(x-l-fw/2) > px(10) or abs(y-t-fh/2) > px(8)):
        return None
    dx = min(px(83), x-l, l+fw-x)
    b, g, r = cv2.split(control_pixels(frame, frame[y-px(10):y+px(10), x-dx:x+dx]))
    gold = (r > 230) & (g > 183) & (b < 137)
    if (gold.mean() < .80 or gold[:, px(9):px(55)].mean() < .80
            or gold[:, -px(55):-px(9)].mean() < .80):
        return None
    green = _selection_bar(frame, layout, x, scale)
    if .08 < green <= .91:
        return None
    return _Marker((x, y), (round(width)+24, round(height)+16), bool(green > .91))


def _untimed(obs, marker, scale, timed):
    x, y = marker.point
    if any(abs(t-x) < round(96*scale) for t in timed):
        return False
    return not _timer(obs, (x-round(87*scale), y-round(228*scale),
                            x+round(87*scale), y-round(138*scale)))


def _cup_emblem(frame, directory, grade, point, scale):
    """Compare the existing cup emblem at the selected card's enlarged scale."""
    x, y = point
    rect = (x-round(70*scale), y-round(181*scale), x+round(70*scale), y-round(43*scale))
    if _covered(frame, rect):
        return False
    name = "cup_" + grade.lower()
    factors = (round(1.125*scale, 3), round(1.10*scale, 3))
    samples = ((s, screen._scaled_template(directory, name, s)) for s in factors)
    hit = best_template_peak(frame, rect, screen._template(directory, name), samples)
    return bool(hit and hit.score >= .93 and abs(hit.center[0]-x) <= 6*scale
                and 98*scale <= y-hit.center[1] <= 127*scale)


def _selected_identity(obs, marker, layout, directory, vehicles, read_part):
    if (marker.point[1] > layout.y_to_canvas(675, "bottom")
            or _timer(obs, layout.bounds_ltrb_to_canvas((56, 115, 350, 185), "left"), heading=True)
            or "进入" in obs.text):
        return None
    title_area = layout.bounds_ltrb_to_canvas((52, 186, 811, 279), "left")
    if _covered(obs.frame, title_area):
        return None
    header = only(obs.evidence.region(title_area, .73))
    if header and header.score >= .89 and re.fullmatch("[DCBAS]级杯", header.text):
        if "巅峰赛事" in obs.text or "寻车赛事" in obs.text or "寻车竞赛" in obs.text:
            return None
        if directory is not None:
            if not any(_cup_emblem(obs.frame, directory, header.text[0], marker.point, s)
                       for s in template_scales(layout.canvas_height)):
                return None
        elif "个人排名特别赛事" not in obs.text:
            return None
        return "cup", header.text
    if not vehicles:
        return None
    name = hunt_gallery_title(obs, ranking=True, vehicles=vehicles, read_part=read_part)
    # A stale hunt heading over an enlarged Cup shield is a moving selection.
    if name and directory is not None and any(
            _cup_emblem(obs.frame, directory, grade, marker.point, s)
            for grade in screen.GRADES for s in template_scales(layout.canvas_height)):
        return None
    return ("hunt_rank", name) if name else None


def _preview(obs, marker, scale):
    x, y = marker.point
    cy = obs.frame.shape[0] - round(148*scale)
    half = round(32 * scale)
    rect = (x-half, cy-half, x+half, cy+half)
    if (cy+half >= y-round(36*scale) or _covered(obs.frame, rect)
            or any(not re.fullmatch("[DCBAS]", w.text) for w in obs.evidence.region(rect, 0))):
        return None
    patch = obs.frame[cy-half:cy+half, x-half:x+half]
    if not patch.size or cv2.meanStdDev(patch)[1].max() < 10:
        return None
    return Control("查看卡片", (x, cy), (2*half, 2*half), navigates=True)


def gold_claim_surface(frame):
    """A visible gold footer is unresolved if OCR failed to provide a candidate."""
    layout = layout_of_frame(frame)
    h, w = frame.shape[:2]
    scale = h / 720
    l, r = layout.safe_content_bounds()
    patch = frame[h-round(70*scale):h-round(24*scale), l:r]
    if not patch.size:
        return False
    gold = cv2.inRange(control_pixels(frame, patch), (0, 184, 231), (136, 255, 255))
    return any(width >= 110*scale and height >= 14*scale and width >= 2.7*height
               and size >= .72*width*height for _, _, width, height, size
               in cv2.connectedComponentsWithStats(gold)[2][1:])


def read_rank_claim_gallery(obs: Observation, *, root: Path | None = None, vehicles=(),
                            read_line=None, read_part=None, leftmost=False) -> RankClaimGallery | None:
    """Prefer the game's current selection. Only preview other gold cards by their body."""
    frame = obs.frame
    if (frame is None or getattr(frame, "ndim", 0) != 3 or frame.shape[2] != 3
            or any(not isinstance(r, Mapping) for r in obs.rows)):
        return None
    rows = [r for r in obs.rows if compact(r.get("text")) == "领取"]
    if not rows:
        return None
    layout = layout_of_frame(frame)
    if frame.shape[:2] != (layout.canvas_height, layout.canvas_width):
        return None
    if any(center(r.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height) is None
           for r in rows):
        return None
    scale = layout.canvas_height / 720
    directory = screen.image_folder(Path(root)) / "daily_events" if root is not None else None
    try:
        explained = _clean_gallery(obs, layout, directory, read_line, browsing=leftmost)
        if explained is None:
            return None
        markers = [m for row in rows if (m := _marker(obs, row, layout, scale))]
        timed = tuple(screen.timed_centers(frame))
        selected = [m for m in markers if m.selected]
        if leftmost and markers:
            first = min(markers, key=lambda m: m.point[0])
            if any(center(row["box"], max_width=layout.canvas_width,
                          max_height=layout.canvas_height)[0] < first.point[0]-2 for row in rows):
                return None
            if not first.selected:
                body = _preview(obs, first, scale) if _untimed(obs, first, scale, timed) else None
                return RankClaimGallery(preview=body, explained=explained) if body else None
        if selected:
            current = only(selected)
            if not current or not _untimed(obs, current, scale, timed):
                return None
            if not vehicles and root is not None and "巅峰赛事" in obs.text:
                vehicles = screen.catalog(root)
            identity = _selected_identity(obs, current, layout, directory, vehicles, read_part)
            if not identity:
                return None
            entry = Control("领取", current.point, current.size, navigates=True)
            return RankClaimGallery(*identity, entry=entry, explained=explained)
        for marker in sorted(markers, key=lambda m: m.point[0]):
            if _untimed(obs, marker, scale, timed) and (body := _preview(obs, marker, scale)):
                return RankClaimGallery(preview=body, explained=explained)
    except (OSError, ValueError, cv2.error):
        return None
    return None
