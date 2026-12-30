"""Read-only checks on normalized game canvases."""
from __future__ import annotations

import time

import cv2
import numpy as np

from .viewport import template_scales

FLOAT_WARNING = "检测到第三方悬浮窗/游戏助手图标可能遮挡顶栏识别区，请将其拖至屏幕侧边中下部"
TOUCH_WARNING = "检测到游戏操控方式可能非触屏/智能驾驶，请在游戏设置→控制中切回触摸屏"


def detect_anchor_float_occlusion(frames_or_frame) -> str | None:
    """Look for compact overlays, excluding small currency glyphs and long UI bars."""
    if frames_or_frame is None:
        return None
    if isinstance(frames_or_frame, np.ndarray) and frames_or_frame.ndim != 4:
        frames_or_frame = [frames_or_frame]
    frames = [f for f in frames_or_frame if getattr(f, "ndim", 0) == 3 and f.size and f.shape[2] == 3]
    if not frames:
        return None
    frame = frames[-1]
    h, w = frame.shape[:2]
    unit = min(h, w * 9/16)
    first = frames[0]
    changing = (len(frames) > 1 and first.shape == frame.shape and
                cv2.absdiff(first[h//4::12, ::12], frame[h//4::12, ::12]).mean() > 12)
    for x in (0, w-round(.58*unit)):
        roi = frame[:round(.19*unit), x:x+round((.58 if x else .24)*unit)]
        if not roi.size:
            continue
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        masks = [cv2.inRange(hsv, (0, 150, 135), (180, 255, 255))]
        if changing and all(f.shape == frame.shape for f in frames):
            stable = np.full(roi.shape[:2], 255, np.uint8)
            for f in frames[:-1]:
                diff = cv2.absdiff(f[:roi.shape[0], x:x+roi.shape[1]], roi)
                stable &= cv2.inRange(diff, (0, 0, 0), (4, 4, 4))
            masks.append(stable)
        for mask in masks:
            for contour in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
                left, top, width, height = cv2.boundingRect(contour)
                if not (.055*unit <= height <= .15*unit and .80 <= width/height <= 1.25 and top < .10*unit):
                    continue
                block = mask[top:top+height, left:left+width]
                if block.mean() > 115 and cv2.contourArea(contour) >= .62*block.size:
                    return FLOAT_WARNING
    return None


class RaceTouchCheck:
    """Latch a failed first HUD check until the host returns, including driver cleanup."""
    def __init__(self, root, notify):
        from .gauntlet_drive import drive_label
        self.label = drive_label(root)
        self.notify = notify
        self.failed = self.checked = False

    def flight(self, active):
        if not active:
            self.checked = False
        if callable(self.notify):
            self.notify(active)

    def inspect(self, frame):
        if self.failed:
            raise RuntimeError(TOUCH_WARNING)
        if self.checked:
            return
        from .td_hud_reader import is_race_hud_alive
        from .gauntlet_drive import drive_mode
        hud = is_race_hud_alive(frame)
        if hud.pause_hit and (hud.pink_hits >= 3 or hud.minimap_rim_hits >= 4):
            if drive_mode(frame, self.label) != "on":
                self.failed = True
                raise RuntimeError(TOUCH_WARNING)
            self.checked = True


def run_screen_probe(self, started, result_cls, identify_screen):
    self._emit_log("[页面自检] 正在截屏并进行端侧 OCR 识别...")
    t_cap = time.monotonic()
    canvas = self.port.capture()
    cap_ms = int(round((time.monotonic() - t_cap) * 1000))
    layout = self.port.layout_of()
    t_ocr = time.monotonic()
    rows = self.port.ocr(canvas, (0, 0, int(canvas.shape[1]), int(canvas.shape[0])))
    ocr_ms = int(round((time.monotonic() - t_ocr) * 1000))
    obs = identify_screen(canvas, rows, root=self.storage.bundle_root,
                          read_line=lambda roi: self.port.ocr(canvas, roi, only_rec=True))
    raw_w, raw_h = (layout.raw_width, layout.raw_height)
    if self._display_size_fn is not None:
        try:
            dw, dh = self._display_size_fn()
            if dw > 0 and dh > 0:
                raw_w, raw_h = int(dw), int(dh)
        except Exception:
            pass
    aspect_tag = "超宽全面屏" if layout.is_ultrawide else ("高屏平板" if layout.is_tall else "标准16:9")
    bal = f"蓝币 {obs.balances[0]:,} · 金币 {obs.balances[1]:,}" if obs.balances else "顶栏余额未见"
    diag = (
        f"，返回={int(obs.has_back_arrow)}/主页={int(obs.has_home_icon)}/顶栏={int(obs.has_top_bar)}"
        if obs.node_id == "unknown"
        else ""
    )
    from .nav_index import CANONICAL_NODES

    node_meta = CANONICAL_NODES.get(obs.node_id)
    node_title = f"{node_meta.title_zh} ({obs.node_id})" if node_meta else obs.node_id
    summary = (
        f"页面 {node_title}（{aspect_tag} {raw_w}x{raw_h}→{layout.canvas_width}x{layout.canvas_height}，"
        f"截屏 {cap_ms}ms · OCR {ocr_ms}ms / {len(rows)} 行，触控={self._input_backend_name}，{bal}{diag}）"
    )
    warning = detect_anchor_float_occlusion(canvas)
    if warning:
        summary += " · " + warning
    self._emit_log(f"[页面自检] {summary}")
    return result_cls(
        ok=True,
        task_id="screen_probe",
        status="completed",
        summary=summary,
        elapsed_s=time.monotonic() - started,
        report={
            "node_id": obs.node_id, "anchor_float_occlusion": bool(warning),
            "confidence": obs.confidence,
            "is_home": obs.is_home,
            "has_back_arrow": obs.has_back_arrow,
            "has_home_icon": obs.has_home_icon,
            "has_top_bar": obs.has_top_bar,
            "input_backend": self._input_backend_name,
            "supports_multitouch": self.port.supports_multitouch,
            "raw_size": [raw_w, raw_h],
            "capture_size": [layout.raw_width, layout.raw_height],
            "canvas_size": [layout.canvas_width, layout.canvas_height],
            "active_span": [layout.active_left, layout.active_right],
            "template_scales": list(template_scales(layout.canvas_height, rounded=True)),
            "aspect_category": aspect_tag,
            "safe_insets": [layout.safe_inset_left, layout.safe_inset_right],
            "capture_ms": cap_ms,
            "ocr_ms": ocr_ms,
            "ocr_word_count": len(rows),
            "balances": list(obs.balances) if obs.balances else None,
            "discovered": obs.discovered,
        },
    )


def detail_arrow_point(frame):
    """Locate a single right-facing chevron within the middle of the active right edge."""
    from .viewport import action_layout
    layout = action_layout(frame)
    if not layout:
        return None
    h = layout.canvas_height
    right = min(layout.active_right, layout.canvas_width-layout.safe_inset_right)
    left, top = right-round(.15*h), round(.36*h)
    gray = cv2.cvtColor(frame[top:round(.64*h), left:right], cv2.COLOR_BGR2GRAY)
    points = []
    for mask in (gray >= 202, gray <= 60):
        _, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
        for i, (x, y, w, height, area) in enumerate(stats[1:], 1):
            if not (.026*h <= height <= .10*h and .36 <= w/height <= .88 and .14 <= area/(w*height) <= .62):
                continue
            px, py = int(left+x+w//2), int(top+y+height//2)
            if not (.024*h < right-px < .125*h and abs(py-h/2) <= .10*h):
                continue
            ys, xs = np.where(labels[y:y+height, x:x+w] == i)
            expected = (1 - np.abs(2*ys/(height-1)-1)) * (w-1)
            if (np.abs(xs-expected) <= max(3.5, w*.32)).mean() >= .88:
                points.append((px, py))
    return points[0] if len(points) == 1 else None


def detail_vehicle(obs, catalog):
    """A unique literal make/model from the two detail name strips, scoped to this garage."""
    from .daily_event_screen import title_rows, vehicle_key
    from .viewport import action_layout
    layout = action_layout(obs.frame)
    if not layout:
        return None
    words = [word for roi in title_rows(obs.rows, layout)
             for word in sorted(obs.evidence.region(roi, 0), key=lambda w: w.x)]
    if not words or any(w.score < .85 for w in words):
        return None
    key = vehicle_key("".join(w.text for w in words))
    matches = [v for v in catalog.values() if key and vehicle_key(v["title"]) == key]
    return matches[0] if len(matches) == 1 else None


def complete_card(frame, card):
    from .viewport import action_layout
    layout = action_layout(frame)
    x, y, w, h = card.box
    return (layout and max(layout.active_left, layout.safe_inset_left) <= x and 0 <= y
            and x+w <= min(layout.active_right, layout.canvas_width-layout.safe_inset_right)
            and y+h <= layout.canvas_height and not card.uncertain and card.reason != "locked_or_upgrade"
            and card.title and type(card.score) is int and type(card.fuel) is int and card.fuel >= 0)


def fresh_read(seen):
    return seen.complete and not seen.read.provisional and not seen.obs.ocr_reused and seen.obs.reused_from is None


class DetailProbe:
    """Ignore repeated cloud frames until two new observations agree on the next car."""
    def __init__(self, catalog):
        self.catalog = catalog
        self.visited = set()
        self.previous = None

    def observe(self, seen, car):
        previous, self.previous = self.previous, None
        if seen.page != "detail" or not fresh_read(seen):
            return None
        info = detail_vehicle(seen.obs, self.catalog)
        if (not info or info["title"] in self.visited or type(car.score) is not int or car.score <= 0
                or type(car.tank) is not int or type(car.fuel) is not int or not 0 <= car.fuel <= car.tank <= 12):
            return None
        point = detail_arrow_point(seen.obs.frame)
        if point:
            x, y = point
            if any(w.inside((x-45, y-36, x+45, y+36)) and w.text not in (">", "〉", "›")
                   for w in seen.obs.evidence.words):
                point = None
        key = (info["title"], car, point, seen.facts.get("playable"), seen.facts.get("touchdrive"),
               seen.facts.get("blocked"))
        self.previous = key, seen.obs.seq
        if previous and previous[0] == key and seen.obs.seq > previous[1]:
            self.visited.add(info["title"])
            return info, point
        return None
