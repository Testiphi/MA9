"""Huawei Game Center overlay. Detection never authorizes a game action."""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
import time

import cv2
import numpy as np

from .game_client import CLIENTS, _bind_shell
from .currency_guard import is_forbidden_purchase_visual
from .gauntlet_guard import Halt
from .screen_evidence import Evidence
from .screen_risk import CRITICAL, SPEND, reminder_conflict
from .viewport import action_layout

TASK_QUERY = "dumpsys activity activities | grep -E '^[ ]*[*] Task[{]|topResumedActivity=|mResumedActivity[:=]'"
LABEL = "本应用今日不再展示"
# Binary silhouettes of the circular dismiss glyph and the two checkbox states.
def _mask(value, size):
    return np.unpackbits(np.frombuffer(bytes.fromhex(value), np.uint8)).reshape(size, size)


_CLOSE = _mask(
    "0000000000000000000ff800007ffe0000f0078001c001c0038000e007000070"
    "0e0000300c0000181800001c18180c0c101c180c300e380e3007f0063003e006"
    "30018006300380063007300e300c380c18181c0c18180c0c1c0000180c000038"
    "060000300700006003c001e001f00780007f7f00001ffc000003e00000000000", 32)
_EMPTY = _mask("000003fff8400044000240002400024000240002400024000240002400024000240002400024000240002600041fff800000", 20)
_TICK = _mask("0000000000000000000000000000000000000060000c0061c00738003f0001e0000c00000000000000000000000000000000", 20)


