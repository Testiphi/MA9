"""Read a closed daily cup or Car Hunt Riot ranking. This reader never sends input."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Mapping

import cv2

from .. import daily_event_screen as screen
from ..popup_recognition import classify_common_popup
from ..screen_evidence import back_arrow_point, merged, only
from ..screen_risk import CRITICAL, SPEND, event_menu_warning, spend_text
from ..viewport import action_layout, capture_overlay
from ..vision import AmbiguousTemplate, best_template_peak
from .common_pages import _wallet
from .evidence import Observation, Risk, assess_risk
from .loot_wallet import page_wallet
from .purse import balance_of
from .rank_claim_rewards import RankPrize, highlighted_band, ranked_prize


@dataclass(frozen=True)
class RankClaimHub:
    title: str
    place: str
    time: str
    claimed: bool
    point: tuple[int, int] | None
    balance: tuple[int, int]
    tickets: int
    explained: tuple[Mapping, ...]
    kind: str
    prize: RankPrize


_CUP = re.compile(r"[DCBAS]级杯")
_HUNT = re.compile(r"巅峰赛事:([^\u3400-\u9fff]+)")
_PLACE = re.compile(r"[1-9]\d{0,2}(?:,\d{3}){0,2}")
_TIME = re.compile(r"(\d{2}:[0-5]\d)[.:](\d{3})")
_UNSAFE = re.compile(r"放弃|续费|解锁|补充票券|补满票券|补充活动票|购买票券|观看广告|充值|付费|订阅")
_FOREIGN = re.compile(r"车辆选择|TOUCHDRIVE|精选奖励|活动规则|寻车赛事:|开赛|开始比赛")


def _obscured(frame, bounds):
    cover = capture_overlay(frame)
    left, top, right, bottom = bounds
    return bool(cover and cover[0] < right and cover[2] > left and cover[1] < bottom and cover[3] > top)


def _title(obs, layout, vehicles):
    """Anchor the entire name on the heading baseline, away from the ticket recovery clock."""
    left = layout.active_left
    right = round(layout.x_to_canvas(974, "stretch"))
    area = left, 106, right, max(174, round(layout.y_to_canvas(169, "stretch")))
    words = tuple(obs.evidence.region(area, 0))
    prefix = only(w for w in words if w.score >= .80 and w.x - w.width / 2 < layout.x_to_canvas(278, "left")
                  and re.match(r"^(?:[DCBAS](?:级杯?)?$|巅峰赛事)", w.text.upper()))
    if not prefix:
        return None
    line = sorted((w for w in words if abs(w.y - prefix.y) <= max(8, .42 * prefix.height)), key=lambda w: w.x)
    if any(w.score < .8 or _obscured(obs.frame, (w.x - w.width / 2, w.y - w.height / 2,
                                                w.x + w.width / 2, w.y + w.height / 2)) for w in line):
        return None
    name = "".join(w.text for w in line)
    if _CUP.fullmatch(name.upper()):
        return "cup", name.upper()
    match = _HUNT.fullmatch(name)
    if match and vehicles and re.search("[A-Za-z]", match[1]):
        car = screen.identify(match[1], vehicles)
        if car:
            return "hunt_rank", car
    return None


def _live_event(obs, layout, directory):
    """The event clock and entry tariff share a strip below the title, distinct from recovery."""
    if screen.ticket_cost(obs.frame, directory):
        return True
    left, top, right, _ = layout.bounds_ltrb_to_canvas((30, 170, 420, 245), "left")
    bottom = max(245, round(layout.y_to_canvas(220, "stretch")))
    band = left, top, right, bottom
    if _obscured(obs.frame, band):
        return True
    for word in obs.evidence.region(band, 0):
        if re.search(r"小时|分钟|\d(?:日|天|时|分|秒)|\d[:：]\d|倒计时", word.text):
            return True
        if re.fullmatch(r"[今令又A]?\d{1,2}", word.text):
            return True
    patch = obs.frame[top:bottom, left:right]
    red = cv2.inRange(patch, (16, 0, 178), (135, 63, 255))
    for _, _, w, h, size in cv2.connectedComponentsWithStats(red)[2][1:]:
        if 72 <= w <= 267 and 17 <= h <= 62 and 2.1 < w / h < 9 and size >= .39 * int(w) * int(h):
            return True
    return False


def _ranking_tab(obs, layout, directory):
    left, top, right, end = layout.bounds_ltrb_to_canvas((945, 158, 1230, 246), "right")
    bottom = max(end, round(layout.y_to_canvas(232, "stretch")))
    tab = obs.evidence.unique((left, top, right, bottom), {"排名奖励"}, .85)
    if tab is None:
        return False
    radius = round(40 * layout.canvas_height / 720)
    area = left, max(top, round(tab.y) - radius), right, min(bottom, round(tab.y) + radius)
    if only(obs.evidence.region(area, 0)) is not tab or _obscured(obs.frame, area):
        return False
    hit = screen.template_peak(obs.frame, directory, "ranking", area, unique_above=.945)
    if hit and hit.score < .945 and not layout.is_standard_16_9:
        hit = _resampled_tab(obs.frame, directory, area, hit)
    return bool(hit and hit.score >= .945 and abs(tab.x - hit.center[0]) < .2 * hit.box[2]
                and abs(tab.y - hit.center[1]) < .45 * hit.box[3])


def _resampled_tab(frame, directory, area, initial):
    """Refine only the stationary tab at the same center. The claim button gets no fallback."""
    stable = screen.template_peak(frame, directory, "ranking", area, smooth=True, unique_above=.97)
    if not stable or stable.score < .97 or max(abs(a - b) for a, b in zip(stable.center, initial.center)) > 2:
        return None
    source = screen._template(directory, "ranking")
    width = source.shape[1]
    scales = [initial.scale + dx / width for dx in (-3, -2, -1, 1, 2, 3)]
    samples = ((s, screen._scaled_template(directory, "ranking", s)) for s in scales)
    hit = best_template_peak(frame, area, source, samples, unique_above=.945)
    if hit and max(abs(a - b) for a, b in zip(stable.center, hit.center)) <= 2:
        return hit
    return None


def _standing(obs, layout):
    """Require one rank and one nonzero finish time under their respective headers."""
    board = layout.bounds_ltrb_to_canvas((46, 614, 318, 715), "left", v_anchor="bottom")
    label = only(obs.evidence.region(board, 0))
    if not label or label.text != "排行榜" or label.score < .85:
        return None
    rect = layout.bounds_ltrb_to_canvas((320, 614, 852, 711), "left", v_anchor="bottom")
    if _obscured(obs.frame, rect) or _obscured(obs.frame, board):
        return None
    words = tuple(obs.evidence.region(rect, 0))
    split = layout.y_to_canvas(659, "bottom")
    top = sorted((w for w in words if w.y < split), key=lambda w: w.x)
    if ([w.text for w in top] != ["名次", "时间", "顶尖排名"] or min(w.score for w in top) < .85
            or max(w.y for w in top) - min(w.y for w in top) > 8):
        return None
    values = sorted((w for w in words if w.y >= split), key=lambda w: w.x)
    if len(values) not in (2, 3):
        return None
    rank, clock = values[:2]
    if (rank.score < .85 or clock.score < .84 or abs(rank.y - clock.y) > 8
            or not 332 <= layout.x_from_canvas(rank.x, "left") < 430
            or not 428 <= layout.x_from_canvas(clock.x, "left") < 619
            or not _PLACE.fullmatch(rank.text)):
        return None
    if len(values) == 3 and (values[2].x <= clock.x + clock.width / 2 or not re.fullmatch(
            r"(?:[1-9]\d?|100)%|--", values[2].text)):
        return None
    time = _TIME.fullmatch(clock.text)
    if not time or not re.search("[1-9]", clock.text):
        return None
    return rank.text, f"{time[1]}.{time[2]}"


def _action(obs, layout, directory, claimed):
    """Return (valid, verified target). A collected row must have no remaining control."""
    area = layout.bounds_ltrb_to_canvas((945, 610, 1245, 711), "right", v_anchor="bottom")
    if _obscured(obs.frame, area):
        return False, None
    words = tuple(obs.evidence.region(area, 0))
    labels = tuple(w for w in obs.evidence.words if w.text == "领取")
    peak = screen.template_peak(obs.frame, directory, "rank_claim", area, unique_above=.80)
    if claimed:
        left, top, right, bottom = area
        surface = cv2.inRange(obs.frame[top:bottom, left:right], (0, 175, 142), (136, 255, 255))
        clear = not labels and not words and (peak is None or peak.score < .80)
        return clear and cv2.countNonZero(surface) < .14 * surface.size, None
    if len(labels) != 1 or words != labels or not peak or peak.score < .978:
        return False, None
    word = labels[0]
    x, y = peak.center
    left, top, w, h = peak.box
    # Normalized template correlation alone is invariant under dimming.
    gold = cv2.inRange(obs.frame[top:top + h, left:left + w], (0, 170, 220), (128, 255, 255))
    if (word.score < .89 or abs(word.x - x) > .16 * peak.box[2] or abs(word.y - y) > .31 * peak.box[3]
            or cv2.countNonZero(gold) < .65 * gold.size
            or not .12 * peak.box[2] <= word.width < .8 * peak.box[2]
            or not .16 * peak.box[3] <= word.height < .96 * peak.box[3]):
        return False, None
    return True, (x, y)


def _clear(obs, explained):
    """Remove only proven caption rows by identity. Preserve every other risk, including weak OCR."""
    protected = {id(row) for row in explained}
    kept = [row for row in obs.rows if id(row) not in protected]
    text = spend_text(kept, frame=obs.frame)
    if (CRITICAL.search(text) or CRITICAL.search(merged(kept)) or SPEND.search(text)
            or _UNSAFE.search(text) or event_menu_warning(obs.frame, obs.rows)):
        return False
    return (assess_risk(obs.rows, obs.frame, explained=explained).level == Risk.CLEAR
            and not classify_common_popup(kept, frame=obs.frame, allow_settlement=False))


def read_rank_claim_hub(obs: Observation, *, directory: Path, expected_title: str | None = None,
                        vehicles=(), read_line=None, read_part=None) -> RankClaimHub | None:
    """Return one fresh ranking observation. The caller binds it to its selected gallery title."""
    if (not obs.complete or obs.ocr_reused or obs.reused_from is not None or not directory
            or "排名奖励" not in obs.text or "排行榜" not in obs.text or _FOREIGN.search(obs.text)):
        return None
    layout = action_layout(obs.frame)
    if not layout or len(obs.rows) != len(obs.evidence.words) or not back_arrow_point(obs.frame):
        return None
    identity = _title(obs, layout, vehicles)
    if not identity or (expected_title is not None and expected_title != identity[1]):
        return None
    standing = _standing(obs, layout)
    if standing is None:
        return None
    directory = Path(directory)
    try:
        if _live_event(obs, layout, directory) or not _ranking_tab(obs, layout, directory):
            return None
        band = highlighted_band(obs, layout)
        if band is None:
            return None
        valid, point = _action(obs, layout, directory, band.claimed)
        if not valid:
            return None
        prize = ranked_prize(obs, layout, band, identity[0])
        if not prize or not _clear(obs, prize[1]):
            return None
        tickets = screen.tickets(
            obs.frame, obs.rows, directory, read_line=(lambda roi: read_line(obs.frame, roi)) if read_line else None,
            reread=(lambda roi: read_part(obs.frame, roi)) if read_part else None,
        )
    except (AmbiguousTemplate, OSError, ValueError, cv2.error):
        return None
    wallet = balance_of(page_wallet(obs, obs.once(_wallet), read_line))
    if wallet is None or type(tickets) is not int or not 0 <= tickets <= 10:
        return None
    return RankClaimHub(identity[1], *standing, band.claimed, point, wallet, tickets, prize[1], identity[0], prize[0])
