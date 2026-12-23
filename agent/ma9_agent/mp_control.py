"""Cancellation gates for MP controller operations and waits."""
from __future__ import annotations

import time
from typing import Any, Callable

from .viewport import canvas_point_to_controller
from .settlement_watch import before_input, dispatching


def stopping(context: Any) -> bool:
    cycle = getattr(context, "basic_cycle", None)
    return (getattr(cycle, "input_locked", False) is True
            or bool(getattr(getattr(context, "tasker", None), "stopping", False)))


def wait_or_stop(context: Any, seconds: float) -> None:
    """Abort a synchronous workflow before its next observation or action."""
    while seconds > 0:
        if stopping(context):
            raise RuntimeError("stopped")
        duration = min(seconds, 0.05)
        time.sleep(duration)
        seconds -= duration
    if stopping(context):
        raise RuntimeError("stopped")


def cancellable_sleep(context: Any, sleep: Callable[[float], None]) -> Callable[[float], None]:
    if sleep is not time.sleep:
        # Injected test clocks and already wrapped waits advance once per logical step.
        return sleep

    def wait(seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while not stopping(context):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sleep(min(0.05, remaining))

    return wait


def click(context: Any, x: int, y: int) -> bool:
    controller = context.tasker.controller
    if stopping(context):
        return False
    cx, cy = canvas_point_to_controller(controller, int(x), int(y))
    # On Android this gate lives inside the bridge after its cooperative pause.
    # Formal MFA posts directly to the controller, with no bridge callback.
    cycle = getattr(context, "basic_cycle", None)
    if getattr(cycle, "desktop_dispatch", False) is True and not cycle.permit_tap():
        return False
    with dispatching("tap"):
        job = controller.post_click(cx, cy)
    if job is None:
        return False
    result = job.wait() if hasattr(job, "wait") else job
    return bool(getattr(result, "succeeded", False))


def touch_swipe(context, start, end, duration_ms, *, contact=0, end_hold_ms=0, sleep=time.sleep,
                observer=None, pace_after_stall=False):
    """Cancellable alternative to a blocking remote Swipe. Always release a held contact."""
    ctrl = context.tasker.controller
    wait = cancellable_sleep(context, sleep)
    if stopping(context):
        return False
    mapped_start = canvas_point_to_controller(ctrl, int(start[0]), int(start[1]))
    mapped_end = canvas_point_to_controller(ctrl, int(end[0]), int(end[1]))
    posted = False
    try:
        with dispatching("swipe"):
            if observer is not None:
                observer("down", contact)
            posted = True
            job = ctrl.post_touch_down(*mapped_start, contact=contact)
        if not job.wait().succeeded:
            return False
        steps = max(2, int(duration_ms / 16))
        t0 = time.monotonic()
        interval = duration_ms / (1000 * steps)
        for step in range(1, steps + 1):
            fraction = step / steps
            deadline = t0 + duration_ms * fraction / 1000
            wait(max(0, deadline - time.monotonic()))
            point = tuple(round(a + (b - a) * fraction) for a, b in zip(mapped_start, mapped_end))
            if stopping(context):
                return False
            if observer is not None:
                observer("move", contact)
            before_input()
            if not ctrl.post_touch_move(*point, contact=contact).wait().succeeded:
                return False
            # In a carousel, replaying overdue moves in one burst turns a
            # measured drag into a fling. Preserve the remaining cadence after
            # a stalled wait or device acknowledgement. Only list scans opt in.
            if pace_after_stall:
                late = time.monotonic() - deadline
                if late >= interval:
                    t0 += late
        wait(end_hold_ms / 1000)
    finally:
        if posted:
            # A synchronous bridge error can still mean the finger went down.
            # An observer failure or expired deadline must never prevent release.
            try:
                if observer is not None:
                    observer("up", contact)
            finally:
                released = ctrl.post_touch_up(contact=contact).wait().succeeded
    return released and not stopping(context)
