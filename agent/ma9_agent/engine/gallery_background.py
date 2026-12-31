"""Narrow OCR explanations for passive carousel timers and event hub status."""
import re

import cv2

from ..screen_evidence import compact, only
from ..viewport import action_layout


def clipped_timer(obs):
    """A cropped day glyph can read as 元 at the end of a red countdown strip."""
    from .gallery_semantics import _visual_clocks
    layout = action_layout(obs.frame)
    if not layout or "精选奖励" not in obs.text or not obs.complete or obs.ocr_reused:
        return ()
    row = only(r for r in obs.rows if re.fullmatch(r"0\d元", compact(r.get("text"))))
    if not row or len(row.get("box") or ()) != 4:
        return ()
    x, y, w, h = map(round, row["box"])
    scale = layout.canvas_height / 720
    if not (0 <= layout.active_right-x-w <= 4*scale and 38*scale <= w <= 68*scale
            and 16*scale <= h <= 34*scale and abs(y+h/2-layout.canvas_height+225*scale) < 6*scale):
        return ()
    clocks = _visual_clocks(obs.frame, layout)
    if len(clocks) < 3 or not 145*scale <= x+78*scale-max(clocks) <= 225*scale:
        return ()
    patch = obs.frame[y:y+h, x:x+w]
    if not patch.size or (cv2.inRange(patch, (0, 0, 170), (150, 120, 255)) > 0).mean() < .5:
        return ()
    return (row,)


def hub_status(obs):
    """The tiny running-status banner above the garage counter, never a confirmation button."""
    if "金币争夺战:" in obs.text and "单人奖励" in obs.text:
        text = "已确认"
    elif "限时充值奖励" in obs.text and "精选奖励" in obs.text:
        text = "未能确认任务"
    else:
        return ()
    return tuple(r for r in obs.rows if compact(r.get("text")) == text
                 and len(r.get("box") or ()) == 4 for x, y, w, h in [r["box"]]
                 if 0 < y < 20 and 200 <= x <= 310 and 0 < w <= 60 and 0 < h <= 16)


def poster_foreground(obs, root):
    """Keep any unverified price. Only template-proven earned cards belong to the hub."""
    from dataclasses import replace

    if root and obs.has("单人奖励", "蓝币") and obs.complete and not obs.ocr_reused and obs.reused_from is None:
        from .daily_event_pages import _cup_reward_explained, _event_images
        directory = _event_images(root) / "daily_events"
        earned = _cup_reward_explained(obs, directory, ranking=False)
        if earned:
            return replace(obs, rows=tuple(r for r in obs.rows if not any(r is p for p in earned)))
    return obs


def poster_cues(obs):
    from ..screen_evidence import merged
    from ..screen_risk import spend_text
    status = hub_status(obs)
    rows = tuple(r for r in obs.rows if r not in status)
    return merged(rows) + "|" + spend_text(rows, frame=obs.frame)


def moving_poster(obs):
    """A carousel can render before the navigation bar. Wait for a complete page."""
    from .gallery_semantics import carousel_slots, poster_rows
    from .evidence import Risk, assess_risk
    if "限时充值奖励" not in obs.text or "精选奖励" in obs.text or "自动领取" in obs.text:
        return False
    slots = obs.once(carousel_slots)
    parts = poster_rows(obs, slots, credits=True)
    return bool(len(slots) >= 4 and parts and assess_risk(obs.rows, obs.frame, explained=parts).level == Risk.CLEAR)


def _ticket_countdown(obs):
    """Only the label of the aligned top-bar refill timer, never a refill action."""
    layout = action_layout(obs.frame)
    if not layout or not obs.complete or obs.ocr_reused:
        return ()
    h, right, width = layout.canvas_height, layout.active_right, layout.active_width
    band = [(r, compact(r.get("text")), x, x+w, y+height/2) for r in obs.rows
            if len(r.get("box") or ()) == 4 for x, y, w, height in [r["box"]]
            if right-.39*width <= x < x+w <= right and .09*h < y+height/2 < .17*h and 16 <= height <= 42]
    labels = [r for r, text, x, end, y in band if text == "补充:" and 38 <= end-x <= 72
              and any(re.fullmatch(r"(?:\d{1,2}分)?\d{1,2}秒", timer)
                      and 0 <= start-end <= 40 and abs(ty-y) <= 8 for _, timer, start, _, ty in band)
              and any(re.fullmatch(r"(?:10|\d)/10[+]?", tickets) and tx > end+100
                      and abs(ty-y) <= 8 for _, tickets, tx, _, ty in band)]
    return tuple(labels) if len(labels) == 1 else ()


def poster_veto(obs):
    from ..screen_risk import receipt_control_veto
    from .gallery_semantics import carousel_slots, poster_rows

    timer = obs.once(clipped_timer)
    if not timer and "试驾赛事" not in obs.text and "限时充值奖励" not in obs.text:
        return False
    parts = ()
    if "限时充值奖励" in obs.text:
        from .daily_credits_pages import _side_poster
        layout = action_layout(obs.frame)
        parts = (_side_poster(obs, layout) if layout else ()) or poster_rows(obs, obs.once(carousel_slots), credits=True)
    if "试驾赛事" in obs.text:
        from .screen_risk import wrapped_trial_rows
        parts = wrapped_trial_rows(obs.rows, obs.frame)
    passive = (*parts, *timer, *hub_status(obs), *(_ticket_countdown(obs) if parts else ()))
    rest = [r for r in obs.rows if not any(r is p for p in passive)]
    # A quantity under the previous prize column is not the adjacent currency label's amount.
    for i, row in enumerate(rest):
        if not i or not re.fullmatch(r"[xX×]\d+", compact(row.get("text"))):
            continue
        prev, box = rest[i-1].get("box") or (), row.get("box") or ()
        if len(prev) == len(box) == 4 and prev[0]-box[0] > 4*box[2] and box[1] > prev[1]:
            rest[i] = dict(row, text="。" + row["text"])
    return receipt_control_veto(rest, obs.frame)
