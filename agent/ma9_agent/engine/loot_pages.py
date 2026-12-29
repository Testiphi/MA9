"""Daily Events gallery, Loot hub and Loot garage controls with page-local risk proofs."""
from __future__ import annotations

from dataclasses import replace
from functools import partial
from pathlib import Path
import re

import cv2

from ..daily_event_screen import (
    _scaled_template, gallery, gallery_reward_caption, gallery_ticket, image_folder,
    locate_loot_tile_points, loot_badge_ocr_frame, loot_zero_review, match as match_art,
    read_loot_zero, selected_claim_tile, selected_loot, template_peak, ticket_edge_label, timed_centers,
)
from ..garage_ticket_timer import without_ticket_refill_timer
from ..mp_classic_screen import selected_league
from ..screen_evidence import compact, only
from ..screen_risk import (
    PRICE_OR_CONFIRMATION, SPEND, auto_claim_footnote_rows, daily_loot_bg_risk_rows,
    garage_logo_rows, risk_words, spend_text, store_grid,
)
from ..viewport import capture_overlay, layout_of_frame
from .common_pages import RIGHT_BOTTOM, _back, _home, _icon, _result, _tabs, _wallet
from .evidence import Control, Observation, PageCatalog, PageRead, PageSpec, Risk, assess_risk
from .loot_wallet import page_wallet
from .gallery_semantics import (
    carousel_slots, entry_control, footer_faces, gallery_context, loot_heading,
    loot_clock, passive_reward_row, safe_loot_preview, unlabelled_carousel,
)
from .loot_menu_proofs import passive_pass_note, ticket_pictogram
from .loot_ticket_policy import TICKETS_PER_RACE, conflicting_cost
from .menu_evidence import button_risk, hub_ticket_conflict, menu_observation, navigation_modal
from ..vision import AmbiguousTemplate
from .page_pack import PagePack
from .resource_pack import ResourceResolver

def _removed_rows(original: tuple[dict, ...], filtered: list[dict] | tuple[dict, ...]) -> list[dict]:
    kept_ids = {id(r) for r in filtered}
    return [r for r in original if id(r) not in kept_ids]


def _uw_left_bounds(layout, rect: tuple[int, int, int, int], *, v_anchor: str = "top") -> tuple[int, int, int, int]:
    """Keep ultrawide left-anchored search left edge compatible with safe_inset_left=0..80."""
    l, t, r, b = layout.bounds_ltrb_to_canvas(rect, "left", v_anchor=v_anchor)
    if layout.is_ultrawide:
        l = min(max(0, layout.active_left + rect[0]), l)
    return l, t, r, b


def _overlap(a, b) -> bool:
    return bool(a and a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1])


def _covered_claim_guide(obs: Observation, directory: Path, layout) -> bool:
    """Identify the tutorial by its panel and highlighted gallery control when the dock covers the heading."""
    frame = obs.frame
    cover = capture_overlay(frame)
    featured = layout.bounds_ltrb_to_canvas((1090, 190, 1240, 260), "right", v_anchor="center")
    claim = obs.word("领取", (556, 634, 724, 699), anchor="center", v_anchor="bottom", threshold=.95)
    hint = obs.word("可领取", (450, 380, 823, 447), anchor="center", v_anchor="center", threshold=.95)
    if (not _overlap(cover, featured) or not hint or not claim or not gallery_ticket(frame, directory)
            or obs.once(navigation_modal)):
        return False
    area = layout.bounds_ltrb_to_canvas((260, 340, 1020, 485), "center", v_anchor="center")
    claim_area = layout.bounds_ltrb_to_canvas((556, 634, 724, 699), "center", v_anchor="bottom")
    x, y = claim.point
    patch = frame[y-11:y+11, x-35:x+35]
    gold = cv2.inRange(patch, (0, 180, 225), (140, 255, 255))
    if (_overlap(cover, area) or _overlap(cover, claim_area)
            or not gold.size or float((gold > 0).mean()) < .7):
        return False
    # The ultrawide tutorial stretches the existing artwork differently by axis.
    scales = tuple((sx, sy) for sx in (1.14, 1.16, 1.18) for sy in (1.2, 1.22, 1.24))
    hit = template_peak(frame, directory, "claim_guide", area, scales=scales, unique_above=.95)
    return bool(hit and hit.score >= .95 and max(abs(a-b) for a, b in zip(hit.center, hint.point)) <= 12)


