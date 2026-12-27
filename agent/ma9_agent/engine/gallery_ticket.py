"""Review a disputed card ticket for a horizontal gallery swipe only."""
from __future__ import annotations

import re

from ..daily_event_screen import gallery_ticket, image_folder, timed_centers
from ..screen_evidence import compact, confidence, only
from ..screen_risk import dialog_conflict, event_menu_warning, price_near
from ..viewport import action_layout, capture_overlay
from ..vision import load_template
from .evidence import Risk, assess_risk
from .purse import balance_of

_TIME = re.compile(r"\d{1,2}(?:天\d{1,2}小时|小时\d{1,2}分|分\d{1,2}秒)")
_PRICE = re.compile(r"[$¥￥£€]([012])")


def _timer(frame, rows, box):
    """Find the red clock strip immediately to the left of the disputed badge."""
    import cv2

    x, y, w, h = box
    if not 12 <= h <= 44 or not 12 <= w <= 64 or x+w > frame.shape[1] or y+h > frame.shape[0]:
        return None
    left, top = max(0, x - 9*h), max(0, y - h)
    patch = frame[top:y+2*h, left:x+w]
    if not patch.size:
        return None
    blue, green, red = cv2.split(patch)
    mask = ((red > 180) & (blue < 145) & (green < 105)).astype("uint8")
    bands = cv2.connectedComponentsWithStats(mask)[2][1:]
    centers = sorted(timed_centers(frame))
    if len(centers) < 3:
        return None
    good = []
    for a, b, width, height, area in bands.tolist():
        a, b = a+left, b+top
        if (not 3.65*height <= width <= 5*height or not .61*width*height <= area <= .94*width*height
                or not .48*height <= h <= height or not .78*height <= w <= 1.38*height
                or not -2 <= x-a-width <= .35*height or abs(y+h/2-b-height/2) > .2*height
                or not any(abs(c-a-width*.66) <= .5*height for c in centers)):
            continue
        words = [r for r in rows if len(r.get("box") or ()) == 4 and
                 a < r["box"][0]+r["box"][2]/2 < a+width and b < r["box"][1]+r["box"][3]/2 < b+height]
        word = only(words)
        if word and confidence(word) >= .9 and _TIME.fullmatch(compact(word["text"])):
            good.append((a, b, width, height))
    return only(good)


def _icon(frame, directory, clock):
    """Use only the white ticket pictogram from the existing free-ticket art, never its numeral."""
    import cv2

    art = load_template(directory, "daily_events/promo_free_ticket.png", None)
    if art is None:
        return None
    glyph = art[:, 6:26]
    a, b, w, h = clock
    x = a+w
    band = frame[b:b+h, x:x+h]
    if band.shape[:2] != (h, h):
        return None
    peaks = []
    for scale in (1., h/30., h/28., w/136., w/122.):
        sample = cv2.resize(glyph, None, fx=scale, fy=scale)
        sh, sw = sample.shape[:2]
        if sh > h or sw > h:
            continue
        _, score, _, (u, v) = cv2.minMaxLoc(cv2.matchTemplate(band, sample, cv2.TM_CCOEFF_NORMED))
        if score >= .91 and u <= h*.27 and abs(v+sh/2-h/2) <= h*.14:
            peaks.append((score, x+u, b+v, sw, sh))
    if not peaks:
        return None
    _, x, y, w, h = max(peaks)
    return x, y, w, h


def _line(frame, read, roi, expected):
    row = only(read(frame, roi) or ())
    return bool(row and confidence(row) >= .94 and tuple(row.get("box") or ()) == roi
                and compact(row.get("text")) == expected)


def _clear_lane(obs, layout, *, body_x=None):
    """A disputed amount may not excuse a prompt, button or overlay on the swipe path."""
    import cv2

    x0, y = layout.point_to_canvas((280, 585), "center", v_anchor="bottom")
    x1, _ = layout.point_to_canvas((1000, 585), "center", v_anchor="bottom")
    l, t, r, b = x0 - 26, y - 26, x1 + 26, y + 26
    if body_x is not None:
        y = round(layout.y_to_canvas(575, "bottom"))
        l, t, r, b = body_x - 42, y - 33, body_x + 42, y + 33
        if l < 0 or t < 0 or r > obs.frame.shape[1] or b > obs.frame.shape[0]:
            return False
    overlay = capture_overlay(obs.frame)
    if overlay and overlay[0] < r and overlay[2] > l and overlay[1] < b and overlay[3] > t:
        return False
    for word in obs.evidence.words:
        if (l-word.width/2 <= word.x <= r+word.width/2 and t-word.height/2 <= word.y <= b+word.height/2
                and (word.height >= 16 or re.search(r"进入|确认|领取|继续|开始|比赛|关闭|返回|跳过|解锁|[+＋]|BUY|CLAIM|PLAY",
                                                    word.text.upper()))):
            return False
    band = obs.frame[t:b, l:r]
    if not band.size:
        return False
    green = cv2.inRange(band, (0, 182, 125), (112, 255, 255))
    white = cv2.inRange(band, (200, 200, 200), (255, 255, 255))
    control = cv2.bitwise_or(green, white)
    return not cv2.erode(control, cv2.getStructuringElement(cv2.MORPH_RECT, (50, 14))).any()


