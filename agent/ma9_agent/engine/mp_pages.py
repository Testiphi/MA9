"""Multiplayer and car-detail pages, composed with common_pages via PagePack."""
from __future__ import annotations

from dataclasses import replace
from functools import partial
from pathlib import Path
import re

from ..button_frames import play_pulse
from ..currency_guard import has_blue_token_pixels
from ..daily_event_screen import (_scaled_template, confirm_full_detail_meter, image_folder, match as art,
                                  ticket_cost, tickets)
from ..daily_start_label import TICKET_ICON, blocked_fuel_rows, unsafe_button_text, verified_start_rows
from ..detail_fuel_italic import (detail_fuel_glyph_proof as _detail_fuel_glyph_proof,
                                  detail_italic_fuel_rows as _italic_fuel_rows)
from ..mp_classic_screen import (MP_DETAIL_PLAY_BTN_ROI_720P, detail_fuel_rows, read_mp_detail_status,
                                 read_mp_lobby_status, selected_league)
from ..mp_detail_match import detail_identity, detail_score_field, position_title
from ..mp_event_pool import Event, TRIAL_TITLES
from ..mp_event_screen import SUBTITLES, locate_entry, read_event_lobby
from ..mp_hub import card_unavailable, read_hub
from ..mp_stats import parse_top_bar_currencies
from ..popup_recognition import classify_common_popup as _classify_popup
from ..screen_evidence import center, compact, confidence, only
from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND
from ..viewport import capture_overlay, layout_of_frame
from .closeup import add_rows
from . import common_pages
from .menu_evidence import menu_observation, navigation_modal
from .start_button_readiness import start_lit
from .portal_pages import build_portal_page_pack, duel_controls
from .common_pages import (
    CONTINUE_AREA, RIGHT_BOTTOM, _back, _home, _home_tab_controls, _icon, _pass_unlock_identity,
    _popup, _result, _rows_of, _storage, _tabs, _wallet, build_common_page_pack,
    conflict, connection_error, dynamic_reward, home, league_change, loading, menu, notice, offer,
    pause, promotion, purchase, race, receipt, reveal, rewards, server_error, solo_result, standings,
)
from .detail_ticket_meter import confirm_detail_count
from .evidence import Control, Observation, PageRead, PageSpec, Risk, assess_risk
from .loot_wallet import page_wallet
from .page_pack import PagePack, merge_page_specs

CLASSIC = "经典系列赛"
_CLOCK = re.compile(r"(?:\d{1,2}天\d{1,2}小时|\d{1,2}小时\d{1,2}分(?:钟)?)")
_CLOSED = re.compile("赛事结束|已结束|未开放|不可用|尚未开始|即将开始|敬请期待|领取|解锁|奖励已就绪")
_CAPTIONS = "最大速度", "加速", "操控性", "氮气"
_FIGURE = re.compile(r"\D?(\d{2,3}[.,]\d{1,2}|[1-6]\d{2})")
_START_AREA = (972, 608, 1240, 693)


def classify_common_popup(ocr_words, *, frame=None, **options):
    """Recheck a word-only veto against the exact row proved by an MP result reader."""
    popup = _classify_popup(ocr_words, frame=frame, **options)
    if (not popup or popup.target or frame is None or not options.get("allow_settlement")
            or popup.reason not in {"forbidden_purchase_no_safe_dismiss", "reward_spend_overlay"}):
        return popup
    obs = Observation(0, 0., frame, tuple(ocr_words))
    if popup.reason == "forbidden_purchase_no_safe_dismiss":
        page = promotion(obs)
        if not page or "领取" not in page.controls or not page.facts.get("blue_award"):
            return popup
    else:
        page = standings(obs)
        if not page or "继续" not in page.controls:
            return popup
    if (len(page.explained) != 1 or page.provisional
            or assess_risk(obs.rows, frame, explained=page.explained).level != Risk.CLEAR):
        return popup
    # Keep the original rows for PageCatalog and the gateway. A second veto still wins.
    remaining = [row for row in obs.rows if row is not page.explained[0]]
    return _classify_popup(remaining, frame=frame, **options)


def matching(obs: Observation):
    """A violet/white patch alone cannot outweigh an identified menu."""
    hit = common_pages.matching(obs)
    if hit is None or hit.facts["matchmaking"]:
        return hit
    if (re.search("车辆选择|选择参与此赛事的车辆|每日赛事|精选奖励|每日车辆战利品", obs.text)
            or obs.once(_tabs) >= 3 or obs.frame is not None and selected_league(obs.frame) is not None):
        return None
    wallet = obs.once(_wallet)
    if (wallet.get("blue_tokens") is not None and wallet.get("coins") is not None
            and (_back(obs) or obs.word({"主页", "返回"}, (0, 0, 1280, 70), anchor="stretch"))):
        return None
    return hit


