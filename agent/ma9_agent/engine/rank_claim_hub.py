"""Read a closed daily cup or Car Hunt Riot ranking. This reader never sends input."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import re
from typing import Any, Mapping

import cv2

from .. import daily_event_screen as screen
from ..popup_recognition import classify_common_popup
from ..screen_evidence import back_arrow_point, center, merged, only
from ..screen_risk import CRITICAL, SPEND, auto_claim_footnote_rows, event_menu_warning, spend_text
from ..viewport import action_layout, capture_overlay
from ..vision import AmbiguousTemplate, best_template_peak
from .common_pages import _wallet
from .gallery_claim_helpers import claim_region, clear_claim_face
from .menu_evidence import _button_face, positive_spend_modal, navigation_blocked, button_risk
from .evidence import Control, Observation, PageRead, Risk, assess_risk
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


_CLAIM = {"领取", "领取奖励"}
_ENDED = re.compile(r"(?:赛事|活动)?已结束|最终排名|赛事已结算")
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


def _live_event(obs, layout, directory, *, obscured=True):
    """The event clock and entry tariff share a strip below the title, distinct from recovery."""
    if ("剩余时间" in obs.text or "倒计时" in obs.text
            or any(re.search(r"小时|分钟|\d+天|^比赛[123]?$", w.text) for w in obs.evidence.words)
            or directory and screen.ticket_cost(obs.frame, directory)):
        return True
    left, top, right, _ = layout.bounds_ltrb_to_canvas((30, 170, 420, 245), "left")
    bottom = max(245, round(layout.y_to_canvas(220, "stretch")))
    band = left, top, right, bottom
    if _obscured(obs.frame, band):
        return obscured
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
    labels = tuple(w for w in obs.evidence.words if w.text in _CLAIM)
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
    if (not clear_claim_face(obs.frame, obs.evidence, word, peak.box)
            or button_risk(obs, word.point, label=word.text, button_rect=peak.box)
            or word.score < .89 or abs(word.x - x) > .16 * peak.box[2] or abs(word.y - y) > .31 * peak.box[3]
            or cv2.countNonZero(gold) < .65 * gold.size
            or not .12 * peak.box[2] <= word.width < .8 * peak.box[2]
            or not .16 * peak.box[3] <= word.height < .96 * peak.box[3]):
        return False, None
    return True, (x, y)


def static_pass_notes(obs):
    """The normal footnote proof requires 比赛. On closed pages bind the note to the footer instead."""
    rows = auto_claim_footnote_rows(list(obs.rows), obs.frame)
    if len(rows) != len(obs.rows):
        return tuple(r for r in obs.rows if not any(r is kept for kept in rows))
    layout = action_layout(obs.frame)
    if (not layout or obs.once(positive_spend_modal) or "比赛" in obs.text
            or not any(tab in obs.text for tab in ("单人奖励", "排名奖励", "俱乐部奖励"))):
        return ()
    h = layout.canvas_height
    left, width = layout.active_left, layout.active_width
    note = only(r for r in rows if "购买" in screen.compact(r.get("text"))
                or "通行证持有者" in screen.compact(r.get("text")))
    if not note or not re.fullmatch(
            r"(?:传奇|至尊|每日赛事)通行证持有者将自动领取未领取的奖励[。!]?|"
            r"(?:在活动期间)?购买(?:每日赛事|至尊)通行证[，,]?(?:即可|可|以|后可|后即可|开启|激活)?自动领取(?:奖励)?[。!]?",
            screen.compact(note.get("text"))):
        return ()
    word = only(w for w in obs.evidence.words if w.text == screen.compact(note["text"]))
    if (not word or word.score < .9 or not left+width*.14 <= word.x <= left+width*.58
            or not h*.87 <= word.y <= h*.97 or word.height > h*.055
            or _obscured(obs.frame, (word.x-word.width/2, word.y-word.height/2,
                                     word.x+word.width/2, word.y+word.height/2))):
        return ()
    return (note,)


def _clear(obs, explained):
    """Remove only proven caption rows by identity. Preserve every other risk, including weak OCR."""
    if "购买" in obs.text and not any("购买" in row["text"] for row in explained):
        explained = (*explained, *obs.once(static_pass_notes))
    protected = {id(row) for row in explained}
    kept = [row for row in obs.rows if id(row) not in protected]
    text = spend_text(kept, frame=obs.frame)
    if (CRITICAL.search(text) or CRITICAL.search(merged(kept)) or SPEND.search(text)
            or _UNSAFE.search(text) or event_menu_warning(obs.frame, kept)):
        return False
    return (assess_risk(obs.rows, obs.frame, explained=explained).level == Risk.CLEAR
            and not classify_common_popup(kept, frame=obs.frame, allow_settlement=False))


def read_rank_claim_hub(obs: Observation, *, directory: Path, expected_title: str | None = None,
                        vehicles=(), read_line=None, read_part=None, daily_footer=False) -> RankClaimHub | None:
    """Return one fresh ranking observation. The caller binds it to its selected gallery title."""
    if (not obs.complete or obs.ocr_reused or obs.reused_from is not None or not directory or "比赛" in obs.text
            or "排名奖励" not in obs.text or "排行榜" not in obs.text or _FOREIGN.search(obs.text)):
        return None
    layout = action_layout(obs.frame)
    if not layout or len(obs.rows) != len(obs.evidence.words) or not back_arrow_point(obs.frame):
        return None
    original = obs
    notes = obs.once(static_pass_notes)
    if notes:
        obs = replace(obs, rows=tuple(r for r in obs.rows if r is not notes[0]))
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
        if not valid and daily_footer and not band.claimed:
            label = only(w for w in obs.evidence.words if w.text in _CLAIM)
            button = label and _footer_claim(obs, layout, label)
            if button:
                valid, point = True, button.point
        if not valid:
            return None
        prize = ranked_prize(obs, layout, band, identity[0])
        if not prize or not _clear(original, (*prize[1], *notes)):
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
    return RankClaimHub(identity[1], *standing, band.claimed, point, wallet, tickets, (*prize[1], *notes), identity[0], prize[0])


def _footer_claim(obs, layout, label):
    """Require the complete button face, including both price margins, on the ranking footer."""
    area = claim_region(layout, (896, 590), (1276, 720), "right", v_anchor="bottom")
    if label.score < .90 or only(obs.evidence.region(area, 0)) is not label or _obscured(obs.frame, area):
        return None
    face = _button_face(obs.frame, *label.point)
    if not face:
        return None
    x, y, w, h = face
    min_w, min_h = (20, 10) if layout.extra_height else (24, 12)
    if (not 105 <= w <= 335 or not 34 <= h <= 94 or not 2 <= w/h <= 6
            or not area[0] <= x < x+w <= area[2] or not area[1] <= y < y+h <= area[3]
            or abs(label.x-x-w/2) > .13*w or abs(label.y-y-h/2) > .22*h
            or not min_h <= label.height < .87*h or not min_w <= label.width < .83*w
            or not clear_claim_face(obs.frame, obs.evidence, label, face, margin=8)
            or button_risk(obs, label.point, label=label.text, button_rect=face)):
        return None
    b, g, r = cv2.split(obs.frame[y:y+h, x:x+w])
    bright = (b < 135) & (((r >= 220) & (g >= 170)) | ((r >= 120) & (g >= 195)))
    if bright.mean() >= .62:
        return Control(label.text, (x+w//2, y+h//2), (w, h))
    return None


def _settlement(obs, layout, title, controls, explained, read_line):
    """Some daily leaderboards have a claim footer but no personal time or prize table."""
    label = only(w for w in obs.evidence.words if w.text in _CLAIM)
    end = bool(_ENDED.search(obs.text))
    ranked = any(name in obs.text for name in ("排行榜", "排名奖励", "最终排名"))
    if not (title and (ranked or end or "单人奖励" in obs.text) or end and ranked):
        return None
    if not label or any(center(row.get("box"), max_width=layout.canvas_width,
                               max_height=layout.canvas_height) is None for row in obs.rows):
        return None
    button = _footer_claim(obs, layout, label)
    if not button or not _clear(obs, explained):
        return None
    controls["领取排名奖励"] = button
    facts = dict(page_wallet(obs, obs.once(_wallet), read_line), rank_claimed=False)
    return PageRead(("ended", title, button.label, button.point), facts, controls, explained, prefer_full_ocr=True)


def read_ended_rewards(obs, layout, images, vehicles, read_line, read_part):
    """Read a proven reward action, or navigate out of an expired event without a personal result."""
    from .common_pages import _back
    from .loot_pages import _safe_auto_claim_button

    controls = _back(obs)
    directory = images and images / "daily_events"
    if "返回" not in controls or _live_event(obs, layout, directory):
        return None
    board = "排行榜" in obs.text
    if board and "排名奖励" in obs.text and directory:
        rank = read_rank_claim_hub(obs, directory=directory, vehicles=vehicles, read_line=read_line,
                                   read_part=read_part, daily_footer=True)
        if rank:
            if rank.point and not rank.claimed:
                label = only(w for w in obs.evidence.words if w.text in _CLAIM)
                controls["领取排名奖励"] = Control(label.text, rank.point)
            facts = dict(rank_claimed=rank.claimed, prize=rank.prize, blue_tokens=rank.balance[0], coins=rank.balance[1])
            return PageRead((rank.title, rank.place, rank.time, rank.claimed, rank.prize), facts, controls, rank.explained)
    explained = obs.once(static_pass_notes)
    title = _title(obs, layout, vehicles)
    if any(w.text in _CLAIM for w in obs.evidence.words):
        return _settlement(obs, layout, title, controls, explained, read_line)
    if any("领取" in w.text and "自动领取" not in w.text and w.text != "已领取" for w in obs.evidence.words):
        return None
    h = layout.canvas_height
    band = (layout.active_left + layout.active_width//2, h//5, layout.active_right, 2*h//5)
    solo, club = (obs.evidence.unique(band, {name}, .9) for name in ("单人奖励", "俱乐部奖励"))
    rows = [r for r in obs.rows if not any(r is known for known in explained)]
    expired = bool(_ENDED.search(obs.text) or "已领取" in obs.text)
    if not (solo or club or title and (board or expired) or board and expired):
        return None
    facts = page_wallet(obs, obs.once(_wallet), read_line)
    if any(w.text == "自动领取" for w in obs.evidence.words):
        button = _safe_auto_claim_button(obs, rows)
        if not button:
            return None
        controls["自动领取"] = button
        facts = dict(facts, auto_claim=True)
    elif expired and (title or board):
        facts = dict(facts, rank_empty=True)
    elif solo and (club and club.x < solo.x and abs(club.y-solo.y) < h/24
                   or board or title and not club):
        target = Control(solo.text, solo.point, (round(solo.width), round(solo.height)), navigates=True)
        if button_risk(obs, solo.point, label=solo.text, button_rect=target.box):
            return None
        controls["单人奖励"] = target
        facts = dict(facts, reward_tabs=True, rank_shell=bool(title and not club))
    elif board and title:
        facts = dict(facts, rank_empty=True)
    else:
        return None
    return PageRead(tuple(controls), facts, controls, explained, prefer_full_ocr=True)


def _lime_marker(obs, row, layout, scale):
    from ..screen_risk import price_near
    from .rank_claim_gallery import _Marker

    point = center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
    if not point:
        return None
    word = only(w for w in obs.evidence.words if w.text == "领取" and w.point == tuple(map(round, point)))
    min_w, min_h = (20, 10) if layout.extra_height else (26, 12)
    if not word or word.score < .89 or not min_w <= word.width <= 68*scale or not min_h <= word.height <= 31*scale:
        return None
    x, y = word.point
    h = layout.canvas_height
    if (not h-58*scale <= y <= layout.y_to_canvas(686, "bottom") or price_near(obs.rows, row, frame=obs.frame)
            or not layout.active_left+95*scale <= x <= layout.active_right-95*scale):
        return None
    face = _button_face(obs.frame, x, y)
    if not face:
        return None
    l, t, w, height = face
    if (not 160 <= w <= 210*scale or not 28 <= height <= 56*scale
            or not clear_claim_face(obs.frame, obs.evidence, word, face)
            or abs(l+w/2-x) > 10*scale or abs(t+height/2-y) > 8*scale
            or tuple(obs.evidence.region((l, t, l+w, t+height), 0)) != (word,)
            or button_risk(obs, word.point, label=word.text, button_rect=face)):
        return None
    if _obscured(obs.frame, (l, y-232*scale, l+w, h)):
        return None

    def lime(patch):
        b, g, r = patch.astype("int16").transpose(2, 0, 1)
        return ((g > 190) & (r > 120) & (b < 100) & (g-r > 18)).mean()
    from ..viewport import template_scales
    bar = max(lime(obs.frame[h-round(19*s):h-round(14*s), l+20:l+w-20])
              for s in template_scales(h))
    if .08 < bar <= .91 or lime(obs.frame[t:t+height, l:l+w]) < .70:
        return None
    return _Marker((x, y), (w, height), bool(bar > .91))


def flashing_claim(obs):
    """An overexposed untimed tile can request another observation but never a touch."""
    if "精选奖励" not in obs.text or obs.frame is None:
        return None
    h = obs.frame.shape[0]
    scale = h / 720
    strip = obs.frame[h-round(220*scale):h-round(32*scale)]
    white = cv2.inRange(strip, (221, 221, 221), (255, 255, 255))
    for x, _, width, height, area in cv2.connectedComponentsWithStats(white)[2][1:]:
        if (155*scale <= width <= 210*scale and height >= 175*scale and area > .88*width*height):
            return int(x+width//2)
    return None


@dataclass
class DailyClaims:
    entries: int = 0
    claimed: int = 0
    solo_at: float | None = None
    waiting: str = ""
    prize: Any = None
    visited: list[int] = field(default_factory=list)
    previewed: list[int] = field(default_factory=list)
    collected: bool = False
    limit: int = 3
    flashes: set[int] = field(default_factory=set)

    def wait_for_flash(self, seen, origin):
        if self.entries >= self.limit or (x := seen.obs.once(flashing_claim)) is None:
            return False
        slot = x + (origin[1] if origin else 0)
        if not self.available(x, origin) or any(abs(slot-old) < 72 for old in self.flashes):
            return False
        self.flashes.add(slot)
        return True

    def available(self, x, origin=None, *, preview=False):
        slot = x + (origin[1] if origin else 0)
        return (max(self.entries, self.claimed) < self.limit
                and not any(abs(slot-old) < 72 for old in self.visited)
                and (not preview or len(self.previewed) < self.limit
                     and not any(abs(slot-old) < 72 for old in self.previewed)))

    def gallery(self, base, claim, origin=None):
        """Merge transient controls without changing the carousel's page identity."""
        if not base or not claim or base.facts.get("guide"):
            return base
        for candidate in (claim, *claim.facts.get("alternatives", ())):
            x = candidate.facts["claim_x"]
            if self.available(x, origin, preview="预览结算卡" in candidate.controls):
                slot = x + (origin[1] if origin else 0)
                return replace(base, facts=dict(base.facts, gallery_claim=True, claim_slot=slot),
                               controls={**base.controls, **candidate.controls})
        return base

    def action(self, seen):
        if (not seen.complete or seen.obs.ocr_reused or seen.obs.reused_from is not None
                or seen.read.provisional or seen.risk.level >= Risk.OFFER or navigation_blocked(seen)):
            return None
        controls = seen.read.controls
        if "rank_continue" in controls:
            return "rank_continue" if self.prize and seen.read.identity[0] == self.prize else None
        if seen.page in ("receipt", "reveal"):
            return next((k for k in ("继续", "跳过") if k in controls), None)
        if "领取排名奖励" in controls:
            return "领取排名奖励" if not self.collected and self.claimed < self.limit else None
        if self.solo_at is not None:
            return "返回" if seen.obs.at-self.solo_at >= 2.2 and "返回" in controls else None
        if self.waiting == "返回" and not (seen.facts.get("gallery_claim") or seen.facts.get("guide")):
            return None
        shell = seen.facts.get("rank_shell") and (self.waiting == "领取结算入口" or self.collected)
        if (shell or seen.facts.get("rank_claimed") or seen.facts.get("rank_empty")) and "返回" in controls:
            return "返回"
        for key in ("关闭引导", "自动领取", "单人奖励", "领取结算入口", "预览结算卡"):
            if (key in controls and key != self.waiting and (key in ("单人奖励", "关闭引导") or self.claimed < self.limit)
                    and (key != "领取结算入口" or self.entries < self.limit)):
                return key
        return None

    def dispatched(self, key, facts, at):
        self.waiting = key
        if key == "预览结算卡" and "claim_slot" in facts:
            self.previewed.append(facts["claim_slot"])
        if key == "领取结算入口":
            self.collected = False
            self.entries += 1
            if "claim_slot" in facts:
                self.visited.append(facts["claim_slot"])
        self.claimed += int(key in ("自动领取", "领取排名奖励"))
        if key == "领取排名奖励":
            self.collected = True
            self.prize = facts.get("prize")
        elif key not in ("跳过", "继续"):
            self.prize = None
        self.solo_at = at if key == "单人奖励" else None


