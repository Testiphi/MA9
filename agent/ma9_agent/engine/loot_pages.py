"""Daily Events gallery, Loot hub and Loot garage controls with page-local risk proofs."""
from __future__ import annotations

from dataclasses import replace
from functools import partial
from pathlib import Path
import re

import cv2

from ..daily_event_screen import (
    gallery,
    gallery_reward_caption,
    gallery_ticket,
    image_folder,
    locate_loot_tile_points,
    loot_badge_ocr_frame,
    loot_zero_review,
    match as match_art,
    read_loot_zero,
    region as screen_region,
    selected_claim_tile,
    selected_loot,
    template_peak,
    ticket_edge_label,
    timed_centers,
)
from ..garage_ticket_timer import without_ticket_refill_timer
from ..mp_classic_screen import selected_league
from ..popup_vision import is_modal_top_bar_dimmed
from ..screen_evidence import center, compact, confidence
from ..screen_risk import (
    CRITICAL,
    PRICE_OR_CONFIRMATION,
    SPEND,
    auto_claim_footnote_rows,
    daily_loot_bg_risk_rows,
    dialog_conflict,
    event_menu_warning,
    garage_logo_rows,
    price_near,
    risk_words,
    spend_text,
    store_grid,
)
from ..viewport import capture_overlay, layout_of_frame
from .common_pages import RIGHT_BOTTOM, _back, _home, _icon, _result, _tabs, _wallet
from .evidence import Control, Observation, PageRead, PageSpec, Risk, assess_risk
from .loot_wallet import page_wallet
from .gallery_semantics import carousel_slots, enter_control, gallery_context, loot_heading, passive_reward_row, safe_card_body
from .loot_menu_proofs import passive_pass_note, ticket_pictogram
from .menu_evidence import button_risk, hub_ticket_conflict, menu_observation
from ..vision import AmbiguousTemplate
from .page_pack import PagePack
from .resource_pack import ResourceResolver

_PROMO_COPY = re.compile(
    r"限时充值奖励|(?:充值赛事)?赛事期间进行购买(?:[,，]?领取稀有奖励)?[。.]?|"
    r"充值赛事|领取稀有奖励[。.]?|累计充值|充值期间|充值活动"
)
_PROMO_DANGER = re.compile(
    r"确认|确定|取消|是否|价格|售价|兑换|元|円|[￥¥$€£]|蓝币|点券|网络|异常|断开|登录|CONFIRM|CANCEL|PRICE"
)


def _removed_rows(original: tuple[dict, ...], filtered: list[dict] | tuple[dict, ...]) -> list[dict]:
    kept_ids = {id(r) for r in filtered}
    return [r for r in original if id(r) not in kept_ids]


def _uw_left_bounds(layout, rect: tuple[int, int, int, int], *, v_anchor: str = "top") -> tuple[int, int, int, int]:
    """Keep ultrawide left-anchored search left edge compatible with safe_inset_left=0..80."""
    l, t, r, b = layout.bounds_ltrb_to_canvas(rect, "left", v_anchor=v_anchor)
    if layout.is_ultrawide:
        l = min(max(0, layout.active_left + rect[0]), l)
    return l, t, r, b


def _promo_banner_explained(obs: Observation, images: Path | None) -> list[dict]:
    """Explain non-interactive left recharge-promo banner on validated daily_gallery so seek_gallery can swipe."""
    if "限时充值奖励" not in obs.text or obs.frame is None:
        return []
    layout = layout_of_frame(obs.frame)
    left_x = round(layout.x_to_canvas(40, "left"))
    if layout.is_ultrawide:
        left_x = min(max(0, layout.active_left + 40), left_x)
    banner_rect = (
        left_x,
        round(layout.y_to_canvas(145, "top")),
        round(layout.x_to_canvas(760, "left")),
        round(layout.y_to_canvas(415, "center")),
    )
    title_rect = (
        banner_rect[0],
        banner_rect[1],
        round(layout.x_to_canvas(460, "left")),
        round(layout.y_to_canvas(330, "center")),
    )
    has_title = bool(images is not None and match_art(obs.frame, images / "daily_events", "promo_title", title_rect, .88))
    explained: list[dict] = []
    rest: list[dict] = []
    for row in obs.rows:
        txt = compact(row.get("text", ""))
        if screen_region([row], banner_rect, .75) and txt and not _PROMO_DANGER.search(txt) and _PROMO_COPY.fullmatch(txt):
            if txt == "限时充值奖励":
                has_title = True
            explained.append(row)
        else:
            rest.append(row)
    if not has_title or not explained:
        return []
    return explained if assess_risk(rest, obs.frame).level <= Risk.GLYPH else []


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
            or risk_words(obs.rows) or dialog_conflict(obs.rows, frame) or event_menu_warning(frame, obs.rows)):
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


