"""One canvas swipe contract for accessibility and multi-touch controllers."""
import cv2

from ..car_slots import matched_shift
from ..mp_control import touch_swipe
from ..viewport import canvas_point_to_controller, capture_overlay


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
    if abs(error) < max(80, abs(expected) * .18):
        return None
    distance = min(abs(error), int(abs(expected) * .45))
    a, y = (start[0] + end[0] - distance) // 2, start[1]
    b = a + distance
    cover = capture_overlay(frame)
    if cover and cover[0] < b+28 and cover[2] > a-28 and cover[1] < y+28 and cover[3] > y-28:
        return None
    return ((b, y), (a, y), 320) if error > 0 else ((a, y), (b, y), 320)


def swipe_canvas(host, start, end, duration_ms, *, end_hold_ms=0) -> bool:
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
