"""One canvas swipe contract for accessibility and multi-touch controllers."""
import re

import cv2

from ..car_slots import matched_shift
from ..mp_control import touch_swipe
from ..popup_vision import is_modal_top_bar_dimmed, modal_close_evidence
from ..screen_risk import CRITICAL, spend_text
from ..viewport import action_layout, canvas_point_to_controller, capture_overlay
from .evidence import purchase_visual
from .menu_evidence import _DECISION, _button_face, _two_buttons


_PAYMENT = re.compile(
    r"订单金额|支付金额|立即支付|立即付款|应付金额|微信支付|支付宝支付|"
    r"PAYNOW|CONFIRMPURCHASE|PAYMENTMETHOD"
)


def gallery_purchase_button(obs, layout):
    """A split poster sentence has no button face behind its purchase verb."""
    for word in obs.evidence.words:
        if (word.text not in {"购买", "确认购买", "立即购买", "买票", "补充票券", "购买票券", "支付", "付款"}
                or word.width > 180 or abs(word.x-layout.canvas_width/2) > .16*layout.active_width
                or not .32*layout.canvas_height <= word.y <= .68*layout.canvas_height):
            continue
        if _button_face(obs.frame, *word.point):
            return True
        # A dimmed dialog can lose its fill. Require an isolated central caption.
        if (is_modal_top_bar_dimmed(obs.frame) and abs(word.x-layout.canvas_width/2) <= word.width
                and not any(other is not word and abs(other.y-word.y) < word.height/2
                            and abs(other.x-word.x) < (other.width+word.width)/2+word.height
                            for other in obs.evidence.words)):
            return True
    return False


def swipe_veto(seen):
    """Inspect the foreground of an identified carousel. This gives no permission to tap."""
    spec = getattr(seen, "spec", None)
    if spec and (spec.hazard or spec.modal):
        return "overlay"
    frame = seen.obs.frame
    layout = action_layout(frame)
    if not layout:
        return "layout"
    text = getattr(seen.obs, "text", "").upper()
    if CRITICAL.search(text) or "顶号" in text or "并行存取" in text:
        return "session"
    # Do not join a distant confirmation caption to an unrelated purchase badge.
    lines = spend_text(getattr(seen.obs, "rows", ()), frame=frame) or text
    if _DECISION.search(lines) or _PAYMENT.search(lines):
        return "payment"
    if seen.page == "daily_gallery" and gallery_purchase_button(seen.obs, layout):
        return "payment"
    # Bright artwork can contain both colours. A real modal dims the surroundings.
    if is_modal_top_bar_dimmed(frame) and (
            _two_buttons(frame, layout) or purchase_visual(frame) or modal_close_evidence(frame).point is not None
            or ("取消" in text and ("确认" in text or "确定" in text))
            or ("CANCEL" in text and "CONFIRM" in text)):
        return "overlay"
    return None


def garage_gutter(layout, boxes=()):
    """Return the midpoint of the open strip between the two rows of cards."""
    center = round(layout.y_to_canvas(441 if layout.is_ultrawide else 427, "center"))
    bottoms = [y+h for _, y, _, h in boxes if abs(y+h-center) <= 32]
    tops = [y for _, y, _, _ in boxes if abs(y-center) <= 32]
    if bottoms and tops and max(bottoms) < min(tops):
        return (max(bottoms) + min(tops)) // 2
    return center