def verified_pass_caption(obs, read_reward, read_purchase):
    """Only a classified, closed hub and a clean independent re-read can explain a text-only offer."""
    notes = obs.once(static_pass_notes) if "购买" in obs.text else ()
    if not notes:
        return False
    reward = read_reward(obs)
    if not reward or not any(row is notes[0] for row in reward.explained):
        return False
    clean = replace(obs, rows=tuple(r for r in obs.rows if r is not notes[0]))
    return (_clear(obs, reward.explained) and not read_purchase(clean)
            and not positive_spend_modal(clean))


def reward_overlay(spec, read_reward):
    """Recheck a possible pass overlay without the verified event footnote only."""
    def read(obs):
        hit = spec.read(obs)
        if not hit:
            return hit
        if spec.name == "purchase":
            if (not hit.controls and hit.facts.get("reason") == "unresolved_spend_overlay"
                    and verified_pass_caption(obs, read_reward, spec.read)):
                return None
        elif (hit.facts.get("kind") == "prime_pass_over" and "已结束" in obs.text
              and back_arrow_point(obs.frame) and (notes := obs.once(static_pass_notes))):
            # “赛事已结束” plus a pass note can synthesize a modal whose Close hits the claim.
            # Reclassify independently even on a priced footer. It must never be tapped as Close.
            return spec.read(replace(obs, rows=tuple(r for r in obs.rows if r is not notes[0])))
        return hit
    return replace(spec, read=read)