def _is_dimmed_claim_guide(obs: Observation, images: Path | None, layout) -> bool:
    if obs.frame is None or obs.once(navigation_modal) or _gallery_prompt(obs):
        return False
    if "精选奖励" not in obs.text:
        return bool(images is not None and layout.is_ultrawide
                    and _covered_claim_guide(obs, images / "daily_events", layout))
    if images is not None and match_art(
        obs.frame, images / "daily_events", "claim_guide",
        layout.bounds_ltrb_to_canvas((350, 359, 930, 478), "center", v_anchor="center"), .95,
    ):
        return True
    hint = obs.word("可领取", (350, 340, 930, 490), anchor="center", v_anchor="center", threshold=.80)
    return bool(hint and (hint.score >= .85 or obs.word(
        "领取", (556, 634, 724, 699), anchor="center", v_anchor="bottom", threshold=.95)))


def _loot_images(root: Path | None, data_root: Path | None = None):
    if root is None:
        return None
    if data_root is None and not (Path(root) / "overrides").exists():
        return image_folder(root)
    return ResourceResolver(root, data_root).image_dir()


def _call_zero_line(read_line, frame, roi):
    try:
        return read_line(frame, roi, model="english_v4")
    except TypeError:
        return read_line(frame, roi)


def _uw_loot_zero_review(frame, rest_rows: list[dict], daily_dir: Path, read_line) -> tuple[int, int] | None:
    """720p (16:9 & ultrawide) zero-ticket gallery badge proof via dual template + concentric ring + dual OCR."""
    layout = layout_of_frame(frame)
    if frame.shape[0] > 730:
        return None
    if risk_words(rest_rows) or store_grid(rest_rows, frame=frame) or PRICE_OR_CONFIRMATION.search(spend_text(rest_rows, frame=frame)):
        return None
    fh, fw = frame.shape[:2]
    b_thr = .80 if layout.is_ultrawide else .90
    try:
        art = template_peak(frame, daily_dir, "promo_loot_card", (60, 440, fw - 60, fh - 10), unique_above=.88)
        if not art or art.score < .94:
            return None
        cx, cy = art.center
        if not (120 <= cx <= fw - 130) or not any(abs(x - cx) <= 6 for x in timed_centers(frame)):
            return None
        sc = art.scale
        area = (cx + 22, cy - round(104 * sc), cx + round(102 * sc), cy - 42)
        badge = template_peak(frame, daily_dir, "promo_loot_zero", area, unique_above=b_thr)
        icon = template_peak(frame, daily_dir, "promo_free_ticket", area, unique_above=b_thr)
    except Exception:
        return None
    if (not badge or badge.score < b_thr or not icon or icon.score < b_thr
            or max(abs(a - b) for a, b in zip(badge.center, icon.center)) > 2):
        return None
    bx, by, bw, bh = badge.box
    roi = (bx + round(.52 * bw), by + round(.05 * bh), round(.35 * bw), round(.87 * bh))
    l, t, rw, rh = roi
    patch = frame[t:t + rh, l:l + rw, :3]
    if patch.shape != (rh, rw, 3):
        return None
    mask = (patch.min(axis=2) > 135).astype("uint8")
    contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    ids = [i for i, c in enumerate(contours) if cv2.contourArea(c) > 2]
    if len(ids) != 2 or hierarchy[0, ids[1], 3] != ids[0]:
        return None
    dealiased = loot_badge_ocr_frame(frame, badge.box)
    orig_lines = _call_zero_line(read_line, frame, roi)
    deal_lines = _call_zero_line(read_line, dealiased, roi)
    def _is_zero(lines, min_conf: float) -> bool:
        return (len(lines) == 1 and not risk_words(lines) and str(lines[0].get("text", "")).strip() == "0"
                and float(lines[0].get("confidence", 0.0)) >= min_conf)
    if _is_zero(orig_lines, .85) and _is_zero(deal_lines, .90):
        return (cx, cy)
    return None


