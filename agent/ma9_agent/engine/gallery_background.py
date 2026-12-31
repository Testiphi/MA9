"""Narrow OCR explanations for passive carousel timers and event hub status."""
import re
from dataclasses import replace

import cv2

from ..screen_evidence import compact, confidence, only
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


def loot_art_view(obs, tile, *, display_only=False):
    """Separate the upper poster from a template-matched loot tile, never a timer-only preview."""
    from ..popup_vision import modal_close_evidence
    from .gallery_semantics import carousel_slots, loot_clock, loot_heading
    from .menu_evidence import _button_face, _two_buttons
    from .menu_evidence_helpers import tablet_layout

    layout = action_layout(obs.frame)
    if (not tile or not tablet_layout(layout) or not obs.complete or obs.ocr_reused or obs.reused_from is not None
            or "精选奖励" not in obs.text or obs.once(loot_heading) or not loot_clock(obs, tile[0])
            or len(obs.once(carousel_slots)) < 2 or len(obs.evidence.words) != len(obs.rows)
            or _two_buttons(obs.frame, layout) or modal_close_evidence(obs.frame).candidate):
        return obs
    end = layout.y_to_canvas(455, "bottom")
    rule = only(w for w in obs.evidence.words if w.text.startswith("规则:") and w.score >= .90)
    reward = only(w for w in obs.evidence.words if w.text.startswith("奖励:") and w.score >= .90)
    paragraph = (rule and reward and rule.width > layout.active_width/3
                 and abs(rule.x-rule.width/2-reward.x+reward.width/2) <= reward.height
                 and 0 < reward.y-rule.y < 4*reward.height)
    kept = []
    for row in obs.rows:
        x, y, w, h = row["box"]
        text = compact(row.get("text"))
        header = 140 <= y and y+h <= end and re.fullmatch(r"售价[¥￥]\d+(?:\.\d+)?", text)
        # The long left-hand rules panel ends before the tile. Never join a separate amount to it.
        left = (paragraph and abs(y+h/2-reward.y) < h/2 and x+w < tile[0]-55 and y+h <= end
                and w >= layout.active_width/4 and reward.x-reward.width/2 <= x < reward.x+reward.width/2
                and re.fullmatch(r"(?:(?:奖励:)?[\u4e00-\u9fff]+|奖励:请[\u4e00-\u9fff]+\d+)蓝币", text))
        # A weak line below the paragraph can leave the card visible, but never licenses a tap.
        weak = (display_only and paragraph and confidence(row) < .5 and reward.y < y < end
                and re.fullmatch(r"[¥￥]\d+|\d+元|充值", text))
        if not (weak or confidence(row) >= .90 and (header or left)) or _button_face(obs.frame, round(x+w/2), round(y+h/2)):
            kept.append(row)
    return replace(obs, rows=tuple(kept)) if len(kept) < len(obs.rows) else obs


def poster_foreground(obs, root):
    """Resolve page ownership without granting the page any controls."""
    from .menu_evidence import _foreground

    if root and "精选奖励" in obs.text and obs.once(_foreground):
        from .loot_pages import _art_preview, _loot_images
        return loot_art_view(obs, _art_preview(obs, _loot_images(root)), display_only=True)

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