# Both the mode registry and multiplayer_pages build the shared pack first.
# Preserve its ordering and covers, registering the MP-specific reader in that single slot.
common_pages.COMMON_BASE_PAGES = tuple(
    replace(spec, read=matching) if spec.name == "matching" else spec
    for spec in common_pages.COMMON_BASE_PAGES
)


def _rotating_card(obs: Observation, event: Event):
    """The title of an open rotating series, 'closed' on positive evidence, or None when neither is certain."""
    rows = list(obs.rows)
    entry = locate_entry(rows, event, frame=obs.frame)
    if entry:
        return Control(event.value, entry.point, (160, 40))
    seen = read_hub(rows, frame=obs.frame)
    gone = seen and (event not in seen.centers or card_unavailable(rows, seen.centers[event], frame=obs.frame))
    return "closed" if gone else None


def _occluded_cards(obs, layout, world):
    """Recover only from independent, aligned card labels, never an inferred card ordinal."""
    if (not layout.x_to_canvas(100, "stretch") <= world.x < layout.x_to_canvas(540, "center")
            or common_pages._active_home_tab(obs.frame) not in (None, "home.multiplayer")
            or re.search("车辆选择|选择参与此赛事的车辆|TOUCHDRIVE|比赛结果|比赛奖励|结算|确定|取消", obs.text)
            or assess_risk(obs.rows, obs.frame).level != Risk.CLEAR
            or obs.once(_popup) or obs.once(_result).confirmed or garage(obs)):
        return None
    words = obs.evidence.words
    # Trial is a title. Weekend may show its badge, its subtitle, or both.
    trial = only(w for w in words if w.score >= .90 and w.text in TRIAL_TITLES
                 and 215 <= w.x - world.x <= 380 and 15 <= world.y - w.y <= 65)
    weekend = only(w for w in words if w.score >= .90 and w.text in SUBTITLES[Event.WEEKEND]
                   and 215 <= w.x - world.x <= 720 and abs(w.y - world.y) <= 20)
    badge = only(w for w in words if w.score >= .90 and w.text == Event.WEEKEND.value
                 and 215 <= w.x - world.x <= 720 and 15 <= world.y - w.y <= 300)
    if weekend and badge and abs(weekend.x - badge.x) > 45:
        return None
    weekend = weekend or badge
    if trial and weekend and weekend.x - trial.x < 215:
        return None
    if not (trial or weekend or any(w.score >= .90 and w.text in {"联赛", "段位", "里程碑"}
                                    and abs(w.x - world.x) <= 60 and 80 <= world.y - w.y <= 310 for w in words)):
        return None
    cards = {}
    for name, hit in ((CLASSIC, world), (Event.TRIAL.value, trial), (Event.WEEKEND.value, weekend)):
        if hit:
            unavailable = card_unavailable(obs.rows, hit.x, frame=obs.frame)
            cards[name] = "closed" if unavailable else Control(name, hit.point, (160, 40))
    return cards


