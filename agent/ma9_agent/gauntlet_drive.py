"""Check the in-race driving mode independently of strategy dispatch."""
from pathlib import Path
import re

import cv2
import numpy as np

from .gauntlet_guard import Halt, merged, require_clear
from .td_hud_reader import is_race_hud_alive
from .viewport import layout_of_frame


def drive_label(root):
    if root is None:
        return None
    for folder in ("resource", "assets/resource"):
        path = Path(root) / folder / "image/navigation/race/race_touchdrive.png"
        try:
            label = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        except (OSError, cv2.error):
            continue
        if label is not None and label.shape == (28, 149, 3):
            return label
    return None


def _mode_strokes(patch):
    b, g, r = cv2.split(patch)
    red = (r > 145) & (g < 88) & (b < 90)
    lime = (g > 160) & (r > 112) & (b < 110)
    off = (65 <= red.sum() <= 195 and lime.sum() < 12
           and red[8:11, 7:23].sum() >= 11 and red[14:16, 5:23].sum() >= 19
           and red[17:24, 4:12].sum() >= 6 and red[17:24, 15:22].sum() >= 6
           and red[20:24, 12:16].sum() <= 2)
    on = (80 <= lime.sum() <= 225 and red.sum() < 12
          and lime[4:7, 7:24].sum() >= 12 and lime[12:15, 5:23].sum() >= 18
          and lime[16:24, 15:19].sum() >= 7)
    return "on" if on else "off" if off else None


def drive_mode(frame, label):
    """Read the CN 开/关 strokes only next to the HUD label, never by colour alone."""
    control = drive_control(frame, label)
    return control[0] if control else None


def drive_control(frame, label):
    if label is None or getattr(frame, "ndim", 0) != 3 or frame.shape[2] != 3:
        return None
    height, width = frame.shape[:2]
    layout = layout_of_frame(frame)
    if layout.is_standard_16_9:
        mode = _mode_strokes(frame[101:128, 201:229])
        if not mode:
            return None
        score = cv2.matchTemplate(frame[97:129, 33:186], label, cv2.TM_CCOEFF_NORMED)
        control = (mode, (213, 114)) if float(score.max()) >= .80 else None
    elif height >= 720 and width >= 1280:
        control = _expanded_drive_control(frame, label, layout)
    else:
        return None
    if control is None:
        return None
    hud = is_race_hud_alive(frame)
    if not hud.pause_hit or hud.pink_hits < 3 or hud.minimap_rim_hits < 4:
        return None
    return control


