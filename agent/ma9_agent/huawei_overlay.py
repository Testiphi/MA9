"""Huawei Game Center overlay. Detection never authorizes a game action."""
from __future__ import annotations

from dataclasses import dataclass
import re
import time

import cv2
import numpy as np

from .game_client import CLIENTS, _bind_shell
from .currency_guard import is_forbidden_purchase_visual
from .gauntlet_guard import Halt
from .screen_evidence import Evidence
from .screen_risk import CRITICAL, SPEND, reminder_conflict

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


def _find(frame, template, x, y, radius, threshold):
    size = len(template) // 2
    patch = frame[y-size-radius:y+size+radius, x-size-radius:x+size+radius]
    mask = (patch.min(2) > 72).astype(np.uint8)
    _, score, _, (u,v) = cv2.minMaxLoc(cv2.matchTemplate(mask, template, cv2.TM_CCOEFF_NORMED))
    if score >= threshold:
        return x+u-radius, y+v-radius


def candidate(frame):
    """Cheap reject before any OCR or channel probe, including in a live race."""
    if not isinstance(frame, np.ndarray) or frame.shape != (720,1280,3) or frame[::80,::80].mean() > 65:
        return False
    return bool(_find(frame, _CLOSE, 910, 223, 5, .78))


@dataclass(frozen=True)
class Overlay:
    checked: bool
    box: tuple
    close: tuple


def _label(rows):
    """A check glyph may be a separate OCR box. Accept only one complete line."""
    tokens = sorted(rows.region((857,493,1040,529), 0), key=lambda w: w.x)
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


def observe(frame, words):
    rows = Evidence.read(words)
    if LABEL not in rows.all_text and not candidate(frame):
        return None
    if (CRITICAL.search(rows.all_text) or SPEND.search(rows.all_text)
            or reminder_conflict(rows) or re.search("确认|CONFIRM", rows.all_text)):
        raise Halt("hms_risk")
    if not candidate(frame):
        raise Halt("hms_layout_unverified")
    if is_forbidden_purchase_visual(frame):
        raise Halt("hms_risk")
    if not _label(rows):
        raise Halt("hms_label_unverified")
    close = _find(frame, _CLOSE, 910, 223, 5, .78)
    box = _find(frame, _EMPTY, 848, 511, 4, .75)
    tick = _find(frame, _TICK, 848, 511, 4, .72)
    if bool(box) == bool(tick):
        raise Halt("hms_checkbox_unknown")
    x,y = tick or box
    b,g,r = cv2.split(frame[y-7:y+7,x-7:x+7])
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
    left, right = (cv2.resize(f[216:493,500:780], (48,48), interpolation=cv2.INTER_AREA) for f in (a,b))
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