def _resolve_loot_tile(obs: Observation, images: Path | None, promo_explained: list[dict],
                       read_line) -> tuple[tuple[int, int] | None, dict]:
    """Legacy offline cost probe. Never used to navigate the live gallery."""
    if images is None:
        return None, {}
    daily_dir = images / "daily_events"
    tile_diag: dict = {}
    tiles = locate_loot_tile_points(obs.frame, obs.rows, daily_dir, diag=tile_diag)
    if len(tiles) == 1:
        return tiles[0], tile_diag
    if not tiles and tile_diag.get("card_hit") and tile_diag.get("zero_badge") and read_line is not None:
        cost_text = tile_diag.get("cost_text")
        skip_ids = {id(r) for r in promo_explained}
        rest_rows = [r for r in obs.rows if id(r) not in skip_ids]
        review = loot_zero_review(obs.frame, rest_rows, daily_dir, cost_text)
        if review is not None:
            point, box = review
            if read_loot_zero(obs.frame, box, lambda roi: _call_zero_line(read_line, obs.frame, roi),
                              split_edge=ticket_edge_label(cost_text)):
                tile_diag["zero_review"] = True
                return point, tile_diag
        # The digit crop alone cannot resolve conflicting fares. Python 3.10 omits 两 from isnumeric().
        numerals = "".join(c for c in compact(cost_text) if c.isnumeric() or c in "两兩")
        if numerals not in ("", "0"):
            return None, tile_diag
        uw_pt = _uw_loot_zero_review(obs.frame, rest_rows, daily_dir, read_line)
        if uw_pt is not None:
            tile_diag["zero_review"] = True
            return uw_pt, tile_diag
    return None, tile_diag


def _art_preview(obs, images):
    """Try a single peak first, then scan overlapping windows for stacked loot."""
    frame, layout = obs.frame, layout_of_frame(obs.frame)
    w = frame.shape[1]
    area = (40, round(layout.y_to_canvas(470 if not layout.is_ultrawide else 435, "bottom")),
            w-40, round(layout.y_to_canvas(654, "bottom")))
    peak = partial(template_peak, frame, images / "daily_events", "promo_loot_card", smooth=True)
    try:
        art = peak(area, unique_above=.88)
    except AmbiguousTemplate:
        left, top, right, bottom = area
        # A window covers one card, with enough overlap for a scaled logo across a seam.
        peaks = (peak((x, top, min(x+180, right), bottom)) for x in range(left, right, 72))
        return next((hit.center for hit in peaks
                     if hit and hit.score >= .88 and loot_clock(obs, hit.center[0])
                     and safe_loot_preview(obs, hit.center)), None)
    return art.center if art and art.score >= .88 and safe_loot_preview(obs, art.center) else None


def _gallery_prompt(obs):
    # Standalone dialog captions, never a substring of pass or event descriptions.
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((180, 180, 1100, 530), "stretch", v_anchor="center")
    return any(w.text in {"购买", "充值", "确认", "确定", "价格"} for w in obs.evidence.region(area, .75))


def _faded_entry(obs):
    """A unique bottom caption can stand in for a faded face. Keep the tap inside its OCR box."""
    h = obs.frame.shape[0]
    labels = [word for word in obs.evidence.words if word.text == "进入" and h-100 <= word.y < h-12]
    if not labels:
        return None, "no_green_button"
    if len(labels) != 1 or _gallery_prompt(obs):
        return None, "title_without_action"
    word = labels[0]
    if not (word.score >= .90 and 20 <= word.width <= 150 and 14 <= word.height <= 60):
        return None, "title_without_action"
    control = Control("进入", word.point, (round(word.width), round(word.height)), navigates=True)
    x, y, width, height = control.box
    if _overlap(capture_overlay(obs.frame), (x, y, x+width, y+height)):
        return None, "button_occluded_by_overlay"
    # A split price or action immediately touching the caption makes the caption ambiguous.
    if any(other is not word and abs(other.y-word.y) < height/2
           and abs(other.x-word.x) <= (width+other.width+height)/2 for other in obs.evidence.words):
        return None, "button_risk_vetoed"
    if button_risk(obs, word.point, label="进入", button_rect=control.box):
        return None, "button_risk_vetoed"
    return control, "enter_ready"