def _stable_gallery(older, newer):
    if (newer.obs.seq <= older.obs.seq or newer.obs.at <= older.obs.at or newer.obs.apart(older.obs)
            or newer.key != older.key or action_layout(newer.obs.frame) != action_layout(older.obs.frame)):
        return False
    old = older.read.controls
    fresh = newer.read.controls
    return (set(old) == set(fresh) and bool(set(old) & {"返回", "主页"})
            and all(old[k].same(fresh[k]) for k in old))


def _inspect(host, seen, previous=None):
    if (seen.page != "daily_gallery" or seen.facts.get("nav_node") != "daily.gallery" or seen.facts.get("guide")
            or seen.obs.frame is None or not getattr(seen.obs, "complete", False)
            or getattr(seen.obs, "ocr_reused", True) or not balance_of(seen.facts)
            or seen.obs.reused_from is not None
            or not callable(getattr(host, "read_line", None)) or not getattr(host, "root", None)):
        return None
    frame, rows = seen.obs.frame, seen.obs.rows
    layout = action_layout(frame)
    directory = image_folder(host.root)
    if (not layout or not _clear_lane(seen.obs, layout) or "精选奖励" not in seen.obs.text
            or event_menu_warning(frame, rows)
            or dialog_conflict(rows, frame) or re.search(r"费用|再抽|续费|订阅|付费|售价|包月|USD|EUR|CNY|继续|关闭", seen.obs.text)
            or not gallery_ticket(frame, directory / "daily_events")):
        return None
    clean = previous is not None and seen.risk.level == Risk.CLEAR
    if clean:
        row = only(r for r in rows if len(r.get("box") or ()) == 4
                   and abs(r["box"][0]-previous[2]) <= 5 and abs(r["box"][1]-previous[3]) <= 5
                   and re.fullmatch(r"[今令又A][012]", compact(r.get("text"))))
    else:
        row = only(r for r in rows if _PRICE.fullmatch(compact(r.get("text"))))
    if (not row or (not clean and not 0 < confidence(row) < .85) or price_near(rows, row, frame=frame)
            or assess_risk(rows, frame, explained=() if clean else (row,)).level != Risk.CLEAR):
        return None
    box = tuple(row.get("box") or ())
    if len(box) != 4 or not all(type(v) is int and v >= 0 for v in box):
        return None
    x, y, w, h = box
    clock = _timer(frame, rows, box)
    icon = clock and _icon(frame, directory, clock)
    if not icon:
        return None
    a, b, width, height = clock
    ix, iy, iw, ih = icon
    if abs(ix-x) > iw*.3 or abs(iy-y) > ih*.3 or not .35*iw <= x+w-ix-iw <= .95*iw:
        return None
    if any(r is not row and len(r.get("box") or ()) == 4 and
           a+width < r["box"][0]+r["box"][2]/2 <= x+w+height*.5 and
           b <= r["box"][1]+r["box"][3]/2 <= b+height for r in rows):
        return None
    overlay = capture_overlay(frame)
    if overlay and overlay[0] < x+w and overlay[2] > a and overlay[1] < b+height and overlay[3] > b:
        return None
    digit = compact(row["text"])[-1]
    digit_box = ix+round(iw*.9), iy, round(iw*.75), ih
    if (digit_box[0]+digit_box[2] > layout.canvas_width or
            not _line(frame, host.read_line, digit_box, digit)):
        return None
    return (balance_of(seen.facts), digit, ix, iy, tuple(sorted(timed_centers(frame))))


_TRIAL_INTRO = "试驾免费试驾指定豪车,并收集蓝币,为其即将上架的限时卡包做好购买准备"