def _expanded_drive_control(frame, label, layout):
    left = max(layout.active_left, layout.safe_inset_left)
    search = frame[84:163, left:left+280]
    found = []
    for scale in ((1., 1.12, 1.20, 1.26) if layout.is_ultrawide else (1.,)):
        template = cv2.resize(label, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
        if any(txt > roi for txt, roi in zip(template.shape, search.shape)):
            continue
        score = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
        _, quality, _, (x, y) = cv2.minMaxLoc(score)
        if quality < .82:
            continue
        x, y = left + x + round(166*scale), 84 + y + round(2*scale)
        patch = frame[y:y+round(27*scale), x:x+round(28*scale)]
        if patch.size == 0:
            continue
        mode = _mode_strokes(cv2.resize(patch, (28, 27), interpolation=cv2.INTER_AREA))
        if mode:
            found.append((quality, mode, (x + round(12*scale), y + round(13*scale))))
    if not found:
        return None
    _, state, point = max(found)
    if any(mode != state or max(abs(a-b) for a,b in zip(other, point)) > 8 for _, mode, other in found):
        return None
    return state, point


def _contrast(gray):
    gray = gray.astype(np.float32)
    return gray - cv2.GaussianBlur(gray, (11, 11), 2.2)


def _control_shapes():
    # The translucent disc and bottle move over the road. Match their local
    # contrast rather than an absolute colour or an image of any particular map.
    y, x = np.mgrid[-51:52, -51:52]
    d = x*x + y*y
    brake = (d < 20**2) & (d > 7**2)
    for u, v in ((0,-13), (-11,-6), (-11,6), (0,13), (11,-6), (11,6)):
        brake &= (x-u)**2 + (y-v)**2 >= 3.3**2
    brake |= (d >= 24**2) & (d <= 44**2) & (x >= 2) & (y < 0)
    nitro = (((abs(x) < 18) & (y >= -14) & (y <= 44)) | ((y+14)**2 + x*x < 18**2)
             | ((abs(x) < 5) & (y <= -31) & (y >= -39))
             | ((abs(x) < 9) & (y >= -46) & (y <= -39)))
    return _contrast(brake), _contrast(nitro)


_BRAKE, _NITRO = _control_shapes()


def touch_scores(frame):
    from .viewport import layout_of_frame

    layout = layout_of_frame(frame)
    fh, fw = int(frame.shape[0]), int(frame.shape[1])
    y0 = max(0, int(round(layout.y_to_canvas(492, "bottom"))))
    y1 = min(fh, max(y0 + 104, int(round(layout.y_to_canvas(612, "bottom")))))

    def score(ref_x, anchor, shape):
        cx = int(round(layout.x_to_canvas(ref_x, anchor)))
        x0, x1 = max(0, cx - 60), min(fw, cx + 60)
        if y1 - y0 < shape.shape[0] or x1 - x0 < shape.shape[1]:
            return 0.0
        roi = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
        return float(cv2.matchTemplate(_contrast(roi), shape, cv2.TM_CCOEFF_NORMED).max())

    return score(198, "left", _BRAKE), score(1080, "right", _NITRO)


class AttackDriveCheck:
    """At race entry, switch only a twice-confirmed OFF. Never retry a toggle."""

    def __init__(self, monitor, label, report, tape=None):
        self.monitor = monitor
        self.label = label
        self.report = report
        self.done = label is None
        self.live_frames = 0
        self.tape = tape
        self.last_sample = -500
        self.samples = []
        report.update(mode="unknown", toggled=False)

    def sample_controls(self, frame, ms):
        """Use existing driving frames. A missed template alone cannot stop a race."""
        if (ms - self.last_sample < 500 or len(self.samples) >= 8
                or self.report.get("buttons") == "visible"):
            return
        self.last_sample = ms
        hud = is_race_hud_alive(frame)
        if not (hud.alive and hud.entry_signal and hud.pause_hit):
            return
        brake, nitro = touch_scores(frame)
        self.samples.append((ms, round(brake,3), round(nitro,3)))
        self.report["button_samples"] = self.samples
        seen = sum(max(a,b) >= .17 for _,a,b in self.samples)
        missing = sum(max(a,b) < .11 for _,a,b in self.samples)
        if seen >= 2:
            self.report["buttons"] = "visible"
        elif missing >= 4 and not seen:
            if (self.report.get("buttons") != "missing"
                    and getattr(self.monitor.io, "require_actuation", False) is not True):
                from .mp_runtime import _emit_mp_gui_log
                _emit_mp_gui_log(self.monitor.io.context,
                                 "擂台 · 多帧未见刹车和氮气按钮，正在核对喷气响应。")
            self.report["buttons"] = "missing"
        else:
            self.report["buttons"] = "unknown"

    def capture(self, context):
        frame = self.monitor.capture(context)
        if self.tape is not None and self.tape.rows:
            previous = self.tape.rows[-1]
            if previous["liveness"].alive and 1 <= (previous["accepted"] or 0) <= 90:
                self.sample_controls(frame, previous["ms"])
        if self.done:
            return frame
        if not is_race_hud_alive(frame).entry_signal:
            return frame
        self.live_frames += 1
        control = drive_control(frame, self.label)
        if control is None:
            self.done = self.live_frames >= 12
            if self.done and getattr(self.monitor.io, "mobile_td", None) is True:
                raise Halt("比赛内未确认智能驾驶状态")
            return frame
        mode, point = control
        self.done = True
        self.report["mode"] = mode
        if mode == "on":
            return frame
        io = self.monitor.io
        io.wait(.10)
        fresh = self.monitor.capture(context)
        control = drive_control(fresh, self.label)
        if control is None or control[0] != "off" or max(abs(a-b) for a,b in zip(control[1], point)) > 6:
            self.report["mode"] = control[0] if control else "unknown"
            if self.report["mode"] == "unknown" and getattr(io, "mobile_td", None) is True:
                raise Halt("比赛内智能驾驶按钮未连续确认")
            return fresh
        sample = io.read("touchdrive_off_verify", frame=fresh)
        require_clear(sample, allow_close_x=False)
        text = merged(sample.words)
        if (sample.frame is not fresh or any(s in text for s in
                ("确认", "确定", "是否", "取消", "暂停", "退出", "继续比赛", "恢复比赛", "重试", "立即领取",
                 "错失机会", "CONFIRM", "CANCEL", "PAUSED", "RESUMERACE", "GAMEMENU", "RETRY", "CLAIMNOW"))):
            raise Halt("touchdrive_overlay")
        self.monitor.check()
        io.tap(control[1], "touchdrive_enable_failed")
        self.report["toggled"] = True
        for delay in (.18, .12, .12):
            io.wait(delay)
            after = self.monitor.capture(context)
            self.report["mode"] = drive_mode(after, self.label) or "unknown"
            if self.report["mode"] == "on":
                break
        if self.report["mode"] != "on" and getattr(io, "mobile_td", None) is True:
            raise Halt("比赛内智能驾驶未成功开启")
        return after


def nitro_feedback(rows, *, silent_windows=None, require_actuation=False):
    """A HUD response is supporting evidence, never a win or a purchase receipt."""
    attempts = responses = 0
    for i, row in enumerate(rows):
        fill = row["hud"].nitro_fill
        if (row["command"].nitro_cmd not in ("tap_1", "double_tap")
                or fill is None or fill < .16 or not row["liveness"].alive
                or rows[-1]["ms"] - row["ms"] < 1250):
            continue
        if require_actuation:
            # Smart-drive handoffs can be completely idle. A planned command,
            # held brake or elapsed time alone is never a probe.
            key = "nitro_tap" if row["command"].nitro_cmd == "tap_1" else "nitro_double_tap"
            current = row.get("touches", {}).get(key)
            previous = rows[i-1].get("touches", {}).get(key) if i else 0
            if type(current) is not int or type(previous) is not int or current != previous + 1:
                continue
        attempts += 1
        live_after = 0
        covered_ms = 0
        responded = False
        continuous = True
        for j in range(i + 1, len(rows)):
            later = rows[j]
            if later["ms"] - row["ms"] > 1600:
                break
            if require_actuation and (not later["liveness"].alive or later["hud"].nitro_fill is None
                                      or not 0 < later["ms"] - rows[j-1]["ms"] <= 450):
                continuous = False
            if later["liveness"].alive and later["hud"].nitro_fill is not None:
                live_after += 1
                covered_ms = later["ms"] - row["ms"]
            hud = later["hud"]
            if later["liveness"].alive and (
                    hud.nitro_stage in ("empty", "orange", "blue_perfect", "purple_sw")
                    or hud.nitro_fill is not None and fill - hud.nitro_fill > .08):
                responses += 1
                responded = True
                break
        # A burst of repeated taps is just one probe. Do not interpret a gap
        # in telemetry or a command issued during a boost as an ignored input.
        if (silent_windows is not None and not responded and continuous and live_after >= 2 and covered_ms >= 600
                and row["hud"].nitro_stage in ("yellow", "sw_ready", "partial")
                and (not silent_windows or row["ms"] - silent_windows[-1] > 1600)):
            silent_windows.append(row["ms"])
    return dict(nitro_attempts=attempts, nitro_responses=responses)


def _loss_gap(evidence):
    def millis(value):
        m = re.fullmatch(r"(\d{2}):([0-5]\d)\.(\d{3})", str(value))
        if not m:
            return None
        total = (int(m[1])*60 + int(m[2]))*1000 + int(m[3])
        return total if 5000 <= total <= 180000 else None
    own, other = millis(evidence.get("race_time")), millis(evidence.get("opponent_time"))
    if evidence.get("won") is False and own and other and own > other:
        return own-other, other
    return None


def record_drive_feedback(io, tape, report, track):
    """Do not let a missing sensor convert a verified finish into a failed race."""
    if tape.error or tape.dropped or tape.inputs_dropped:
        report["feedback_unavailable"] = "incomplete_tape"
        return
    strict = getattr(io, "require_actuation", False) is True
    try:
        windows = []
        report.update(nitro_feedback(tape.rows, silent_windows=windows, require_actuation=strict))
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        report["feedback_unavailable"] = type(exc).__name__
        return
    if report["nitro_responses"] or (strict and len(windows) < 2):
        io.nitro_unresponsive = 0
    elif report["nitro_attempts"] >= 5 and windows:
        io.nitro_unresponsive += 1
        if io.nitro_unresponsive == 1:
            from .mp_runtime import _emit_mp_gui_log
            source = getattr(io, "drive_source", "擂台")
            _emit_mp_gui_log(io.context, f"{source} · {track or '当前赛道'} · {report['nitro_attempts']} 次喷气未见氮气消耗，"
                             "请检查是否选用了触摸屏智能操作。")
    report["unresponsive_races"] = io.nitro_unresponsive
    evidence = getattr(io, "race_evidence", {})
    gap = _loss_gap(evidence)
    weak_loss = bool(getattr(io, "weak_opponent", False) and gap)
    io.weak_losses = getattr(io, "weak_losses", 0) + 1 if weak_loss else 0
    large_loss = weak_loss and gap[0] >= max(2000, gap[1] * .10)
    report.update(silent_windows=len(windows), weak_losses=io.weak_losses,
                  loss_ms=gap[0] if gap else None, large_weak_loss=large_loss)
    # Scores can corroborate a control failure, never prove one. Any positive
    # feedback vetoes this decision, including a race lost to a low-rated car.
    if not report["nitro_responses"] and len(windows) >= 2:
        if report.get("buttons") == "missing":
            io.drive_blocked = "missing_buttons"
        elif large_loss or io.weak_losses >= 2:
            io.drive_blocked = "silent_weak_loss"
        elif len(windows) >= 3 and report["nitro_attempts"] >= 5 and evidence.get("won") is False:
            io.drive_blocked = "silent_inputs"
    if io.nitro_unresponsive >= 2 and not getattr(io, "drive_blocked", None):
        io.drive_blocked = "silent_inputs"
    if getattr(io, "drive_blocked", None):
        report["blocked"] = io.drive_blocked