def _live_claim(obs, images, faces):
    """Bind the selected pack to its header clock and zero fare, never a neighbour's timer."""
    if (not images or not obs.complete or obs.ocr_reused or obs.reused_from is not None
            or assess_risk(obs.rows, obs.frame).level != Risk.CLEAR or _gallery_prompt(obs)
            or re.search(r"[¢₩₽₹₺₫]|USD|CNY|EUR|JPY|RMB|港币|金币|付费|订阅|\d[.]\d{2}(?!\d)", obs.text, re.I)):
        return None
    try:
        badge = selected_loot(obs.frame, obs.text, images, minimum=.90)
        if not badge or hub_ticket_conflict(obs, images):
            return None
        return only(face for face in faces if selected_claim_tile(
            obs.frame, obs.rows, images / "daily_events", (face[0]+face[2]//2, face[1]+face[3]//2),
            badge, button_rect=face))
    except (OSError, RuntimeError, ValueError, cv2.error, AmbiguousTemplate):
        return None


def _gallery_entry(obs, images, read_line):
    frame, cover = obs.frame, capture_overlay(obs.frame)
    if obs.once(navigation_modal):
        return None, "title_without_action"
    h = frame.shape[0]
    timed = loot_clock(obs)
    if not timed and any(w.text == "可领取" and .43*h < w.y < .63*h for w in obs.evidence.words):
        return None, "expired"
    green, gold = footer_faces(frame), footer_faces(frame, gold=True)
    # A live pack can glow green above its gold footer. Neighbouring gold faces
    # must not hide a genuine green entry on the selected card.
    green = [face for face in green if not any(
        left <= face[0]+face[2]/2 < left+width and top > face[1] for left, top, width, _ in gold)]
    claim = _live_claim(obs, images, gold) if gold and timed else None
    if claim:
        face, label = claim, "领取"
    elif len(green) == 1:
        face, label = green[0], "进入"
    elif green:
        return None, "title_without_action"
    else:
        if gold:
            return None, "claim_not_matched" if timed else "expired"
        if not timed and "进入" not in obs.text and any(w.text == "领取" and w.y > .86*h for w in obs.evidence.words):
            return None, "expired"
        if cover and any(w.text in {"进入", "领取"} and w.y > frame.shape[0]-110 and
                         _overlap(cover, (w.x-w.width/2, w.y-w.height/2, w.x+w.width/2, w.y+w.height/2))
                         for w in obs.evidence.words):
            return None, "button_occluded_by_overlay"
        return _faded_entry(obs)
    l, t, w, h = face
    if _overlap(cover, (l, t, l+w, t+h)):
        return None, "button_occluded_by_overlay"
    if button_risk(obs, (l+w//2, t+h//2), button_rect=face, label=label):
        return None, "button_risk_vetoed"
    return entry_control(obs, face, label, read_line)


def daily_gallery(obs: Observation, *, root: Path | None = None, data_root: Path | None = None,
                  read_line=None) -> PageRead | None:
    """Daily Events horizontal gallery showing event cards and 0-ticket Daily Car Loot."""
    if (obs.frame is None or obs.once(_tabs) >= 3 or "TOUCHDRIVE" in obs.text
            or "俱乐部奖励" in obs.text or "单人奖励" in obs.text or "车辆选择" in obs.text or obs.once(_result).confirmed):
        return None
    if "精选奖励" in obs.text or "每日车辆战利品" in obs.text:
        obs = obs.once(menu_observation)
    controls: dict[str, Control] = {**_back(obs), **_home(obs, root)}
    images, layout = _loot_images(root, data_root), layout_of_frame(obs.frame)
    title = loot_heading(obs)
    slots = () if title else obs.once(carousel_slots)
    semantic = gallery_context(obs, title, slots)
    if not semantic and controls and len(slots) >= 2:
        semantic = "每日赛事" in obs.text or "每日车辆战利品" in obs.text
    caption = passive_reward_row(obs, slots, read_line) if semantic and not title else None
    entry, state = _gallery_entry(obs, images, read_line) if title else (None, None)
    # The host stops scrolling on loot_selected. A stale title must not hide a live neighbour.
    expired = state == "expired"
    if not expired and _is_dimmed_claim_guide(obs, images, layout):
        for ref in ((200, 128), (320, 128), (160, 164)):
            pt = layout.point_to_canvas(ref, "left", v_anchor="top")
            x, y = pt
            if (obs.frame[y-18:y+18, x-28:x+28].mean() < 65
                    and not button_risk(obs, pt, size=(56, 36), label="关闭", artwork=True)):
                controls["关闭引导"] = _icon("关闭", pt, (56, 36))
                break
        return PageRead(("guide",), dict(page_wallet(obs, obs.once(_wallet), read_line),
                                         nav_node="daily.gallery", guide=True), controls, (caption,) if caption else ())
    if not semantic and not (controls and (gallery(obs.frame, obs.text, images / "daily_events")
                                          if images is not None else obs.has("精选奖励", "每日赛事"))):
        if _gallery_prompt(obs) or not unlabelled_carousel(obs, slots, images):
            return None
    explained = _removed_rows(obs.rows, daily_loot_bg_risk_rows(list(obs.rows), obs.frame))
    if not caption and images is not None and read_line is not None:
        caption = gallery_reward_caption(obs.frame, obs.rows, images / "daily_events", lambda roi: read_line(obs.frame, roi))
    if caption is not None:
        explained.append(caption)
    selected = title and not expired
    tile_pt = _art_preview(obs, images) if images and not selected else None
    if tile_pt and "$0" in obs.text and (pictogram := ticket_pictogram(obs, images / "daily_events", tile_pt)):
        explained.append(pictogram)
    if entry:
        controls["战利品入口"] = entry
    elif not selected and images is not None and not obs.once(navigation_modal):
        if tile_pt is not None and not button_risk(obs, tile_pt, size=(110, 90), label="战利品卡片", artwork=True):
            controls["战利品卡片"] = _icon("每日车辆战利品", tile_pt, (110, 90))
        elif semantic and tile_pt is None and not _gallery_prompt(obs):
            for i, point in enumerate(slots):
                if not safe_loot_preview(obs, point):
                    continue
                controls[f"预览赛事卡{i}"] = Control("预览赛事卡", point, (90, 62), navigates=True)

    facts = dict(page_wallet(obs, obs.once(_wallet), read_line), nav_node="daily.gallery",
                 loot_selected=selected, has_loot_tile="战利品卡片" in controls)
    if title:
        facts["entry_state"] = state
    ident = ("selected",) if selected else ("expired",) if expired else ("browse",)
    if facts["has_loot_tile"]:
        facts["tile_diag"] = {"card_hit": 1}
        ident = ("tile", tile_pt)
    return PageRead(ident, facts, controls, tuple(explained), prefer_full_ocr=title and state != "enter_ready")


def _is_gold_cta_patch(frame, point: tuple[int, int]) -> bool:
    if frame is None or not hasattr(frame, "shape"):
        return False
    layout = layout_of_frame(frame)
    fh, fw = frame.shape[:2]
    scale = layout.canvas_height / 720.0
    dx, dy = max(24, round(72 * scale)), max(12, round(20 * scale))
    cx, cy = round(point[0]), round(point[1])
    patch = frame[max(0, cy - dy):min(fh, cy + dy), max(0, cx - dx):min(fw, cx + dx)]
    if patch.size == 0:
        return False
    b, g, r = patch[:, :, 0].astype(int), patch[:, :, 1].astype(int), patch[:, :, 2].astype(int)
    return float(((b < 95) & (g > 155) & (r > 195)).mean()) >= 0.25


def _safe_auto_claim_button(obs: Observation, rest_rows: list[dict]) -> Control | None:
    """Verify bottom-right yellow ``自动领取`` CTA has zero digits/spend cues and zero blue-token pixels."""
    from ..currency_guard import has_blue_token_pixels, is_forbidden_purchase_visual

    if obs.frame is None or is_forbidden_purchase_visual(obs.frame, bgr=True) or store_grid(rest_rows, frame=obs.frame):
        return None
    rest_text = "".join(compact(r.get("text")) for r in rest_rows).upper()
    if PRICE_OR_CONFIRMATION.search(rest_text) or SPEND.search(rest_text):
        return None
    btn = obs.button({"自动领取"}, (955, 615, 1240, 708), **RIGHT_BOTTOM)
    if btn is None:
        return None
    layout = layout_of_frame(obs.frame)
    area = layout.bounds_ltrb_to_canvas((955, 615, 1240, 708), "right", v_anchor="bottom")
    if _overlap(capture_overlay(obs.frame), area):
        return None
    for w in obs.evidence.region(area, 0.0):
        txt = str(w.text or "")
        if re.search(r"\d|[¥￥$€£]", txt) or PRICE_OR_CONFIRMATION.search(txt) or SPEND.search(txt):
            return None
    fh, fw = obs.frame.shape[:2]
    scale = layout.canvas_height / 720.0
    dx, dy = max(24, round(72 * scale)), max(12, round(20 * scale))
    cx, cy = round(btn.point[0]), round(btn.point[1])
    y0, y1, x0, x1 = max(0, cy - dy), min(fh, cy + dy), max(0, cx - dx), min(fw, cx + dx)
    patch = obs.frame[y0:y1, x0:x1]
    if patch.size == 0 or has_blue_token_pixels(obs.frame, (x0, y0, x1 - x0, y1 - y0), min_hits=5)[0]:
        return None
    b, g, r = patch[:, :, 0].astype(int), patch[:, :, 1].astype(int), patch[:, :, 2].astype(int)
    blue_ratio = float(((b > 130) & (b - r > 40) & (b - g > 20)).mean())
    if blue_ratio > 0.03 or not _is_gold_cta_patch(obs.frame, btn.point):
        return None
    return Control("自动领取", btn.point, btn.size)


def _hub_footnote(rows, frame, read_line):
    """Only re-read a disputed passive caption. Never require it for subscribers."""
    filtered = auto_claim_footnote_rows(rows, frame)
    if len(filtered) != len(rows) or read_line is None:
        return filtered
    if not any(compact(r.get("text")).startswith("在活动期间购买至尊通行证") for r in rows):
        return rows
    from ..ocr_regions import verified_lines

    layout = layout_of_frame(frame)
    # The subtitle follows the personal-best panel, whose width changes after a race.
    sub = [r.get("box") for r in rows if "车辆匹配" in compact(r.get("text"))]
    if len(sub) != 1 or not sub[0] or len(sub[0]) != 4:
        return rows
    x, y, w, h = map(int, sub[0])
    if not (130 <= w <= 280 and 14 <= h <= 42 and 0 <= x <= layout.canvas_width - w
            and layout.canvas_height - 108 < y < layout.canvas_height - h):
        return rows
    rois = [(x + 1, y + round(h * .2), w - 2, round(h * .61)),
            (x, y + round(h * .1), w, round(h * .75))]
    lines = verified_lines(lambda roi: read_line(frame, roi), rois)
    if not lines or not all(line.rstrip("。.") == "与你车辆匹配的所有条件" for line in lines):
        return rows
    # Preserve every original word, including possible extra prices and controls.
    proof = dict(text=lines[0], confidence=.97, box=rois[0])
    return [r for r in auto_claim_footnote_rows([*rows, proof], frame) if r is not proof]


def loot_hub(obs: Observation, *, root: Path | None = None, data_root: Path | None = None,
             read_line=None) -> PageRead | None:
    """Zero-ticket Daily Car Loot event hub with the bottom-right ``比赛`` or yellow ``自动领取`` button."""
    if (obs.frame is None or obs.once(_tabs) >= 3 or "TOUCHDRIVE" in obs.text
            or "每日车辆战利品" not in obs.text or not ("俱乐部奖励" in obs.text or "单人奖励" in obs.text)
            or "红币" in obs.text or "额外图纸" in obs.text or obs.once(_result).confirmed):
        return None
    obs = obs.once(menu_observation)
    layout = layout_of_frame(obs.frame)
    images = _loot_images(root, data_root)
    play = obs.button({"比赛"}, (965, 620, 1230, 706), **RIGHT_BOTTOM)
    if play is not None and _is_gold_cta_patch(obs.frame, play.point):
        play = None
    heading = obs.word("每日车辆战利品", (20, 55, 680, 212), anchor="stretch")
    tab = any(obs.word(name, (520, 122, 1275, 282), anchor="right") for name in ("单人奖励", "俱乐部奖励"))
    semantic = bool(play and heading and tab)
    unsafe = obs.once(navigation_modal) or hub_ticket_conflict(obs, images) or (play and button_risk(obs, play.point))
    if unsafe:
        return PageRead(("unconfirmed_cost",), dict(nav_node="daily.loot_hub", cost_unconfirmed=True),
                        prefer_full_ocr=True)
    if heading and tab and not play and "比赛" not in obs.text and not any(
            w.text == "自动领取" and w.y > layout.canvas_height*.8 for w in obs.evidence.words):
        h = layout.canvas_height
        band = (layout.active_left + layout.active_width//2, h//5, layout.active_right, 2*h//5)
        solo, club = (obs.evidence.unique(band, {name}, .9) for name in ("单人奖励", "俱乐部奖励"))
        if solo and club and club.x < solo.x and abs(club.y-solo.y) < h/24:
            controls = _back(obs)
            target = Control(solo.text, solo.point, (round(solo.width), round(solo.height)), navigates=True)
            if not button_risk(obs, solo.point, label=solo.text, button_rect=target.box):
                controls["单人奖励"] = target
            return PageRead(("reward_tabs",), dict(nav_node="daily.loot_hub", reward_tabs=True),
                            controls, prefer_full_ocr=True)
    if not semantic and images is not None:
        tall = layout.canvas_height > 730
        dy = layout.extra_height // 2
        rect = _uw_left_bounds(
            layout,
            (130, 145, 395, 240 + dy) if tall else ((140, 155, 440, 240) if layout.is_ultrawide else (140, 155, 370, 230 + dy)),
            v_anchor="top",
        )
        if not match_art(obs.frame, images / "daily_loot", "hub_zero", rect, .88 if tall else .94):
            if obs.word("每日车辆战利品", (30, 65, 680, 200), anchor="stretch") and "单人奖励" in obs.text:
                return PageRead(("unconfirmed_cost",), dict(nav_node="daily.loot_hub", cost_unconfirmed=True),
                                prefer_full_ocr=True)
            return None
    rest_rows = _hub_footnote(list(obs.rows), obs.frame, read_line)
    explained = tuple(_removed_rows(obs.rows, rest_rows))
    if play and images is not None and not explained and "购买" in obs.text:
        if note := passive_pass_note(obs, obs.once(_wallet), read_line):
            explained = (note,)
    auto_claim = None if play is not None else _safe_auto_claim_button(obs, rest_rows)
    controls: dict[str, Control] = {**_back(obs), **_home(obs, root)}
    if play is not None:
        controls["选车"] = Control("比赛", play.point, play.size, navigates=True)
    elif auto_claim is not None:
        controls["自动领取"] = auto_claim
    if not controls:
        return None
    wallet_obs = replace(obs, rows=tuple(r for r in obs.rows if not any(r is e for e in explained))) if explained else obs
    ready, auto = play is not None, auto_claim is not None
    facts = dict(page_wallet(wallet_obs, obs.once(_wallet), read_line, visible=ready or auto),
                 nav_node="daily.loot_hub", ready=ready, auto_claim=auto, ticket_cost=TICKETS_PER_RACE if ready else None)
    return PageRead(("loot_hub", ready, auto), facts, controls, explained, prefer_full_ocr=not (ready or auto))


def _has_trial_shields(frame) -> bool:
    from .car_picker.trial_vision import read_trial_top_tabs

    if read_trial_top_tabs(frame).present:
        return True
    layout = layout_of_frame(frame)
    fh, fw = frame.shape[:2]
    if fh < 130:
        return False
    centers = [round(layout.x_to_canvas(x, "center")) for x in range(784, 1006, 55)]
    if any(x < 20 or x + 20 > fw for x in centers):
        return False
    shield_view = without_ticket_refill_timer(frame, layout)
    return all(float((shield_view[83:124, x - 15:x + 15, 2] > 110).mean()) > 0.06 for x in centers)


def loot_garage(obs: Observation, *, root: Path | None = None, data_root: Path | None = None,
                read_line=None) -> PageRead | None:
    """Daily Car Loot 2-row horizontal vehicle selection carousel."""
    if (obs.frame is None or obs.once(_tabs) >= 3 or "TOUCHDRIVE" in obs.text
            or "车辆选择" not in obs.text or "周末对决" in obs.text):
        return None
    if selected_league(obs.frame) is not None or _has_trial_shields(obs.frame):
        return None
    raw = obs
    obs = obs.once(menu_observation)
    if raw is not obs and (selected_league(obs.frame) is not None or _has_trial_shields(obs.frame)):
        return None
    if obs.once(navigation_modal):
        return None
    title = obs.word("车辆选择", (20, 45, 570, 208), anchor="stretch")
    subtitle = obs.word({"选择参与此赛事的车辆", "选择参与此赛事的车辆。", "选择参与此赛事的车辆."},
                        (20, 85, 650, 255), anchor="stretch")
    semantic = bool(title and subtitle and title.y < subtitle.y and abs(title.x-subtitle.x) < 155)
    images = _loot_images(root, data_root)
    if not semantic and images is not None:
        layout = layout_of_frame(obs.frame)
        dy = layout.extra_height // 2
        rect = _uw_left_bounds(layout, (40, 60, 460 if layout.is_ultrawide else 375, 200 if layout.is_ultrawide else 185 + dy // 2), v_anchor="top")
        thr = .78 if (layout.is_ultrawide and "选择参与此赛事的车辆" in obs.text) else .90
        if not match_art(obs.frame, images / "daily_loot", "garage", rect, thr):
            return None
    controls = {**_back(obs), **_home(obs, root)}
    if not controls and not semantic:
        return None
    explained = tuple(_removed_rows(obs.rows, garage_logo_rows(list(obs.rows), obs.frame)))
    return PageRead(("loot_garage",), dict(page_wallet(obs, obs.once(_wallet), read_line), nav_node="loot.garage"),
                    controls, explained)


def build_daily_loot_page_pack(root: Path | None = None, read_line=None, *,
                               data_root: Path | None = None) -> PagePack:
    """Composable ``PagePack`` for zero-ticket Daily Car Loot navigation and car selection."""
    readers = (("daily_gallery", daily_gallery), ("loot_hub", loot_hub), ("loot_garage", loot_garage))
    pages = tuple(PageSpec(name, partial(reader, root=root, data_root=data_root, read_line=read_line),
                           covers=frozenset({"menu"}), rotating=True) for name, reader in readers)
    return PagePack("daily_loot", pages, "Daily Events gallery and zero-ticket Daily Car Loot pages")


class LootDetailCatalog(PageCatalog):
    """Keep the host's guarded catalog and review only a fresh, otherwise playable loot start."""

    def __init__(self, catalog, root, read_line):
        super().__init__(catalog.pages.values(), visual=catalog.visual)
        self.base, self.images, self.read_line = catalog, image_folder(root), read_line

    def read(self, obs):
        seen = self.base.read(obs)
        obs, facts = seen.obs, seen.facts
        if (seen.page != "detail" or seen.raw.level != Risk.CLEAR or seen.read.provisional
                or not obs.complete or obs.ocr_reused or obs.reused_from is not None
                or facts.get("zero_ticket_verified") is not False or facts.get("price") is not None
                or conflicting_cost(facts) or facts.get("cost_unconfirmed")
                or facts.get("blocked") or facts.get("playable") is not True
                or not self.read_line or not self._aligned_zero(obs)):
            return seen
        controls = seen.read.controls
        if "发车" not in controls:
            # Only after both badge positions prove zero, recheck the lit face without the ticket digit.
            from .mp_pages import _start
            from .start_button_readiness import start_lit

            start, price, rows, _ = _start(obs, self.images, self.read_line)
            if not facts.get("pulse") or price is not None or not start or not start_lit(replace(obs, rows=rows), start):
                return seen
            controls = {**controls, "发车": start}
            facts = dict(facts, start_lit=True, pulse=False)
        return replace(seen, read=replace(seen.read, controls=controls, facts=dict(facts, zero_ticket_verified=True)))

    def _aligned_zero(self, obs):
        """Fractional scaling can round the ticket icon and its digit to adjacent pixel offsets."""
        from .mp_pages import _normalize_zero_start_rows, _zero_badge, _zero_digit, _zero_fields, _zero_safe

        frame, layout = obs.frame, layout_of_frame(obs.frame)
        if not layout.is_ultrawide or obs.once(menu_observation) is not obs:
            return False
        peak = _zero_badge(frame, self.images, layout)
        if (not peak or not peak.score >= .95 or _zero_digit(frame, self.images, peak)
                or not _normalize_zero_start_rows(layout, obs.rows, peak.box) or not _zero_safe(obs, peak)):
            return False
        x, y, w, h = peak.box
        art = _scaled_template(self.images / "daily_loot", "start_zero", peak.scale)
        for left in (x-1, x+1):
            patch = frame[y:y+h, left:left+w]
            if art is None or patch.shape != art.shape:
                continue
            score = cv2.matchTemplate(patch, art, cv2.TM_CCOEFF_NORMED).item()
            aligned = peak._replace(box=(left, y, w, h), score=score)
            if (score >= .95 and _zero_digit(frame, self.images, aligned) and _zero_safe(obs, aligned)
                    and _normalize_zero_start_rows(layout, obs.rows, aligned.box)):
                return _zero_fields(frame, peak, self.read_line) and _zero_fields(frame, aligned, self.read_line)
        return False
