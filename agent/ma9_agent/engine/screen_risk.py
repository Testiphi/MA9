"""Row-level evidence for a trial description wrapped just before its last glyph."""
from ..currency_guard import has_blue_token_pixels
from ..popup_vision import modal_close_evidence
from ..screen_evidence import back_arrow_point, center, compact, confidence, only
from ..screen_risk import receipt_control_veto
from ..viewport import action_layout, capture_overlay
from .evidence import Observation
from .gallery_semantics import carousel_slots
from .gallery_ticket import _TRIAL_INTRO
from .menu_evidence import _button_face, _two_buttons, positive_spend_modal


def wrapped_trial_row(rows, frame):
    """Return the original narrative row only. Never consume intervening OCR."""
    layout = action_layout(frame)
    if not layout or not layout.is_ultrawide or capture_overlay(frame):
        return None
    head = only(r for r in rows if compact(r.get("text")) == _TRIAL_INTRO[:-1])
    tail = only(r for r in rows if compact(r.get("text")).rstrip("。.") == _TRIAL_INTRO[-1])
    if any(not r or confidence(r) < .97 or not center(r.get("box"), max_width=layout.canvas_width,
                                                       max_height=layout.canvas_height) for r in (head, tail)):
        return None
    x, y, w, h = head["box"]
    a, b, width, height = tail["box"]
    if not (all(type(n) is int for n in (*head["box"], *tail["box"]))
            and 20 <= h <= 46 and 20*h <= w <= 33*h and .6*h <= width <= 2*h
            and abs(a-x) < h/2 and .7*h <= height <= 1.35*h and .65*h <= b-y <= 1.45*h
            and layout.active_left <= x < x+w < layout.active_left+.7*layout.active_width
            and 220 <= y < b+height <= 420):
        return None
    obs = Observation(0, 0., frame, tuple(rows))
    words = obs.evidence.words
    if (len(words) != len(rows) or sum(x-h <= t.x <= x+w+h and y <= t.y <= b+height for t in words) != 2
            or not any(t.text.endswith("试驾赛事") and t.score >= .9 and x <= t.x <= x+w
                       and h < y-t.y < 3*h for t in words)
            or not any(t.text == "精选奖励" and t.score >= .9 and t.x > x+w and 0 < y-t.y < 4*h for t in words)
            or receipt_control_veto([r for r in rows if r is not head], frame)
            or positive_spend_modal(obs) or _two_buttons(frame, layout) or modal_close_evidence(frame).candidate
            or has_blue_token_pixels(frame, (x, y, w, b+height-y), step_x=2, step_y=2)[0]
            or _button_face(frame, round(x+w-1.5*h), round(y+h/2))
            or not back_arrow_point(frame) or len(carousel_slots(obs)) < 3):
        return None
    return head
