"""Text anchors for the daily carousel. Only navigate to a preview or event details."""
from __future__ import annotations

import re

import cv2

from functools import lru_cache
from pathlib import Path
import numpy as np
from ..vision import AmbiguousTemplate, best_template_peak
from ..viewport import layout_of_frame, try_to_height_720p, template_scales
from ..daily_gallery_art import gallery_line
from ..screen_evidence import compact, confidence, only
from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND
from ..viewport import action_layout, capture_overlay
from .evidence import Control, Risk, assess_risk
from .semantic_catalog import catalog as semantics

GRADES = semantics().grades

_CLOCK = re.compile(r"\d{1,2}(?:天\d{1,2}小时|小时\d{1,2}分|分\d{1,2}秒)")
_CTA = re.compile("领取|确认|购买|进入|开始|比赛|充值|广告|解锁|继续|兑换|价格|支付|补充|[¥￥$€£]")


def _covered(frame, x, y, dx, dy):
    box = capture_overlay(frame)
    return bool(box and box[0] < x+dx and box[2] > x-dx and box[1] < y+dy and box[3] > y-dy)


def loot_heading(obs):
    """Require an actual heading, not a mention in the event description."""
    layout = action_layout(obs.frame)
    if not layout:
        return False
    words = obs.evidence.region(layout.bounds_ltrb_to_canvas((20, 58, 690, 282), "stretch"), .85)
    words = [w for w in words if 19 <= w.height <= 90 and w.x < layout.active_left+layout.active_width*.44]
    for start in words:
        if not start.text.startswith("每日"):
            continue
        line = sorted((w for w in words if abs(w.y-start.y) <= start.height*.4 and w.x >= start.x),
                      key=lambda w: w.x)
        title = ""
        for part in line:
            title += part.text
            if title == "每日车辆战利品":
                return True
            if not "每日车辆战利品".startswith(title):
                break
    return False


def _visual_clocks(frame, layout):
    """Recover missing OCR on a row of repeated red timers, each with white clock ink."""
    centers = sorted(timed_centers(frame))
    if len(centers) < 3:
        return ()
    scale = layout.canvas_height / 720
    y = round(layout.canvas_height - 225 * scale)
    result = []
    for x in centers:
        if not any(145*scale <= abs(other-x) <= 225*scale for other in centers):
            continue
        patch = frame[y-round(12*scale):y+round(12*scale), x-round(80*scale):x-round(49*scale)]
        if not patch.size:
            continue
        white = cv2.inRange(patch, (170, 175, 180), (255, 255, 255))
        red = cv2.inRange(patch, (0, 0, 170), (150, 120, 255))
        if .04 <= cv2.countNonZero(white)/white.size <= .37 and cv2.countNonZero(red)/red.size > .38:
            result.append(x)
    return result if len(result) >= 3 else ()


def safe_card_body(obs, point, *, allow_footer=True):
    layout = action_layout(obs.frame)
    if not layout:
        return False
    x, y = point
    margin = round(90 * layout.canvas_height/720)
    if (not layout.x_to_canvas(margin, "left") <= x <= layout.x_to_canvas(1280-margin, "right")
            or not layout.canvas_height-235 <= y <= layout.canvas_height-98
            or _covered(obs.frame, x, y, 55, 45)):
        return False
    for word in obs.evidence.words:
        if abs(word.x-x) > 80+word.width/2:
            continue
        # The poster above the carousel is unrelated to the price on a card.
        text = word.text
        if (word.y < layout.canvas_height-96 and not re.search(r"\d", text)
                and (text == "蓝币" or text.startswith("奖励:"))):
            text = text.replace("蓝币", "")
        if word.y-word.height/2 >= layout.y_to_canvas(455, "bottom") and (
                SPEND.search(text) or re.search("解锁|价格|售价|兑换|补充", text)):
            return False
        if not _CTA.search(word.text):
            continue
        if abs(word.y-y) <= 40+word.height/2:
            return False
        if word.y >= layout.canvas_height-96 and not (
                allow_footer and word.text in {"领取", "进入"} and word.y-y >= 48):
            return False
    return True