def _is_dimmed_claim_guide(obs: Observation, images: Path | None, layout, explained=()) -> bool:
    if (obs.frame is None or float(obs.frame[:50].mean()) >= 65
            or assess_risk(obs.rows, obs.frame, explained=explained).level > Risk.GLYPH):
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


def _uw_loot_zero_review(
    frame,
    rest_rows: list[dict],
    daily_dir: Path,
    read_line,
) -> tuple[int, int] | None:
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


def _resolve_loot_tile(
    obs: Observation,
    images: Path | None,
    promo_explained: list[dict],
    read_line,
) -> tuple[tuple[int, int] | None, dict]:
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
            if read_loot_zero(
                obs.frame,
                box,
                lambda roi: _call_zero_line(read_line, obs.frame, roi),
                split_edge=ticket_edge_label(cost_text),
            ):
                tile_diag["zero_review"] = True
                return point, tile_diag
        # The tight crop sees one digit. Only the layout proof above can
        # separate a misread ticket icon from a conflicting amount.
        # Older Unicode tables (including Python 3.10 and 3.12) omit 两 from isnumeric().
        numerals = "".join(c for c in compact(cost_text) if c.isnumeric() or c in "两兩")
        if numerals not in ("", "0"):
            return None, tile_diag
        uw_pt = _uw_loot_zero_review(obs.frame, rest_rows, daily_dir, read_line)
        if uw_pt is not None:
            tile_diag["zero_review"] = True
            return uw_pt, tile_diag
    return None, tile_diag


def _art_preview(obs, images):
    """Select only the unique blue loot artwork in the card strip. No CTA or ticket is read here."""
    frame = obs.frame
    h, w = frame.shape[:2]
    layout = layout_of_frame(frame)
    area = (40, round(layout.y_to_canvas(470 if not layout.is_ultrawide else 435, "bottom")),
            w-40, round(layout.y_to_canvas(654, "bottom")))
    try:
        art = template_peak(frame, images / "daily_events", "promo_loot_card", area, smooth=True, unique_above=.88)
    except AmbiguousTemplate:
        return None
    if not art or art.score < .88:
        return None
    cx, cy = art.center
    return (cx, cy) if safe_card_body(obs, (cx, cy)) else None


def _preview_descriptions(obs, layout):
    """Only the separate artwork preview may ignore unpriced copy above the carousel."""
    if (is_modal_top_bar_dimmed(obs.frame) or CRITICAL.search(obs.text)
            or re.search(r"[¥￥$€£元円]|充值|支付|立即购买|购买商品包|蓝币不足|\d蓝币|蓝币[:：]?\d", obs.text)):
        return ()
    return tuple(row for row in obs.rows
                 if (pt := center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height))
                 and pt[1] < layout.y_to_canvas(455, "bottom")
                 and confidence(row) >= .85
                 and compact(row.get("text")) in ("奖励蓝币", "购买通行证")
                 and not price_near(obs.rows, row, frame=obs.frame))


