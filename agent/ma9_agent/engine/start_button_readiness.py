"""Multiplayer start proof. Observe the raw button before requesting a ledger permit."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..mp_classic_screen import MP_DETAIL_PLAY_BTN_ROI_720P
from ..viewport import action_layout
from .chart import Wait
from .evidence import Control, Risk
from .menu_evidence import _button_face, button_risk


def start_lit(obs, start: Control) -> bool:
    """Require a bright, filled play face at the actual label, without display gain correction."""
    layout = action_layout(obs.frame)
    if not layout or start.label not in {"开始", "开始比赛", "PLAY"}:
        return False
    face = _button_face(obs.frame, *start.point)
    if not face or button_risk(obs, start.point, button_rect=face):
        return False
    x, y, w, h = face
    if any(word.inside((x, y, x+w, y+h)) and any(c in word.text for c in "?？¥￥$€£")
           for word in obs.evidence.words):
        return False
    left, top, width, height = layout.roi_xywh_to_canvas(MP_DETAIL_PLAY_BTN_ROI_720P, "right", v_anchor="bottom")
    overlap = max(0, min(x+w, left+width) - max(x, left)) * max(0, min(y+h, top+height) - max(y, top))
    if overlap < .45 * width * height or not 1.7 <= w/h <= 5:
        return False
    blue, green, red = np.moveaxis(obs.frame[y:y+h, x:x+w].astype(np.int16), 2, 0)
    lime = (green >= 220) & (red >= 140) & (red <= green) & (green-blue >= 130)
    return bool(lime.mean() >= .60 and all(part.mean() >= .40 for part in np.array_split(lime, 3, axis=1)))


@dataclass
class LitWindow:
    since: float
    seq: int
    key: tuple
    button: Control


def stable_start(handler):
    """Only the chart dispatches starts. A dark frame, page change or input breaks the proof."""
    def check(run, now):
        memo = run.memo
        prior = getattr(memo, "lit_window", None)
        memo.lit_window = None
        if run.permit or run.launched:
            return Wait("start_already_pending")
        if not now.facts.get("playable") or memo.selection is None:
            return handler(run, now)  # Identity and dry-car recovery must remain available.
        obs, button = now.obs, now.read.controls.get("发车")
        # Symbolic screens declare availability by their named control. Pixel readers and
        # explicit light sequences always have to supply their own brightness evidence.
        symbolic = not hasattr(obs.frame, "dtype") and (obs.frame is None or getattr(obs.frame, "page", None) == now.page)
        preview = symbolic and memo.preview and "start_lit" not in getattr(obs.frame, "facts", now.facts)
        if (not button or not now.facts.get("start_lit", preview)
                or now.facts.get("price", None if symbolic else "unknown") not in (None, 0)
                or now.facts.get("cost_unconfirmed") or now.read.provisional or now.risk.level != Risk.CLEAR
                or not now.complete or obs.ocr_reused or obs.reused_from is not None):
            return Wait("start_not_lit")
        if preview:
            return handler(run, now)
        key = (now.key, run.arrived, run.entered, memo.selection.car)
        if (not prior or key != prior.key or obs.seq != prior.seq + 1 or not prior.button.same(button)):
            prior = LitWindow(obs.done if obs.done is not None else obs.at, obs.seq, key, button)
        prior.seq = obs.seq
        memo.lit_window = prior
        if obs.at - prior.since < .150:
            return Wait("start_light_settling")
        return handler(run, now)

    return check