def hub(obs: Observation):
    """Multiplayer hub showing Classic World Series and weekly rotating cards."""
    layout = layout_of_frame(obs.frame)
    area = layout.bounds_ltrb_to_canvas
    if obs.once(_tabs) < 3:
        return None
    words = obs.evidence
    series_word = only(w for w in words.region(area((60, 380, 1240, 500), "stretch", v_anchor="center"), .90)
                       if w.text == "世界系列赛")
    if not series_word:
        return None
    column = [w for w in words.words if abs(w.x - series_word.x) <= 60 and w.y < series_word.y]
    title = only(w for w in column if 19 <= series_word.y - w.y <= 55 and w.score >= .90)
    if not title or title.text.isdigit():
        cards = _occluded_cards(obs, layout, series_word)
        if not cards:
            return None
        title = series_word
    else:
        clock = only(w for w in column if _CLOCK.fullmatch(w.text) and series_word.y - w.y >= 300)
        closed = any(_CLOSED.search(w.text) for w in words.words
                     if abs(w.x - series_word.x) <= 120 and series_word.y - 390 <= w.y <= series_word.y + 110)
        cards = {CLASSIC: "closed" if closed else Control(CLASSIC, title.point, (160, 40)) if clock else None}
        cards.update({event.value: _rotating_card(obs, event) for event in Event})
    shut = tuple(name for name, card in cards.items() if card == "closed")
    controls = {
        **duel_controls(obs),
        **_home_tab_controls(obs, exclude=("多人",)),
        **{name: card for name, card in cards.items() if isinstance(card, Control)},
    }
    from .weekend_pages import detect_weekend_hub_claim

    claim_info = detect_weekend_hub_claim(obs) if Event.WEEKEND.value in shut else None
    facts = dict(obs.once(_wallet), closed=shut)
    if claim_info is not None:
        facts["weekend_claim_ready"] = True
        facts["weekend_claim_point"] = claim_info["point"]
    # A phone crop can still identify the hub while clipping the tab or a card clock.
    incomplete = layout.is_ultrawide and (cards[CLASSIC] is None or any(
        cards.get(event.value) is None and any(s in obs.text for s in SUBTITLES[event]) for event in Event))
    return PageRead((title.text, title.point[0] // 12, CLASSIC in shut), facts, controls, prefer_full_ocr=incomplete)


def lobby(obs: Observation, root: Path | None = None):
    seen = read_mp_lobby_status(obs.rows, frame=obs.frame, bundle_root=root)
    if not seen.on_intro_screen or "TOUCHDRIVE" in obs.text:
        return None
    start = obs.button({"开始"}, (972, 608, 1190, 693), **RIGHT_BOTTOM)
    league = seen.league.label if seen.league else None
    facts = dict(obs.once(_wallet), series=CLASSIC, league=league, rating=seen.rating,
                 milestone=seen.milestone_score, rank=seen.rank_position)
    return PageRead((league, seen.rating, seen.milestone_score), facts,
                    {**_back(obs), **_home(obs, root),
                     **({"选车": Control("开始", start.point, start.size, navigates=True)} if start else {})})


def series(obs: Observation, root: Path | None = None):
    """The introduction of a rotating series. Its car list is opened by the session that also reads it."""
    for event in Event:
        seen = read_event_lobby(obs.rows, obs.frame, event) if any(s in obs.text for s in SUBTITLES[event]) else None
        if seen:
            facts = dict(obs.once(_wallet), series=event.value, title=seen.title, league=seen.label,
                         raw_league=seen.league, unranked=seen.unranked, rating=seen.rating,
                         milestone=seen.milestone_score, rank=seen.rank_position)
            return PageRead((event.value, seen.title, seen.label, seen.rating, seen.milestone_score),
                            facts, {**_back(obs), **_home(obs, root)})
    return None


def garage(obs: Observation, root: Path | None = None):
    if obs.frame is None or re.search(r"辅助车任务|恭喜|获得了这些奖励|进口零件|史诗卡牌", obs.text):
        return None
    from .car_picker.trial_vision import is_trial_garage_frame

    is_trial, active_tier = is_trial_garage_frame(obs.frame, obs.evidence)
    if is_trial:
        return PageRead(("trial", active_tier), dict(obs.once(_wallet), league=active_tier, trial_garage=True),
                        {**_back(obs), **_home(obs, root)})
    from .car_picker.scroll_driver import favorite_heart, view_pending
    league = selected_league(obs.frame) if obs.once(_tabs) < 3 else None
    if league is None or not (re.search("车辆选择|选择参与此赛事的车辆", obs.text) or favorite_heart(obs.frame)):
        return None
    return PageRead((league.label,), dict(obs.once(_wallet), league=league.label, view_pending=view_pending(obs.frame)),
                    {**_back(obs), **_home(obs, root)})


def _local_detail_rows(frame, read_part, area, anchor: str, v_anchor: str) -> list[dict]:
    if not read_part or not hasattr(frame, "shape"):
        return []
    h, w = frame.shape[:2]
    l, t, r, b = layout_of_frame(frame).bounds_ltrb_to_canvas(area, anchor, v_anchor=v_anchor)
    cl, ct, cr, cb = max(0, round(l)), max(0, round(t)), min(w, round(r)), min(h, round(b))
    if cr - cl < 8 or cb - ct < 8:
        return []
    found = list(read_part(frame, (cl, ct, cr - cl, cb - ct)) or ())
    # Keep local price evidence for the button veto, even when the full-frame read missed it.
    return found if area == _START_AREA or assess_risk(found, frame).level is Risk.CLEAR else []


def _score(obs: Observation, read_part=None):
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((840, 108, 1050, 175), "right", v_anchor="top")
    pieces = [w for w in obs.evidence.region(area, .60) if any(c.isdigit() for c in w.text)]
    whole = detail_identity(obs.rows, frame=obs.frame)[1]
    layout = layout_of_frame(obs.frame)
    # A gold thousands digit may overlap a spurious leading 1 on the trailing digits.
    prefix = only(w for w in pieces if re.fullmatch(r"[1-5][,.:：]?", w.text))
    tail = only(w for w in pieces if w is not prefix)
    split = whole and whole >= 1000 and prefix and tail and 0 < tail.x-prefix.x <= tail.width and abs(prefix.y-tail.y) < tail.height/2
    weak = whole and layout.is_ultrawide and layout.safe_inset_left and len(pieces) == 1 and pieces[0].score < .94
    if whole and not weak and not split and not (whole < 1000 and len(pieces) > 1):
        return whole
    if read_part and (local := _local_detail_rows(obs.frame, read_part, (840, 112, 1050, 168), "right", "top")):
        if split:
            value = (detail_score_field(obs.frame, local) or (None,))[0]
            return value if value == int(prefix.text[0])*1000 + whole % 1000 else None
        if weak:
            return (detail_score_field(obs.frame, local) or (whole,))[0]
        if local_whole := detail_identity(local, frame=obs.frame)[1]:
            return local_whole
    if weak or split:
        return None if split else whole
    line_area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((938, 128, 1040, 153), "right", v_anchor="top")
    text = "".join(w.text for w in sorted(obs.evidence.region(line_area, .80), key=lambda w: w.x))
    return int(text.replace(",", "").replace(".", "")) if re.fullmatch(r"\d[,.]\d{3}", text) else None


def _figures(obs: Observation) -> tuple[str, ...] | None:
    scale, found = layout_of_frame(obs.frame).canvas_height / 720, []
    words = [w for w in obs.evidence.words if w.score >= .80]
    if not any(w.text in _CAPTIONS for w in words):
        name = position_title(obs.rows)
        return (name,) if len(name) >= 4 and _score(obs) else None
    for caption in _CAPTIONS:
        name = only(w for w in words if w.text == caption)
        value = name and only(m[1].replace(",", ".") for w in words if 0 < w.x - name.x < 300 * scale and abs(w.y - name.y) < 20 * scale
                              and (m := _FIGURE.fullmatch(w.text))
                              and (not m[1].isdigit() or caption == "最大速度" and 150 <= int(m[1]) <= 600))
        if not value:
            return None
        found.append(value)
    return tuple(found)


def _normalize_zero_start_rows(layout, rows, zero_box: tuple[int, int, int, int]):
    """Normalize split or merged '开始' + '[ticket] 0' rows only inside a template-verified start_zero badge."""
    bx0, by0, bx1, by1 = layout.bounds_ltrb_to_canvas(
        (972 if layout.is_ultrawide else 1020, 598 if layout.is_ultrawide else 606, 1215, 690), "right", v_anchor="bottom"
    )
    zx, zy, zw, zh = zero_box
    clean: list[dict] = []
    saw_start = False
    for word in rows:
        box = word.get("box") or ()
        if len(box) != 4:
            clean.append(word)
            continue
        cx, cy = box[0] + box[2] / 2.0, box[1] + box[3] / 2.0
        text = compact(str(word.get("text", "")))
        if bx0 < cx < bx1 and by0 < cy < by1 and text:
            if (re.search(r"[1-9¥￥$€£元円+＋]", text) or PRICE_OR_CONFIRMATION.search(text.upper())
                    or SPEND.search(text.upper())):
                return None
            if (re.fullmatch(r"开始(?:[^0-9A-Za-z\u4e00-\u9fff]|[今令又A小全人合会食])?[0oO]?", text)
                    and word.get("confidence", 0) >= .60):
                if saw_start or abs(cy - (zy + zh / 2)) > zh * .55 or not zx - 2 * zw <= cx <= zx + zw * .5:
                    return None
                saw_start = True
                clean.append(dict(word, text="开始"))
                continue
            if (re.fullmatch(r"(?:[^0-9A-Za-z\u4e00-\u9fff]|[今令又A小全人合会食])?[0oO]|[今令又A小全人合会食]", text)
                    and (zx - 12 <= cx <= zx + zw + 12 and zy - 12 <= cy <= zy + zh + 12)):
                continue
            return None
        clean.append(word)
    return tuple(clean) if saw_start else None


def _zero_badge(frame, images: Path, layout):
    """Fit the ticket at the safe-area and panel scales. Never infer a zero from an absent price."""
    from ..viewport import REF_WIDTH, template_scales
    from ..vision import AmbiguousTemplate, best_template_peak

    directory = images / "daily_loot"
    left = max(layout.active_left, layout.safe_inset_left)
    right = min(layout.active_right, layout.canvas_width - layout.safe_inset_right)
    safe = (right - left) / REF_WIDTH
    outer = layout.active_width / REF_WIDTH
    scales = template_scales(layout.canvas_height, rounded=True)
    if layout.is_ultrawide:
        scales = tuple(dict.fromkeys((1., safe, outer, (safe + outer) / 2, outer ** .5)))
    area = layout.bounds_ltrb_to_canvas((1020, 590, 1225, 700), "right", v_anchor="bottom")
    threshold = .88 if layout.is_tall else .92
    base = _scaled_template(directory, "start_zero", 1.)
    if base is None:
        return None
    samples = ((s, _scaled_template(directory, "start_zero", s)) for s in scales if .85 <= s <= 1.5)
    try:
        peak = best_template_peak(frame, area, base, samples, unique_above=threshold, include_edge=True)
    except AmbiguousTemplate:
        return None
    return peak if peak is not None and peak.score >= threshold else None


def _zero_digit(frame, images: Path, peak) -> bool:
    """Check the digit at the scale and offset of the badge. Its ticket icon alone is ambiguous."""
    import cv2

    x, y, width, height = peak.box
    template = _scaled_template(images / "daily_loot", "start_zero", peak.scale)
    left = round(width * .66)
    digit = frame[y:y + height, x + left:x + width]
    expected = template[:, left:]
    if digit.shape != expected.shape or not digit.size:
        return False
    gray = cv2.cvtColor(digit, cv2.COLOR_BGR2GRAY)
    model = cv2.cvtColor(expected, cv2.COLOR_BGR2GRAY)
    # A zero has one enclosed counter. Bright sweeps and missing ink must wait for a new frame.
    if gray.std() < 26 or cv2.matchTemplate(gray, model, cv2.TM_CCOEFF_NORMED).item() < .89:
        return False
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    contours, links = cv2.findContours(ink, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    holes = [c for i, c in enumerate(contours) if links[0, i, 3] >= 0 and cv2.contourArea(c) > ink.size*.035]
    return len(holes) == 1 and cv2.matchTemplate(digit, expected, cv2.TM_CCOEFF_NORMED).item() >= .89


def _zero_fields(frame, peak, read_line):
    """Independently read the label and ticket digit, using the measured badge scale."""
    x, y, w, h = peak.box
    label = (x-round(.94*w), y+round(.12*h), round(.94*w), round(.72*h))
    number = (x+round(.66*w), y+round(.20*h), round(.32*w), round(.51*h))
    if not read_line:
        return True  # Reader-less catalogs describe clean offline reference images only.
    word = only(read_line(frame, label) or ())
    if not word or confidence(word) < .90 or compact(word.get("text")) != "开始":
        return False
    try:
        digit = only(read_line(frame, number, model="english_v4") or ())
    except TypeError:
        digit = only(read_line(frame, number) or ())
    return bool(digit and compact(digit.get("text")) == "0" and confidence(digit) >= .85
                and tuple(digit.get("box") or ()) == number and tuple(word.get("box") or ()) == label)


def _zero_safe(obs, peak):
    if obs.once(navigation_modal):
        return False
    x, y, w, h = peak.box
    left, top = x-round(1.8*w), y-round(.25*h)
    right, bottom = x+round(1.85*w), y+round(1.25*h)
    if (box := capture_overlay(obs.frame)) and box[0] < right and box[2] > left and box[1] < bottom and box[3] > top:
        return False
    if any(re.search(r"[1-9¥￥$€£]|广告|支付|消耗|购买|蓝币", word.text)
           for word in obs.evidence.region((left, top, right, bottom), 0)):
        return False
    return not has_blue_token_pixels(obs.frame, (left, top, right-left, bottom-top),
                                     step_x=3, step_y=3, min_hits=5)[0]


def _ticket_face_safe(obs, layout, normalized):
    """Only the measured ticket digit may disappear from the label. Check the whole start face."""
    if not normalized or obs.once(navigation_modal):
        return False
    x, y, r, b = layout.bounds_ltrb_to_canvas(_START_AREA, "right", v_anchor="bottom")
    cover = capture_overlay(obs.frame)
    if cover and cover[0] < r and cover[2] > x and cover[1] < b and cover[3] > y:
        return False
    if any(re.search(r"\d|[¥￥$€£元円]|支付|购买|蓝币|充值|广告|消费|补充", w.text)
           for w in replace(obs, rows=tuple(normalized)).evidence.region((x, y, r, b), 0)):
        return False
    return not has_blue_token_pixels(obs.frame, (x, y, r-x, b-y), step_x=2, step_y=2, min_hits=5)[0]


def _start(obs: Observation, images: Path | None, read_line=None):
    """The printed Start, the tickets it takes, and the rows without their verified ticket number."""
    layout = layout_of_frame(obs.frame)
    zero_verified = False
    price, rows = ticket_cost(obs.frame, images / "daily_events", True) if images else None, obs.rows
    if price:
        rows = verified_start_rows(layout, obs.rows, price)
        if not _ticket_face_safe(obs, layout, rows):
            return None, price, obs.rows, False
    elif images and obs.frame is not None:
        peak = _zero_badge(obs.frame, images, layout)
        if peak is not None:
            normalized = _normalize_zero_start_rows(layout, obs.rows, peak.box)
            zero_verified = bool(normalized is not None and _zero_digit(obs.frame, images, peak)
                                 and _zero_safe(obs, peak) and _zero_fields(obs.frame, peak, read_line))
            rows = normalized or verified_start_rows(layout, obs.rows, 0) or obs.rows
    clean_obs = obs if rows is obs.rows else replace(obs, rows=tuple(rows))
    if not price and any(re.search(r"\d", w.text) for w in clean_obs.evidence.region(
            layout.bounds_ltrb_to_canvas(_START_AREA, **RIGHT_BOTTOM), 0)):
        return None, price, rows, False
    plain = clean_obs.button({"开始", "开始比赛", "PLAY"}, _START_AREA, **RIGHT_BOTTOM)
    threshold = .50 if price in (1, 2) else .65
    return plain or clean_obs.button({"开始"}, _START_AREA, threshold=threshold, **RIGHT_BOTTOM), price, rows, zero_verified


def _detail_button(obs, images, read_line, read_part, original):
    """Replace stale button boxes only. Neither OCR pass may erase a price or spending cue."""
    layout = layout_of_frame(obs.frame)
    l, t, r, b = layout.bounds_ltrb_to_canvas(_START_AREA, **RIGHT_BOTTOM)
    def inside(row):
        p = center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
        return p and l <= p[0] < r and t <= p[1] < b
    def label(rows):
        return "".join(compact(w["text"]) for w in sorted(filter(inside, rows), key=lambda w: w["box"][0]))
    old = label(obs.rows)
    start, price, rows, zero = _start(obs, images, read_line)
    # Match the interior checked by read_mp_detail_status, excluding the angled button edges.
    left, top, width, height = layout.roi_xywh_to_canvas(MP_DETAIL_PLAY_BTN_ROI_720P, **RIGHT_BOTTOM)
    roi = x, y, w, h = left + 20, top + 7, width - 50, height - 19
    blue, green, red = original.frame[y:y+h, x:x+w, :3].transpose(2, 0, 1)
    white = not zero and blue.size and ((green >= 235) & (red >= 215) & (blue >= 175)).mean() >= .15
    retry = (noisy := any(ch in old for ch in "!！😂😄")) or not start or (white and not price)
    more = _local_detail_rows(obs.frame, read_part, _START_AREA, "right", "bottom") if retry else []
    fresh = label(more)
    blocked = None, price, obs.rows, False, False, "currency_guard:price_on_play_button"
    step, hits = (2, 5) if start and not price and old in ("开始", "开始比赛", "PLAY") else (1, 1)
    if (has_blue_token_pixels(original.frame, roi, step_x=step, step_y=step, min_hits=hits)[0]
            or more and assess_risk(more, obs.frame).level is not Risk.CLEAR):
        return blocked
    if unsafe_button_text(old) or unsafe_button_text(fresh):
        return blocked
    if price and white and start and any(inside(w) and confidence(w) < .65 for w in obs.rows):
        start = None
    outside = tuple(w for w in obs.rows if not inside(w)) if retry or white else obs.rows
    if fresh and (not re.search(r"\d", old) or re.search(r"\d", fresh)):
        if (not re.fullmatch(rf"(?:开始{TICKET_ICON}?[012!！]?|开始比赛|PLAY|[012]?|开|始)", old)
                or noisy and not re.fullmatch(rf"开始{TICKET_ICON}?[12!！]", fresh)
                or re.search(r"\d", old) and re.findall(r"\d", old) != re.findall(r"\d", fresh)):
            return blocked
        start, price, rows, zero = _start(replace(obs, rows=outside + tuple(more)), images, read_line)
        old = fresh
    if white and (not price or not start) and re.fullmatch(rf"(?:开始{TICKET_ICON}?)+[12]", old):
        if ((not price or old.endswith(str(price))) and _ticket_face_safe(original, layout, outside)
                and ((green >= 215) & (red >= 170) & (green >= blue)).mean() >= .65):
            return None, price, outside, False, True, None
    return start, price, rows, zero, False, None


def _pulsing(frame, start: Control | None) -> bool:
    if start is None or play_pulse(frame, start.point):
        return start is not None
    x, y = start.point
    b, g, r = (frame[y - 15:y + 15, x - 54:x + 54, i].astype(float) for i in range(3))
    on_the_way = (b >= 26) & (b < 230) & (g >= 238) & (abs(r - 195 - (b - 18) * 60 / 237) <= 12)
    return bool(on_the_way.size and on_the_way.mean() >= .35)


def _detail_italic_fuel_rows(obs: Observation, seen, start: Control | None, read_part) -> list:
    """Verify an italic-slash fuel fraction (e.g. ``7/7`` or ``7/8``) via pixel slant + local crop."""
    read_roi = partial(read_part, obs.frame) if read_part is not None else None
    return _italic_fuel_rows(obs.frame, obs.rows, seen, read_roi, pulse=_pulsing(obs.frame, start))


def _fuel(obs: Observation, seen, start: Control | None, images: Path | None, read_part) -> list:
    if seen.blocked_reason or (start and not seen.play_button_text):
        return blocked_fuel_rows(obs, layout_of_frame(obs.frame), read_part)
    if images and art(obs.frame, images / "daily_loot", "full6", layout_of_frame(obs.frame).bounds_ltrb_to_canvas(
            (500, 630, 595, 696), "center", v_anchor="bottom"), .993):
        box = layout_of_frame(obs.frame).roi_xywh_to_canvas((519, 647, 52, 33), "center", v_anchor="bottom")
        return [dict(text="6/6", confidence=1.0, box=list(box))]
    rows = detail_fuel_rows(obs.frame, obs.rows, partial(read_part, obs.frame), detail=seen,
                            pulse=_pulsing(obs.frame, start)) if read_part else []
    return rows or _detail_italic_fuel_rows(obs, seen, start, read_part)


def _tickets(obs: Observation, images: Path, read_line, read_part) -> int | None:
    where = obs.frame, obs.rows, images / "daily_events"
    line, part = (read and partial(read, obs.frame) for read in (read_line, read_part))
    left = tickets(*where, True, reread=part, read_line=line)
    if left is None and confirm_full_detail_meter(*where, line, previous=10):
        left = 10
    return confirm_detail_count(obs, images, left, read_line)


def _is_duel_defense(obs: Observation) -> bool:
    text = obs.text
    return ("自动选车" in text or "会选择你性能分最高的五辆车" in text
            or ("资格赛" in text and "更换车辆" in text))


def detail(obs: Observation, *, root: Path | None = None, read_line=None, read_part=None):
    if obs.frame is None or "TOUCHDRIVE" not in obs.text or obs.once(_result).confirmed or _is_duel_defense(obs):
        return None
    images = image_folder(root) if root else None
    original, obs = obs, obs.once(menu_observation)
    if original is not obs and images and ticket_cost(original.frame, images / "daily_events", True):
        obs = original
    start, price, rows, zero_verified, shimmer, veto = _detail_button(obs, images, read_line, read_part, original)
    status = partial(read_mp_detail_status, obs.frame, require_verified_fuel=True, allow_pulse=price is None)
    seen = status(rows)
    if seen.touchdrive_on is None and read_part and not seen.blocked_reason:
        if more_td := _local_detail_rows(obs.frame, read_part, (780, 606, 968, 700), "right", "bottom"):
            rows = tuple(add_rows(list(rows), more_td))
            seen = status(rows)
    if seen.touchdrive_on is None:
        return None
    if (seen.fuel_cur is None and seen.blocked_reason not in ("spend_prompt", "currency_guard:blue_token_on_play_button", "conflicting_fuel")
            and (more := _fuel(obs, seen, start, images, read_part))):
        seen = status([*rows, *more])
    score, figures = _score(obs, read_part), _figures(obs)
    usable = start is not None and not seen.blocked_reason and bool(seen.fuel_cur)
    ticket_lit = price in (1, 2) and seen.play_button_lit and not seen.play_button_text
    playable = bool(usable and (seen.playable or ticket_lit))
    provisional = bool(price and read_line is None and read_part is None)
    prescribed = "规定车辆" in obs.text
    ticket_cnt = None
    if price and not provisional:
        ticket_cnt = (tickets(obs.frame, obs.rows, images / "daily_events", True) if prescribed
                      else _tickets(obs, images, read_line, read_part))
    wallet = dict(obs.once(_wallet))
    if (not read_line and not layout_of_frame(obs.frame).is_ultrawide and read_part and usable and None in wallet.values()
            and (more_wallet := _local_detail_rows(obs.frame, read_part, (636, 8, 998, 60), "right", "top"))):
        wallet = parse_top_bar_currencies(add_rows(list(obs.rows), more_wallet), frame=obs.frame)
    wallet = page_wallet(obs, wallet, read_line)
    facts = dict(wallet, fuel=seen.fuel_cur, tank=seen.fuel_max, touchdrive=seen.touchdrive_on,
                 score=score, figures=figures, price=price, tickets=ticket_cnt, playable=playable,
                 zero_ticket_verified=zero_verified,
                 blocked=veto or seen.blocked_reason,
                 pulse=not seen.blocked_reason and (shimmer or bool(usable and not playable and _pulsing(obs.frame, start))))
    offered = playable and not price and start.label in ("开始", "开始比赛", "PLAY")
    facts["start_lit"] = offered and start_lit(original, start)
    facts["pulse"] |= offered and not facts["start_lit"] and assess_risk(original.rows, original.frame).level == Risk.CLEAR
    controls = {**_back(obs), **_home(obs, root)}
    if offered and (zero_verified or facts["start_lit"]):
        controls["发车"] = start
    elif playable and price in (1, 2) and start.label in ("开始", "开始比赛", "PLAY"):
        controls["票券发车"] = start
    # Cutout crops can turn the four stats into a truncated title between picker and launch.
    layout = layout_of_frame(obs.frame)
    full = prescribed or (not price and layout.is_ultrawide and layout.safe_inset_left)
    core = (seen.fuel_cur, seen.fuel_max, seen.touchdrive_on)
    identity = (*core, "event", price) if price in (1, 2) else (*core, score, figures, price)
    return PageRead(identity, facts, controls, provisional=provisional, prefer_full_ocr=bool(full))


def build_car_detail_page_pack(root: Path | None = None, read_line=None, read_part=None) -> PagePack:
    """Shared car-detail launch screen used by both multiplayer and daily event modes."""
    car = partial(detail, root=root, read_line=read_line, read_part=read_part)
    return PagePack("car_detail", (PageSpec("detail", car, covers=frozenset({"menu"})),),
                    "Single-car detail page with verified fuel, TouchDrive, and Start button")


def build_multiplayer_page_pack(root: Path | None = None) -> PagePack:
    pages = (
        *build_portal_page_pack(root).pages,
        PageSpec("hub", hub, covers=frozenset({"home", "menu"}), rotating=True),
        PageSpec("garage", partial(garage, root=root), covers=frozenset({"menu"}), rotating=True),
        PageSpec("lobby", partial(lobby, root=root), covers=frozenset({"menu"}), rotating=True),
        PageSpec("series", partial(series, root=root), covers=frozenset({"lobby", "menu"}), rotating=True),
    )
    return PagePack("multiplayer", pages, "Multiplayer hub, lobbies, and car garage")


_CANONICAL_MP_ORDER: tuple[str, ...] = (
    "home", "hub", "garage", "menu", "matching", "loading", "race", "standings", "solo_result",
    "rewards", "offer", "triple_offer", "league_change", "conflict", "connection_error", "server_error", "pause",
    "purchase", "notice", "detail", "receipt", "reveal", "lobby", "series", "promotion", "weekend_reward_card",
    "dynamic_reward",
)


def multiplayer_pages(root: Path | None = None, read_line=None, read_part=None) -> tuple[PageSpec, ...]:
    from .weekend_pages import build_weekend_rewards_page_pack
    merged = {spec.name: spec for spec in merge_page_specs((
        build_common_page_pack(root=root, read_line=read_line),
        build_car_detail_page_pack(root=root, read_line=read_line, read_part=read_part),
        build_multiplayer_page_pack(root=root),
        build_weekend_rewards_page_pack(root=root, read_line=read_line),
    ))}
    ordered = [merged.pop(name) for name in _CANONICAL_MP_ORDER if name in merged]
    return tuple(ordered + list(merged.values()))


__all__ = [
    "CLASSIC", "CONTINUE_AREA", "RIGHT_BOTTOM", "_back", "_home", "_home_tab_controls", "_icon",
    "_pass_unlock_identity", "_popup", "_result", "_rows_of", "_storage", "_tabs", "_wallet",
    "build_car_detail_page_pack", "build_common_page_pack", "build_multiplayer_page_pack",
    "classify_common_popup", "conflict", "connection_error", "detail", "dynamic_reward", "garage", "home",
    "hub", "league_change", "loading", "lobby", "matching", "menu", "multiplayer_pages", "notice", "offer",
    "pause", "promotion", "purchase", "race", "receipt", "reveal", "rewards", "series", "server_error",
    "solo_result", "standings",
]
