"""One canvas swipe contract for accessibility and multi-touch controllers."""
from ..mp_control import touch_swipe
from ..viewport import canvas_point_to_controller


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
