"""Multiplayer start proof. Observe the raw button before requesting a ledger permit."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..mp_classic_screen import MP_DETAIL_PLAY_BTN_ROI_720P
from ..viewport import action_layout
from .chart import Wait
from .evidence import Control, Observation, Risk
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
    # White highlights retain the green tint of the lime face. Neutral white and grey do not.
    pulse = ((green >= 244) & (green-red >= 3) & (green-blue >= 18)
             & (abs(red - 195 - (blue-18)*.25) <= 12))
    lit = lime | pulse
    return bool(lit.mean() >= .60 and all(part.mean() >= .40 for part in np.array_split(lit, 3, axis=1)))


def pulse_start(frame, rows):
    obs = Observation(0, 0., frame, tuple(rows))
    words = [w for w in obs.evidence.words if w.score >= .9 and w.text in {"开始", "开始比赛", "PLAY"}]
    return len(words) == 1 and start_lit(obs, Control(words[0].text, words[0].point))


def _lit_since(run, now):
    """The chart can first call us on frame two. Count only verified consecutive captures."""
    engine = getattr(run, "_engine", None)
    if engine is None:
        return now.obs.at
    def lit(s):
        if (s.facts.get("start_lit") and s.facts.get("playable") and not s.read.provisional
                and s.facts.get("price", "unknown") in (None, 0) and not s.facts.get("cost_unconfirmed")
                and s.complete and not s.obs.ocr_reused and s.obs.reused_from is None):
            return s.read.controls.get("发车")
    since, seq = now.obs.at, now.obs.seq
    for seen in engine.gateway.tracker.agreeing(lit, strict=True):
        if seen.obs.seq != seq or seen.obs.at < run.entered:
            break
        since, seq = seen.obs.at, seq-1
    return since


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
            prior = LitWindow(_lit_since(run, now), obs.seq, key, button)
        prior.seq = obs.seq
        memo.lit_window = prior
        if obs.at - prior.since < .150:
            return Wait("start_light_settling")
        return handler(run, now)

    return check
