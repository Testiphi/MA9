"""Text anchors for the daily carousel. Only navigate to a preview or event details."""
from __future__ import annotations

import re

import cv2

from ..daily_event_screen import gallery_ticket, timed_centers
from ..daily_gallery_art import gallery_line
from ..screen_evidence import compact, confidence, only
from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND
from ..viewport import action_layout, capture_overlay
from .evidence import Control, Risk, assess_risk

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
    if len(slots) >= 2:
        return True
    # Completed cards can lose every clock. Look for three tall gutters at card pitch.
    band = frame[round(.72*h):round(.94*h), :right]
    dark = cv2.inRange(band, (0, 0, 0), (80, 80, 80))
    gaps = cv2.connectedComponentsWithStats((dark.mean(axis=0, keepdims=True) > 225).astype("uint8"))[2]
    xs = [x for x, _, width, _, _ in gaps[1:].tolist() if .005*h <= width <= .035*h]
    return any(.22*h < b-a < .31*h and abs(c-b-(b-a)) < .04*h for a, b, c in zip(xs, xs[1:], xs[2:]))


def poster_rows(obs, slots):
    """Explain only the noninteractive hero heading and its aligned rule paragraph."""
    from .daily_condition_parser import read_header_text
    from .menu_evidence import _button_face, navigation_modal

    if ("充值" not in obs.text or len(slots) < 2 or not obs.complete or obs.ocr_reused
            or not gallery_context(obs, False, slots) or obs.once(navigation_modal)):
        return ()
    layout = action_layout(obs.frame)
    if not layout:
        return ()
    h, left = layout.canvas_height, layout.active_left
    rows = []
    for row in obs.rows:
        if confidence(row) < .85 or len(row.get("box") or ()) != 4:
            continue
        x, y, w, height = row["box"]
        if left <= x < x+w < left+.52*layout.active_width and .24*h < y < y+height < .57*h:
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