def _find(frame, template, x, y, radius, threshold, scale):
    """Allow for pixel rounding of the ring and strokes after canvas resampling."""
    size = round(len(template)*scale)
    margin = radius + size//2 + 2
    patch = frame[y-margin:y+margin, x-margin:x+margin]
    mask = (patch.min(2) > 72).astype(np.float32)
    matches = []
    for side in range(size-1, size+2):
        glyph = cv2.resize(template.astype(np.float32), (side, side))
        _, score, _, (u, v) = cv2.minMaxLoc(cv2.matchTemplate(mask, glyph, cv2.TM_CCOEFF_NORMED))
        if score >= threshold:
            matches.append((score, x+u+side//2-margin, y+v+side//2-margin))
    return max(matches)[1:] if matches else None


def _poster(frame):
    layout = action_layout(frame)
    if not layout or frame[::80, ::80].mean() > 65:
        return None
    cx, cy = layout.point_to_canvas((640, 360), "center", v_anchor="center")
    # The SDK centers its own poster, independently of the game's safe insets.
    # The close ring sits outside the image, one poster half-width to the right.
    found = set()
    for scale in (1., .9, 1.1):
        pt = _find(frame, _CLOSE, round(cx+270*scale), round(cy-137*scale), 14, .78, scale)
        if pt:
            found.add(pt)
    if len(found) == 1:
        close = found.pop()
        return close, (close[0]-cx)/270


def candidate(frame):
    """Cheap reject before any OCR or channel probe, including in a live race."""
    return _poster(frame) is not None


@dataclass(frozen=True)
class Overlay:
    checked: bool
    box: tuple
    close: tuple


def _label(rows, box, scale):
    """A check glyph may be a separate OCR box. Accept only one complete line."""
    x, y = box
    region = (x+9*scale, y-18*scale, x+192*scale, y+18*scale)
    tokens = sorted((replace(w, x=848+(w.x-x)/scale, y=(w.y-y)/scale,
                             width=w.width/scale, height=w.height/scale)
                     for w in rows.region(region, 0)), key=lambda w: w.x)
    if not 1 <= len(tokens) <= 4:
        return False
    left = tokens[0].x - tokens[0].width / 2
    right = tokens[-1].x + tokens[-1].width / 2
    if not (829 <= left <= 881 and 1015 <= right <= 1054 and 145 <= right-left <= 222):
        return False
    if len(tokens) == 1:
        word = tokens[0]
        return (word.score >= .86 and 914 <= word.x < 972
                and word.text.endswith(LABEL) and len(word.text) <= len(LABEL)+2)
    return (all(w.score >= .9 and 13 <= w.height <= 28 for w in tokens)
            and max(w.y for w in tokens)-min(w.y for w in tokens) <= 4
            and all(-3 <= b.x-b.width/2-a.x-a.width/2 <= 12 for a,b in zip(tokens,tokens[1:]))
            and "".join(w.text for w in tokens) == LABEL)


def _verified_poster(frame, rows):
    poster = _poster(frame)
    if LABEL not in rows.all_text and not poster:
        return None
    if (CRITICAL.search(rows.all_text) or SPEND.search(rows.all_text)
            or reminder_conflict(rows) or re.search("确认|CONFIRM", rows.all_text)):
        raise Halt("hms_risk")
    if not poster:
        raise Halt("hms_layout_unverified")
    if is_forbidden_purchase_visual(frame):
        raise Halt("hms_risk")
    return poster


def close_control(frame, words):
    """Engine-only dismissal. A branded poster can lack a readable preference box."""
    rows = Evidence.for_frame(words, frame)
    poster = _verified_poster(frame, rows)
    if not poster:
        return None
    close, scale = poster
    x, y = close
    footer = (x-415*scale, y+225*scale, x-125*scale, y+320*scale)
    caption = "".join(w.text for w in rows.region(footer, .85))
    preference = (x-65*scale, y+255*scale, x+155*scale, y+320*scale)
    label = "".join(w.text for w in rows.region(preference, .85))
    if "华为游戏中心" in caption and ("今日不再展示" in label or "点击图文区域跳转" in caption):
        return close
    return _preference(frame, rows, poster).close


def observe(frame, words):
    rows = Evidence.for_frame(words, frame)
    poster = _verified_poster(frame, rows)
    return _preference(frame, rows, poster) if poster else None


def _preference(frame, rows, poster):
    close, scale = poster
    x, y = round(close[0]-62*scale), round(close[1]+288*scale)
    box = _find(frame, _EMPTY, x, y, 10, .75, scale)
    tick = _find(frame, _TICK, x, y, 10, .72, scale)
    if bool(box) == bool(tick):
        raise Halt("hms_checkbox_unknown")
    x,y = tick or box
    if not _label(rows, (x, y), scale):
        raise Halt("hms_label_unverified")
    d = round(7*scale)
    b,g,r = cv2.split(frame[y-d:y+d,x-d:x+d])
    blue = ((b>185) & (g>65) & (g<178) & (r<60)).mean()
    if (tick and blue < .55) or (box and max(b.mean(),g.mean(),r.mean()) > 55):
        raise Halt("hms_checkbox_unknown")
    return Overlay(bool(tick), (x,y), close)


def huawei_task(text):
    """The transparent activity belongs to HMS, not to the game package."""
    package = re.escape(CLIENTS["华为"][0])
    tasks = re.findall(r"(?m)^\s*\* Task\{\S+ #(\d+) type=standard A=\d+:"+package+
                       r" U=0 visible=true\b", text)
    focused = re.findall(r"(?:topResumedActivity=|mResumedActivity[:=])\s*ActivityRecord\{\S+ u0 "
                         r"com\.huawei\.hwid/com\.huawei\.hms\.runtimekit\.stub\.HMSKit\w*TransparentActivity\d* t(\d+)\}", text)
    # Android repeats the same task in the root and nested task lists.
    # Require one distinct visible game task and one matching HMS foreground.
    return len(set(tasks)) == 1 and set(focused) == set(tasks)


def verify_channel(guard):
    guard.check()
    ctrl = guard.context.tasker.controller
    try:
        _bind_shell(ctrl)
        job = ctrl.post_shell(TASK_QUERY, timeout=3500)
        deadline = time.monotonic()+4
        while not job.done:
            if time.monotonic() >= deadline:
                raise Halt("hms_channel_timeout")
            guard.wait(.05)
        ok = job.succeeded and huawei_task(job.get())
    except (AttributeError, RuntimeError, OSError, TypeError) as exc:
        raise Halt("hms_channel_unverified") from exc
    guard.check()
    if not ok:
        raise Halt("hms_channel_unverified")


def same_ad(a,b):
    def thumbnail(frame):
        layout = action_layout(frame)
        l, t, r, bottom = layout.bounds_ltrb_to_canvas((500, 216, 780, 493), "center", v_anchor="center")
        return cv2.resize(frame[t:bottom, l:r], (48,48), interpolation=cv2.INTER_AREA)
    left, right = thumbnail(a), thumbnail(b)
    return cv2.absdiff(left,right).mean() < 12


def dismiss_one(guard, frame, overlay, read, check, steps):
    """Recheck both UI and foreground before each action. Never toggle twice."""
    def fresh():
        check()
        current = guard.capture("hms_verify")
        found = observe(current, read(current))
        check()
        if (not found or not same_ad(frame,current) or found.close != overlay.close
                or found.box != overlay.box):
            raise Halt("hms_changed")
        return found

    guard.wait(.22)
    verify_channel(guard)
    verified = fresh()
    if verified != overlay:
        raise Halt("hms_changed")
    if not verified.checked:
        check()
        guard.tap(verified.box, "hms_today")
        steps.append(dict(action="hms_today", target=verified.box, action_risk="preference"))
        for _ in range(5):
            guard.wait(.2)
            if fresh().checked:
                break
        else:
            raise Halt("hms_check_unconfirmed")
        verify_channel(guard)
        if not fresh().checked:
            raise Halt("hms_check_unconfirmed")
    check()
    guard.tap(verified.close, "hms_close")
    steps.append(dict(action="hms_close", target=verified.close, action_risk="verified_free"))
    guard.wait(.75)