def _trial_intro_proof(host, seen, *, body_x=None):
    """Prove the exact noninteractive copy and inspect the entire proposed gesture area."""
    obs = seen.obs
    frame, rows = obs.frame, obs.rows
    def reject(cause):
        if callable(getattr(host, "journal", None)):
            host.journal("stage_result", stage="control", page="daily_gallery", method="full_ocr",
                         cause=cause, confirmed=False)
        return None

    if (seen.page != "daily_gallery" or seen.facts.get("nav_node") != "daily.gallery"
            or seen.facts.get("guide") or seen.risk.level != Risk.OFFER
            or sorted(seen.risk.words) != ["蓝币", "购买"] or not balance_of(seen.facts)
            or not obs.complete or obs.ocr_reused or obs.reused_from is not None or frame is None
            or not callable(getattr(host, "read_line", None)) or not getattr(host, "root", None)):
        return reject("wallet_unreadable" if not balance_of(seen.facts) else "trial_context")
    layout = action_layout(frame)
    if (not layout or not _clear_lane(obs, layout, body_x=body_x) or event_menu_warning(frame, rows)
            or dialog_conflict(rows, frame) or not gallery_ticket(frame, image_folder(host.root) / "daily_events")
            or re.search(r"费用|再抽|续费|订阅|付费|售价|包月|USD|EUR|CNY|继续|关闭|广告|[¥￥$£€]", obs.text)):
        return reject("trial_surface")
    centers = tuple(sorted(timed_centers(frame)))
    if len(centers) < 3:
        return reject("timer_anchors")
    clues = [r for r in rows if re.search("蓝币|购买", compact(r.get("text")))]
    if len(clues) != 2 or any(len(r.get("box") or ()) != 4 or confidence(r) < .97 for r in clues):
        return reject("trial_rows")
    clues.sort(key=lambda r: r["box"][1])
    texts = [compact(r.get("text")) for r in clues]
    if ("".join(texts) not in (_TRIAL_INTRO, _TRIAL_INTRO+"。", _TRIAL_INTRO+".")
            or assess_risk(rows, frame, explained=clues).level != Risk.CLEAR):
        return reject("trial_copy")
    x, y, w, h = clues[0]["box"]
    a, b, width, height = clues[1]["box"]
    left = layout.x_to_canvas(84, "left")
    if (not 20 <= h <= 46 or not .7*h <= height <= 1.35*h
            or not .65*h <= b-y <= 1.45*h or abs(a-x) > 12 or abs(x-left) > 30
            or not 14*h <= w <= 28*h or not 3*h <= width <= 14*h
            or not layout.y_to_canvas(220, "center") <= y < b+height <= layout.y_to_canvas(420, "center")):
        return reject("trial_geometry")
    title = only(r for r in rows if compact(r.get("text")).endswith("试驾赛事")
                 and confidence(r) >= .9 and len(r.get("box") or ()) == 4)
    featured = only(r for r in rows if compact(r.get("text")) == "精选奖励"
                    and confidence(r) >= .9 and len(r.get("box") or ()) == 4)
    if not title or not featured:
        return reject("trial_heading")
    tx, ty, tw, th = title["box"]
    fx, fy, fw, fh = featured["box"]
    if (not x-24 <= tx < tx+tw <= x+w+30 or not .9*h <= y-ty <= 3*h
            or not 20 <= th <= 60 or fx <= x+w or abs(fy-ty) > 3*h or not 16 <= fh <= 52):
        return reject("trial_alignment")
    overlay = capture_overlay(frame)
    for r, text in zip(clues, texts):
        l, t, rw, rh = roi = tuple(r["box"])
        if (not 0 <= l < l+rw <= frame.shape[1] or not 0 <= t < t+rh <= frame.shape[0]
                or overlay and l < overlay[2] and l+rw > overlay[0] and t < overlay[3] and t+rh > overlay[1]
                or not _line(frame, host.read_line, roi, text)):
            return reject("trial_reread")
    # The title is a suffix. A preceding Latin word may join or split off on a new
    # capture. Its right edge still locates the same final glyph independently.
    return balance_of(seen.facts), tuple(texts), (x, y, a, b, tx+tw, ty, fx, fy, *centers)


def _review_trial_intro(host, seen):
    obs = seen.obs
    if (not obs.complete or obs.ocr_reused or obs.reused_from is not None
            or event_menu_warning(obs.frame, obs.rows) or dialog_conflict(obs.rows, obs.frame)
            or re.search(r"[¥￥$£€]|支付|取消|广告|确认|售价|充值", obs.text)):
        return None
    previous = None
    for _ in range(2):
        host.clock.sleep(.24)
        fresh = host.gateway.look(force_ocr=True, force_full=True)
        if not _stable_gallery(seen, fresh):
            return None
        proof = _trial_intro_proof(host, fresh)
        if not proof or previous and (proof[:2] != previous[:2] or len(proof[2]) != len(previous[2])
                                      or any(abs(a-b) > 4 for a, b in zip(proof[2], previous[2]))):
            return None
        host.gateway.purse.read(fresh.facts)
        previous, seen = proof, fresh
    return seen


def reviewed_scroll(host, seen):
    """A disputed frame can initiate a review. It cannot provide a control or authorize a swipe."""
    if (seen.page == "daily_gallery" and seen.risk.level == Risk.OFFER
            and sorted(seen.risk.words) == ["蓝币", "购买"] and not seen.facts.get("guide")
            and seen.facts.get("nav_node") == "daily.gallery" and seen.obs.frame is not None):
        return _review_trial_intro(host, seen)
    if (seen.page != "daily_gallery" or seen.risk.level != Risk.OFFER
            or len(seen.risk.words) != 1 or seen.risk.words[0] not in ("$", "¥", "￥", "£", "€")):
        return None
    first = _inspect(host, seen)
    if first is None:
        return None
    for _ in range(2):
        host.clock.sleep(.24)
        fresh = host.gateway.look(force_ocr=True, force_full=True)
        if not _stable_gallery(seen, fresh):
            return None
        current = _inspect(host, fresh, first)
        if current is None or first[:2] != current[:2] or len(first[4]) != len(current[4]):
            return None
        if any(abs(a-b) > 3 for a, b in zip((*first[2:4], *first[4]), (*current[2:4], *current[4]))):
            return None
        host.gateway.purse.read(fresh.facts)
        seen = fresh
    return seen