def loot_clock(obs, x=None):
    """Only the selected event owns the header clock. Other cards need their own timer."""
    layout = action_layout(obs.frame)
    if not layout:
        return False
    h = layout.canvas_height
    for word in obs.evidence.words:
        text = compact(word.text)
        if word.score < .8 or not _CLOCK.fullmatch(text) or not re.search("[1-9]", text):
            continue
        if x is None:
            if .15*h < word.y < .27*h and layout.active_left < word.x < layout.active_left + .42*h:
                return True
        elif .60*h < word.y < .73*h and -.10*h < word.x-x < .05*h:
            return True
    return False


def _gold_footers(obs):
    return footer_faces(obs.frame, gold=True)


def safe_loot_preview(obs, point):
    x, _ = point
    gold = any(l <= x < l+w for l, _, w, _ in obs.once(_gold_footers))
    if gold and not loot_clock(obs, x):
        return False
    return safe_card_body(obs, point, allow_footer=gold)


def carousel_slots(obs):
    """Locate complete unselected card bodies, without reading their ticket amounts."""
    frame = obs.frame
    layout = action_layout(frame)
    if not layout:
        return ()
    h = layout.canvas_height
    band = layout.bounds_ltrb_to_canvas((0, 422, 1280, 538), "stretch", v_anchor="bottom")
    clocks = [w for w in obs.evidence.region(band, .8) if 13 <= w.height <= 50
              and 64 <= w.width <= 200 and _CLOCK.fullmatch(compact(w.text))]
    # An elevated countdown belongs to the active card. Only the aligned row may be previewed.
    candidates = list(_visual_clocks(frame, layout))
    for clock in sorted(clocks, key=lambda w: w.x):
        if not any(115 <= abs(other.x-clock.x) <= 340 and abs(other.y-clock.y) <= 12 for other in clocks):
            continue
        x = round(clock.x + clock.width*.15)
        if 60 <= h-145-clock.y <= 165 and not any(abs(x-old) < 100 for old in candidates):
            candidates.append(x)
    # Timers alone cannot distinguish a selected card from a neighbouring reward.
    slots = [(x, h-145) for x in sorted(candidates) if safe_loot_preview(obs, (x, h-145))]

    def blue_area(point):
        # Prioritize a blue body when its artwork was unreadable. Color grants no authority.
        x, y = point
        crop = cv2.cvtColor(frame[y-34:y+34, x-50:x+50], cv2.COLOR_BGR2HSV)
        return cv2.countNonZero(cv2.inRange(crop, (92, 75, 55), (126, 255, 255)))
    return tuple(sorted(slots, key=blue_area, reverse=True))


def gallery_context(obs, title, slots):
    if title:
        return True
    if not slots:
        return False
    return bool(obs.word("精选奖励", (920, 105, 1278, 295), anchor="right", v_anchor="center", threshold=.8)
                or obs.word("每日赛事", (20, 60, 650, 285), anchor="stretch", threshold=.85))