def daily_gallery(obs: Observation, *, root: Path | None = None, data_root: Path | None = None,
                  read_line=None) -> PageRead | None:
    """Daily Events horizontal gallery showing event cards and 0-ticket Daily Car Loot."""
    if (obs.frame is None or obs.once(_tabs) >= 3 or "TOUCHDRIVE" in obs.text
            or "俱乐部奖励" in obs.text or "车辆选择" in obs.text or obs.once(_result).confirmed):
        return None
    if "精选奖励" in obs.text or "每日车辆战利品" in obs.text:
        obs = obs.once(menu_observation)
    controls: dict[str, Control] = {**_back(obs), **_home(obs, root)}
    images = _loot_images(root, data_root)
    layout = layout_of_frame(obs.frame)
    title = loot_heading(obs)
    slots = carousel_slots(obs)
    semantic = gallery_context(obs, title, slots)
    if not semantic and controls and len(slots) >= 2:
        semantic = "每日赛事" in obs.text or "每日车辆战利品" in obs.text
    caption = passive_reward_row(obs, slots, read_line) if semantic and not title else None
    background = (caption,) if caption else ()
    # Dimmed "可领取" tutorial hint over the gallery: offer safe background dismiss, never tap 领取.
    if _is_dimmed_claim_guide(obs, images, layout, background):
        pt = layout.point_to_canvas((410, 192), "center", v_anchor="center")
        target = (pt[0]-28, pt[1]-18, pt[0]+28, pt[1]+18)
        if not _overlap(capture_overlay(obs.frame), target):
            controls["关闭引导"] = _icon("关闭", pt, (56, 36))
        return PageRead(("guide",), dict(page_wallet(obs, obs.once(_wallet), read_line),
                                         nav_node="daily.gallery", guide=True), controls, background)

    if not semantic:
        if not controls:
            return None
        if images is not None and not gallery(obs.frame, obs.text, images / "daily_events"):
            return None
        if images is None and not ("精选奖励" in obs.text and "每日赛事" in obs.text):
            return None

    explained = _removed_rows(obs.rows, daily_loot_bg_risk_rows(list(obs.rows), obs.frame))
    if caption:
        explained.append(caption)
    elif images is not None and read_line is not None:
        cap = gallery_reward_caption(
            obs.frame, obs.rows, images / "daily_events", lambda roi: read_line(obs.frame, roi)
        )
        if cap is not None:
            explained.append(cap)

    if not title:
        explained.extend(_promo_banner_explained(obs, images))
    tile_pt = _art_preview(obs, images) if images and not title else None
    pictogram = ticket_pictogram(obs, images / "daily_events", tile_pt) if tile_pt and "$0" in obs.text else None
    if pictogram:
        explained.append(pictogram)
    clear = not event_menu_warning(obs.frame, obs.rows) and not dialog_conflict(obs.rows, obs.frame)
    if clear and tile_pt is not None:
        explained.extend(_preview_descriptions(obs, layout))
    safe = clear and assess_risk(obs.rows, obs.frame, explained=explained).level <= Risk.GLYPH
    tile_diag: dict = {}
    if title:
        if (enter_btn := enter_control(obs, read_line)) and not button_risk(obs, enter_btn.point, size=enter_btn.size):
            controls["战利品入口"] = enter_btn
        elif safe and images is not None and "领取" in obs.text:
            claim_btn = obs.button({"领取"}, (40, 620, 1240, 710), anchor="stretch", v_anchor="bottom")
            badge = selected_loot(obs.frame, obs.text, images, minimum=.95)
            if claim_btn and badge and selected_claim_tile(obs.frame, obs.rows, images / "daily_events",
                                                          claim_btn.point, badge):
                controls["战利品入口"] = Control("领取", claim_btn.point, claim_btn.size)
    elif (safe and images is not None and not CRITICAL.search(obs.text)
          and not any(re.search(r"[¥￥$€元円]", compact(row.get("text"))) for row in obs.rows if row is not pictogram)):
        if tile_pt is not None:
            tile_diag["card_hit"] = 1
            controls["战利品卡片"] = _icon("每日车辆战利品", tile_pt, (110, 90))
        elif semantic:
            for i, point in enumerate(slots):
                controls[f"预览赛事卡{i}"] = Control("预览赛事卡", point, (90, 62), navigates=True)

    facts = dict(
        page_wallet(obs, obs.once(_wallet), read_line),
        nav_node="daily.gallery",
        loot_selected=title,
        has_loot_tile=("战利品卡片" in controls),
    )
    if tile_diag:
        facts["tile_diag"] = {
            k: tile_diag.get(k) for k in ("card_hit", "zero_badge", "cost_text", "zero_review") if k in tile_diag
        }
    ident = ("selected" if title else ("tile" if "战利品卡片" in controls else "browse"),)
    return PageRead((*ident, controls["战利品卡片"].point) if "战利品卡片" in controls else ident,
                    facts, controls, tuple(explained), prefer_full_ocr=bool(title and "战利品入口" not in controls))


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
    unsafe = hub_ticket_conflict(obs, images) or (play and button_risk(obs, play.point))
    if unsafe:
        return PageRead(("unconfirmed_cost",), dict(nav_node="daily.loot_hub", cost_unconfirmed=True),
                        prefer_full_ocr=True)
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
    return PageRead(
        ("loot_hub", play is not None, auto_claim is not None),
        dict(page_wallet(wallet_obs, obs.once(_wallet), read_line, visible=play is not None or auto_claim is not None),
             nav_node="daily.loot_hub", ready=(play is not None), auto_claim=(auto_claim is not None)),
        controls,
        explained,
    )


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
    if event_menu_warning(obs.frame, obs.rows) or dialog_conflict(obs.rows, obs.frame):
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
    pages = (
        PageSpec(
            "daily_gallery",
            partial(daily_gallery, root=root, data_root=data_root, read_line=read_line),
            covers=frozenset({"menu"}),
            rotating=True,
        ),
        PageSpec(
            "loot_hub",
            partial(loot_hub, root=root, data_root=data_root, read_line=read_line),
            covers=frozenset({"menu"}),
            rotating=True,
        ),
        PageSpec(
            "loot_garage",
            partial(loot_garage, root=root, data_root=data_root, read_line=read_line),
            covers=frozenset({"menu"}),
            rotating=True,
        ),
    )
    return PagePack("daily_loot", pages, "Daily Events gallery and zero-ticket Daily Car Loot pages")