def horizontal_drag(frame, start, end, duration_ms, *, gallery=False):
    """Trim around overlays without ever leaving the garage gutter."""
    layout = action_layout(frame)
    x0, x1 = sorted((start[0], end[0]))
    if (not layout or start[1] != end[1] or x1-x0 < 180 or duration_ms < 200
            or x0 < max(layout.active_left, layout.safe_inset_left)
            or x1 >= min(layout.active_right, layout.canvas_width-layout.safe_inset_right)):
        return None
    if gallery:
        # Between the timer ribbon and the entry buttons on the bottom row.
        rows = [round(layout.y_to_canvas(y, "stretch")) for y in (539, 617)]
    else:
        rows = []
    y = start[1]
    if not 0 < y < layout.canvas_height:
        return None
    cover = capture_overlay(frame)
    if not cover:
        return start, end, duration_ms
    left, top, right, bottom = cover
    if right < x0-26 or left > x1+26:
        return start, end, duration_ms
    low, high = round(.18*layout.canvas_height), round(.86*layout.canvas_height)
    for row in ((y, *rows, y-140, y+100, round(.42*layout.canvas_height), low, high) if gallery else (y,)):
        if low <= row <= high and (row <= top-18 or row >= bottom+18):
            return (start[0], row), (end[0], row), duration_ms
    a, b = max(((x0, left-48), (right+48, x1)), key=lambda pair: pair[1]-pair[0])
    if b-a < 180:
        return None
    duration = max(280, round(duration_ms * (b-a)/(x1-x0)))
    if start[0] > end[0]:
        a, b = b, a
    return (a, y), (b, y), duration


def settled_frame(observer, clock, sample, *, limit=2.2, polls=24, interval=.16, threshold=2.8):
    """Wait for carousel motion only. A glance is never permission to press a button."""
    deadline = clock.monotonic() + min(limit, 2.2)
    previous = None
    for attempt in range(polls):
        remaining = deadline - clock.monotonic()
        if remaining <= 0:
            break
        if attempt:
            delay = min(interval, .09) if attempt <= 2 else interval
            if remaining <= delay:
                break
            clock.sleep(delay)
        frame = observer.glance().frame
        current = sample(frame)
        if (current is not None and previous is not None and current.shape == previous.shape
                and cv2.absdiff(previous, current).mean() < threshold):
            return frame
        previous = current.copy() if current is not None else None
    return None


def horizontal_shift(before, after, signed_target):
    """Track two textured, separated bands. Positive values mean the list moved left."""
    if before is None or after is None or before.shape != after.shape or not signed_target:
        return None
    height, width = before.shape[:2]
    if height < 48 or width < 320:
        return None
    if signed_target < 0:
        before, after = before[:, ::-1], after[:, ::-1]
    end = width - 18
    start = end - min(168, width // 8)
    patches = []
    for cy in (height // 4, 3 * height // 4):
        radius = min(47, height // 5)
        patch = before[cy-radius:cy+radius, start:end]
        if cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY).std() < 12:
            return None
        patches.append((cy-radius, start, end, patch))
    result = matched_shift(patches, after, start)
    if result is None:
        return None
    return result if signed_target > 0 else -result


def correction(frame, start, end, actual):
    """One bounded move on the original lane. Never chase a missing receipt or a hard edge."""
    expected = start[0] - end[0]
    if actual is None or actual * expected <= 0 or abs(actual) < abs(expected) * .32:
        return None
    error = expected - actual
    if abs(error) < max(120, abs(expected) * .18):
        return None
    distance = min(abs(error), int(abs(expected) * .45))
    if distance < 120:
        return None
    a, y = (start[0] + end[0] - distance) // 2, start[1]
    b = a + distance
    cover = capture_overlay(frame)
    if cover and cover[0] < b+28 and cover[2] > a-28 and cover[1] < y+28 and cover[3] > y-28:
        return None
    return ((b, y), (a, y), 320) if error > 0 else ((a, y), (b, y), 320)


def swipe_canvas(host, start, end, duration_ms, *, end_hold_ms=0) -> bool:
    if (guard := getattr(host, "input_guard", None)) is not None:
        guard.ensure_ready()
    ctrl = getattr(getattr(host.context, "tasker", None), "controller", None)
    if getattr(ctrl, "supports_multitouch", True) is False and hasattr(ctrl, "post_swipe"):
        # CallableDevicePort accepts canvas coordinates and maps to raw at delivery.
        p1 = canvas_point_to_controller(ctrl, *start)
        p2 = canvas_point_to_controller(ctrl, *end)
        job = ctrl.post_swipe(*p1, *p2, int(duration_ms), contact=0)
        receipt = job.wait() if hasattr(job, "wait") else job
        return bool(getattr(receipt, "succeeded", False))
    return bool(touch_swipe(host.context, start, end, duration_ms,
                            end_hold_ms=end_hold_ms, sleep=host.clock.sleep))