def unlabelled_carousel(obs, slots, images):
    """Confirm the page without inferring any tappable slot from card geometry."""
    from .menu_evidence import navigation_modal

    frame, layout = obs.frame, action_layout(obs.frame)
    if not layout or obs.once(navigation_modal) or assess_risk(obs.rows, frame).level != Risk.CLEAR:
        return False
    h, right = layout.canvas_height, layout.active_right-layout.safe_inset_right
    left = layout.active_left + layout.safe_inset_left
    # The ticket icon and card artwork can persist while only the top bar is readable.
    body = obs.evidence.region((left, layout.y_to_canvas(160, "top"), right, h), .8)
    if not any(ch.isalnum() for word in body for ch in word.text):
        return False
    bar = frame[:h//12, left:right]
    if bar.mean() <= 85:
        return False
    meter = any(w.score >= .8 and right-.4*h < w.x < right-.05*h and .10*h < w.y < .25*h
                and re.fullmatch(r"\d{1,2}/10[+十]?", compact(w.text)) for w in obs.evidence.words)
    if not (meter or images and gallery_ticket(frame, images / "daily_events")):
        return False
    if len(slots) >= 2 or obs.word("每日赛事", (20, 60, 650, 180), anchor="stretch", threshold=.85):
        return True
    # Completed cards can lose every clock. Look for three tall gutters at card pitch.
    band = frame[round(.72*h):round(.94*h), :right]
    dark = cv2.inRange(band, (0, 0, 0), (80, 80, 80))
    gaps = cv2.connectedComponentsWithStats((dark.mean(axis=0, keepdims=True) > 225).astype("uint8"))[2]
    xs = [x for x, _, width, _, _ in gaps[1:].tolist() if .005*h <= width <= .035*h]
    return any(.22*h < b-a < .31*h and abs(c-b-(b-a)) < .04*h for a, b, c in zip(xs, xs[1:], xs[2:]))


def poster_rows(obs, slots, *, credits=False):
    """Explain only the noninteractive hero heading and its aligned rule paragraph."""
    from .daily_condition_parser import read_header_text
    from .menu_evidence import _button_face, navigation_modal

    if ("充值" not in obs.text or len(slots) < 2 or not obs.complete or obs.ocr_reused
            or not (credits or gallery_context(obs, False, slots)) or obs.once(navigation_modal)):
        return ()
    layout = action_layout(obs.frame)
    if not layout:
        return ()
    h, left = layout.canvas_height, layout.active_left
    hero_width = layout.active_width * (.58 if layout.active_width < 1.70*h else .52)
    rows = []
    for row in obs.rows:
        if confidence(row) < .85 or len(row.get("box") or ()) != 4:
            continue
        x, y, w, height = row["box"]
        if left <= x < x+w < left+hero_width and .24*h < y < y+height < .57*h:
            rows.append((row, x, y, height))
    title = only(item for item in rows if compact(item[0]["text"]) == "限时充值奖励"
                 and item[1]-left < .26*h and item[3] > .05*h)
    if not title:
        return ()
    row, x, y, size = title
    rules = [part for part in rows if y+.75*size < part[2] < y+2.6*size
             and part[1] >= x-.5*size and .24*size < part[3] < .8*size]
    if not rules or abs(min(part[1] for part in rules)-x) > size:
        return ()
    text = read_header_text([part[0] for part in rules], (left, y, left+layout.active_width, .57*h))
    if not re.fullmatch(r"充值赛事:?(?:赛事|活动)?期间进行购买,?[可令]?领取稀有奖励[。.]?", text):
        return ()
    parts = (row, *(part[0] for part in rules))
    for part in parts:
        x, y, w, h = part["box"]
        if _button_face(obs.frame, x+w//2, y+h//2) or compact(part["text"]) in {"购买", "充值"}:
            return ()
    return parts


def passive_reward_row(obs, slots, read_line=None):
    """A reward noun in the rule paragraph cannot price a separate carousel card."""
    from .menu_evidence import navigation_modal

    if (len(slots) < 2 or not obs.complete or obs.ocr_reused or obs.text.count("蓝币") != 1
            or not obs.word("精选奖励", (920, 105, 1278, 295), anchor="right", v_anchor="center")
            or obs.once(navigation_modal)):
        return None
    first = only(r for r in obs.rows if compact(r.get("text")).startswith("奖励")
                 and len(r.get("box") or ()) == 4 and confidence(r) >= .85)
    if not first:
        return None
    label, (x, y, w, h), parts = gallery_line(obs.rows, first, .85)
    if (not re.fullmatch(r"奖励:[\u4e00-\u9fff、,]+蓝币[。.]?", label)
            or SPEND.search(label.replace("蓝币", "")) or PRICE_OR_CONFIRMATION.search(label)
            or re.search("使用|领取|立即|售价|需要|扣除|开通|付费|兑换", label)):
        return None
    layout = action_layout(obs.frame)
    if (not layout or x < layout.active_left or x+w >= layout.active_left+.70*layout.active_width
            or y < .30*layout.canvas_height or y+h >= min(p[1] for p in slots)-60
            or _covered(obs.frame, x+w/2, y+h/2, w/2, h/2)):
        return None
    # Relate the two printed lines to each other. The inset, line wrap and
    # vertical spacing all change between a phone and a tablet.
    words = obs.evidence.words
    rule = only(t for t in words if t.text.startswith("规则:") and t.score >= .85
                and abs(t.x-t.width/2-x) <= h and 0 < y+h/2-t.y <= 4*max(t.height, h))
    if not rule:
        return None
    if read_line:
        # Keep every contrary price cue from the joined line, without making
        # tokenization or punctuation differences veto a noninteractive noun.
        local = "".join(compact(r.get("text")) for r in read_line(obs.frame, (x, y, w, h)) or ())
        if (re.search(r"\d|[+＋]|付费|开通|扣除|需要|领取|使用", local)
                or SPEND.search(local.replace("蓝币", "")) or PRICE_OR_CONFIRMATION.search(local)):
            return None
    return only(r for r in parts if "蓝币" in compact(r["text"]))


def footer_faces(frame, *, gold=False):
    """Return complete, solid CTA faces as XYWH, without a neighbouring card margin."""
    h = frame.shape[0]
    top = h - 115
    low, high = ((0, 172, 222), (145, 255, 255)) if gold else ((0, 135, 92), (100, 255, 245))
    strip = frame[top:]
    mask = cv2.inRange(strip, low, high)
    mask[strip[:, :, 2] <= strip[:, :, 1] if gold else strip[:, :, 2] >= strip[:, :, 1]] = 0
    boxes = cv2.connectedComponentsWithStats(mask)[2][1:].tolist()
    return [(x, y+top, w, height) for x, y, w, height, area in boxes
            if 95 <= w <= 325 and 22 <= height <= 82 and 2.4 <= w/height <= 8
            and area > .62*w*height and x and y and x+w < mask.shape[1] and y+height < mask.shape[0]]


def entry_control(obs, face, label, read_line=None):
    l, t, w, h = face
    hit = obs.evidence.unique((l, t, l+w, t+h), {label}, .85)
    if hit:
        if not (14 <= hit.height <= 65 and 20 <= hit.width <= w):
            return None, "title_without_action"
    elif read_line and obs.complete and not obs.ocr_reused:
        lines = read_line(obs.frame, face) or ()
        if any(SPEND.search(text) or _CTA.search(text) or re.search(r"\d|元|円", text)
               for row in lines if (text := compact(row.get("text"))) != label):
            return None, "button_risk_vetoed"
        line = only(lines)
        if not line or compact(line.get("text")) != label or confidence(line) < .90:
            return None, "title_without_action"
    else:
        return None, "title_without_action"
    control = Control(label, (l+w//2, t+h//2), (w, h), navigates=True)
    return control, "enter_ready" if label == "进入" else "claim_ready"


def retry_unchanged_preview(run, seen, target):
    """A sent tap may have landed during a transition. Retry only the same inert artwork once."""
    previous = run.memo.preview_target
    return (previous is not None and not run.memo.preview_retries and previous.same(target)
            and not seen.facts.get("loot_selected") and seen.complete and not seen.read.provisional
            and not seen.obs.ocr_reused and seen.obs.reused_from is None and seen.raw.level == Risk.CLEAR
            and run.streak >= 3 and seen.obs.at - run.last_input_at >= 3.0)


def next_preview(run, seen):
    """Recheck the live card at dispatch. Remember only local thumbnails within this search."""
    if len(run.memo.inspected) >= 32:
        return None
    for name, target in seen.read.controls.items():
        if not name.startswith("预览赛事卡"):
            continue
        x, y = target.point
        crop = seen.obs.frame[y-34:y+34, x-50:x+50]
        if crop.shape[:2] != (68, 100):
            continue
        tile = cv2.resize(crop, (24, 16), interpolation=cv2.INTER_AREA)
        if any(_same_tile(tile, old) for old in run.memo.inspected):
            continue
        def remember(_facts, sent, tile=tile):
            run.memo.inspected.append(tile)
            run.memo.preview_uncertain = not sent
        return name, remember
    return None


def _same_tile(tile, old):
    # OCR centroids can shift a few pixels when the same card moves across the display.
    return any(float(cv2.absdiff(tile[1:-1, 2:-2], old[1:15, x:x+20]).mean()) < 12
               for x in (2, 1, 3, 0, 4))


@lru_cache(maxsize=64)
def _template(directory, name):
    data = np.fromfile(directory/(name+".png"), np.uint8)
    sample = cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None
    if sample is None or not cv2.meanStdDev(sample)[1].any():
        raise ValueError("invalid event template")
    return sample


def _tall_scales(frame):
    fh, fw = (int(frame.shape[0]), int(frame.shape[1])) if getattr(frame, "ndim", 0) >= 2 else (720, 1280)
    return (0.92, 1.0, 1.10, 1.15, 1.18, 1.22, 1.25) if (fh <= 730 and fw > 1320) else template_scales(fh, rounded=True)


@lru_cache(maxsize=128)
def _scaled_template(directory, name, scale):
    base = _template(directory, name)
    if base is None or scale == 1.0:
        return base
    sx, sy = scale if isinstance(scale, tuple) else (scale, scale)
    size = max(4, round(base.shape[1] * sx)), max(4, round(base.shape[0] * sy))
    return cv2.resize(base, size, interpolation=cv2.INTER_LINEAR if max(sx, sy) > 1.0 else cv2.INTER_AREA)


def template_peak(frame, directory, name, rect, *, fixed_centers=False, smooth=False, unique_above=None,
                  scales=None):
    samples = ((s, _scaled_template(directory, name, s)) for s in (_tall_scales(frame) if scales is None else scales))
    return best_template_peak(frame, rect, _template(directory, name), samples,
                              fixed_centers=fixed_centers, smooth=smooth, unique_above=unique_above)


def match(frame, directory, name, rect, threshold=.94, *, smooth=False, fixed_centers=False):
    peak = template_peak(frame, directory, name, rect, fixed_centers=fixed_centers, smooth=smooth)
    return peak.center if peak and peak.score >= threshold else None


def image_folder(root):
    """Resolve read-only event art in either host bundle."""
    root = Path(root)
    return root/"resource/image" if (root/"resource/image/daily_loot").is_dir() else root/"assets/resource/image"


def selected_loot(frame, text, images, *, minimum=0.):
    """The rules panel replaces featured rewards on the zero-ticket card."""
    if "每日车辆战利品" not in text or "活动规则" not in text:
        return None
    layout = layout_of_frame(frame)
    tall = layout.canvas_height > 730
    dy = layout.extra_height // 2
    rect = (80, 110, 410, 210+dy) if tall else ((90, 115, 450, 210) if layout.is_ultrawide else (90, 115, 380, 192+dy))
    search_rect = layout.bounds_ltrb_to_canvas(rect, "left")
    if layout.is_ultrawide:
        search_rect = (min(max(0, layout.active_left + rect[0]), search_rect[0]), *search_rect[1:])
    threshold = max(minimum, .86 if tall else .90)
    try:
        peak = template_peak(frame, images/"daily_loot", "free",
                             search_rect, unique_above=threshold)
    except AmbiguousTemplate as exc:
        raise RuntimeError("ambiguous card") from exc
    except (OSError, ValueError, cv2.error) as exc:
        raise RuntimeError("missing template") from exc
    return peak.center if peak and peak.score >= threshold else None


def _live_loot_clock(rows, badge):
    """One active countdown immediately to the left of the verified zero-cost badge."""
    from ..screen_evidence import only
    x, y = badge
    line = list(rows.region((x-215, y-21, x+58, y+21), 0))
    timer = only(w for w in line if w.x < x-34)
    if not timer or timer.score < .94 or abs(timer.y-y) > 6:
        return False
    digits = "".join(re.findall(r"\d", "".join(w.text for w in line if w != timer)))
    if digits not in ("", "0"):
        return False
    match = re.fullmatch(r"([0-9]{1,2})(小时|分)([0-5][0-9])(分|秒)", timer.text)
    if not match:
        return False
    hi, unit, lo, suffix = match.groups()
    limit = {("小时","分"): 24, ("分","秒"): 60}.get((unit, suffix), 0)
    return int(hi) < limit and int(hi)+int(lo) > 0


def selected_claim_tile(frame, words, directory, point, badge, *, button_rect=None):
    """Bind a yellow claim to the selected underline and loot art in the same column."""
    from ..screen_evidence import Evidence, only
    from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND

    rows = Evidence.for_frame(words, frame)
    x, y = point
    h, w = frame.shape[:2]
    if ("活动规则" not in rows.all_text or "每日车辆战利品" not in rows.all_text
            or re.search("俱乐部奖励|单人奖励", rows.all_text) or not 90 <= x <= w-90):
        return None
    if badge is not None:
        if not _live_loot_clock(rows, badge) or re.search("过期|已结束|已截止|已关闭", rows.all_text):
            return None
    else:
        # Prior club rewards have neither a timer nor a ticket badge. A missing
        # template must not turn a printed fare or an unreadable live card into one.
        layout = layout_of_frame(frame)
        band = layout.bounds_ltrb_to_canvas((70, 100, 480, 210), "left")
        for word in rows.region(band, 0):
            if (SPEND.search(word.text) or PRICE_OR_CONFIRMATION.search(word.text)
                    or re.search(r"小时|分钟?|秒|[1-9]\d*票", word.text)
                    or re.fullmatch(r"[今令又A票]?[1-9]\d*", word.text)):
                return None
    if button_rect is not None:
        left, top, width, height = button_rect
        if not (left <= x < left+width and top <= y < top+height):
            return None
    else:
        # The legacy stability sampler also needs a sound button sample.
        label = only(rows.region((x-95, y-54, x+95, y+40), 0))
        patch = frame[y-13:y+13, x-85:x+85]
        if (not label or label.text != "领取" or label.score < .85 or label.point != point
                or (cv2.inRange(patch, (0, 180, 225), (140, 255, 255)) > 0).mean() < .75):
            return None
    bar = cv2.inRange(frame[y+18:], (0, 180, 120), (105, 255, 235))
    lines = cv2.connectedComponentsWithStats(bar)[2][1:].tolist()
    line = only((a, b+y+18, width, height) for a, b, width, height, n in lines
                if 110 <= width <= 330 and 3 <= height <= 16 and n > .65*width*height)
    if not line or abs(line[0]+line[2]/2-x) >= line[2]*.22:
        return None
    scale = max(h/720, layout_of_frame(frame).active_width/1280)
    scales = tuple(dict.fromkeys(round(s*k, 3) for s in (1., scale**.5, scale) for k in (1., 1.125)))
    bounds = (max(0, x-125), max(0, y-round(225*scale)), min(w, x+125), y-35)
    hit = template_peak(frame, directory, "promo_loot_card", bounds, scales=scales)
    if not hit or hit.score < .88 or abs(hit.center[0]-x) > 30:
        return None
    cx, cy = hit.center
    samples = ((y-14,x-60,120,29), (cy-18,cx-30,60,36), (line[1],x-70,140,4))
    if badge is None:
        return samples
    bx, by = badge
    return (*samples, (by-18,bx-30,60,36))


def ticket_icon_roi(layout, left=1020, right=1155, bottom=152):
    return layout.bounds_ltrb_to_canvas(
        (left, 68, right, 166 if layout.is_ultrawide else bottom), "right", v_anchor="top",
        expand_right_for_inset=layout.safe_inset_right if layout.is_ultrawide else 0)


def gallery_ticket(frame, directory):
    layout = layout_of_frame(frame)
    rect = ticket_icon_roi(layout)
    return match(frame, directory, "tickets", rect, .85)


def gallery_reward_caption(frame, rows, directory, read_line):
    from ..daily_gallery_art import gallery_reward_caption as verify
    return verify(frame, rows, directory, read_line)


def gallery(frame, text, directory):
    layout = layout_of_frame(frame)
    bar = frame[:round(layout.y_to_canvas(50, "top")), layout.active_left:layout.active_right]
    if not bar.size or bar.mean() <= 85:
        return None
    if "精选奖励" not in text and not selected_loot(frame, text, directory.parent):
        return None
    return gallery_ticket(frame, directory)


def timed_centers(frame):
    """Visible timed entries only. The bottom of the tile may contain a claim button."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return
    canvas_h, canvas_w = canvas.shape[:2]
    ratio = canvas_h / 720.0 if canvas_h > 730 else 1.0
    if ratio > 1.0:
        y0 = max(0, int(round(480 * ratio)) - 6)
        y1 = min(canvas_h, int(round(511 * ratio)) + 6)
        w_min, w_max = int(round(105 * ratio)), int(round(140 * ratio))
        area_min = int(round(1350 * ratio * ratio))
        center_dx = int(round(81 * ratio))
    elif layout.is_ultrawide:
        y0, y1 = 432, min(canvas_h, 514)
        w_min, w_max, area_min, center_dx = 108, 172, 1350, None
    else:
        y0 = int(round(layout.y_to_canvas(480, "bottom")))
        y1 = int(round(layout.y_to_canvas(511, "bottom")))
        w_min, w_max, area_min, center_dx = 111, 133, 1500, 81
    # Filled red countdown strip at the top, including the small clock.
    b, g, r = cv2.split(canvas[y0:y1])
    mask = ((r > 180) & (b < 145) & (g < 105)).astype("uint8")
    runs = cv2.connectedComponentsWithStats(mask)[2][1:]
    for start, _, width, _, area in runs:
        if not w_min <= width <= w_max or area < area_min:
            continue
        dx = center_dx if center_dx is not None else int(round(81 * (width / 122.0 if width > 133 else 1.0)))
        x = int(start) + dx
        if 60 < x < canvas_w - 60:
            yield x


def gallery_cards(frame, directory, kind, *, timers=timed_centers):
    """Only the unselected timed cards. Old reward tiles have no countdown strip."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return []
    canvas_w = canvas.shape[1]
    dy = int(round(layout.y_to_canvas(509, "bottom") - 509))
    points = []
    pad = round(layout.extra_height * .20)
    for x in timers(canvas):
        if not 96 <= x <= canvas_w - 96:
            continue
        if kind == "credits":
            # The route illustration rotates. Gold is only a ranking hint;
            # the caller still checks the title and entry in two frames.
            tile = canvas[round(layout.y_to_canvas(516, "bottom")):round(layout.y_to_canvas(603, "bottom")), x-76:x+76]
            b, g, r = cv2.split(tile)
            found = ((r > 205) & (g > 150) & (b < 106)).mean() > .045
        elif kind == "hunt":
            found = match(canvas, directory, "trial", (x-87, 509+dy-pad, x+53, 546+dy+pad), .87, fixed_centers=True)
        else:
            found = match(canvas, directory, "cup_"+kind.lower(), (x-60, 526+dy-pad, x+60, 637+dy+pad), .93, fixed_centers=True)
        if found:
            points.append((x, 575 + dy))
    return sorted(points, reverse=True)


def gallery_evidence(obs, images=None):
    """A page marker or a lit bar, ticket meter and carousel can prove browsing context."""
    from .menu_evidence import navigation_modal
    if (obs.frame is None or not action_layout(obs.frame) or not obs.complete or obs.ocr_reused
            or obs.reused_from is not None or obs.once(navigation_modal)):
        return False
    if obs.word("精选奖励", (920, 105, 1278, 295), anchor="right", v_anchor="center", threshold=.8):
        return True
    slots = obs.once(carousel_slots)
    return gallery_context(obs, False, slots) or unlabelled_carousel(obs, slots, images)


def bound_footer(obs, btn):
    from .menu_evidence import button_risk
    faces = footer_faces(obs.frame)
    if len(faces) != 1:
        return False
    x, y, w, h = faces[0]
    layout = action_layout(obs.frame)
    return (layout and layout.active_left+layout.safe_inset_left <= x and x+w <= layout.active_right-layout.safe_inset_right
            and x <= btn.point[0] < x+w and y <= btn.point[1] < y+h
            and not _covered(obs.frame, *btn.point, w/2, h/2)
            and not any(abs(cx-btn.point[0]) < w*.42 for cx, _ in obs.once(carousel_slots))
            and not button_risk(obs, btn.point, button_rect=faces[0]))
