"""Page-specific motion and ROI precision policies injected into Gateway via Protocol.

Encapsulates car-detail decorative self-motion discovery, marquee/foil/shutter
noise verification, and critical Start/fuel/TouchDrive/wallet local ROI bounds,
preventing page-specific animation rules from leaking back into ``gateway.py``.
"""
from __future__ import annotations

from difflib import SequenceMatcher
from itertools import combinations, product
import re
from typing import Any, Callable, Mapping

from ..screen_evidence import compact, confidence
from ..viewport import layout_of_frame
from .closeup import one_place
from .diff_motion import (
    GRID, Cells, _DIGIT_OR_CURRENCY, _box_cells, _cell_place, _crisp_step_cells, _dilate_cells,
    _is_pure_symbol, _overlap, changed_cells, lively_cells, new_strokes, smooth_backdrop_ok,
)
from .evidence import Risk, Sighting, assess_risk
from .motion_policy import PageMotionPolicy, reconcile_changed_frame

_SPENDING_WORDS = re.compile(
    r"[¥￥$€£]|买|购|充值|充能|补充|补油|补票|加油|燃料|油|票|蓝币|代币|点券|现金|金币|价|支付|付款|消耗|花费|"
    r"解锁|升级|升星|兑换|礼包|商店|商城|订阅|广告|观看|刷新|抽|开包|"
    r"BUY|PURCHASE|PAY|REFILL|FUEL|TICKET|TOKEN|CREDIT|UNLOCK|UPGRADE|SHOP|STORE|WATCH|\bADS?\b|REFRESH"
)
_STORE_TOGGLE = frozenset({"商店", "免费包", "免费包!", "免费包！"})
_SHUTTER_GLYPHS = frozenset({"自", "目", "日", "口", "回", "白", "三"})
_BAD_SHORT_ASCII = frozenset({
    "BUY", "BUV", "8UY", "PAY", "VIP", "PRO", "ADS", "AD", "USD", "CNY", "RMB", "EUR", "GBP", "JPY",
    "OK", "YES", "GET",
})
_MARQUEE_FORBID = re.compile(
    r"\b(?:BUY|BUV|8UY|PURCHASE|PAY|REFILL|FUEL|TICKET|TOKEN|CREDIT|UNLOCK|UPGRADE|SHOP|STORE|WATCH|ADS?|REFRESH|"
    r"USD|CNY|RMB|EUR|GBP|JPY|HKD|VIP|PRO|SALE|COST|PRICE|DEAL|PACK|PASS|FREE|SKIP|OPEN|GET|YES|OK)\b"
)
_SELF_MOTION_FORBID = re.compile(
    r"(?:开始|比赛|继续|返回|关闭|领取|选择|跳过|重试|免费|特惠|限时|折|赠|礼包|"
    r"BUY|BUV|8UY|PURCHASE|PAY|REFILL|FUEL|TICKET|TOKEN|CREDIT|UNLOCK|UPGRADE|SHOP|STORE|WATCH|ADS?|REFRESH|"
    r"USD|CNY|RMB|EUR|GBP|JPY|HKD|VIP|PRO|SALE|COST|PRICE|DEAL|PACK|PASS|FREE|SKIP|OPEN|GET|YES|OK|"
    r"START|PLAY|NEXT|BACK|CLOSE|CLAIM)"
)
_FORBID_SINGLE_CJK = frozenset("买购币元円票油价费充礼券折惠钻金钱付支兑换确定认取消")
_BALANCE_PLUS = re.compile(r"^(\d{1,3}(?:,\d{3})*|\d+)[+十-]?$")
_CJK = re.compile(r"[\u4e00-\u9fff]")
_CURRENCY = re.compile(r"[¥￥$€£¢₩₽]")
_TICKET_START_RE = re.compile(r"^开始[A今令4]?([012])?$")

DETAIL_DECISION_ROIS: tuple[tuple[str, tuple[int, int, int, int], str, str], ...] = (
    ("start", (968, 602, 1248, 698), "right", "bottom"),
    ("fuel", (495, 642, 595, 696), "center", "bottom"),
)

_DETAIL_SHARED_CORE_ZONES: tuple[tuple[tuple[int, int, int, int], str, str], ...] = (
    ((0, 0, 96, 72), "left", "top"),
    ((540, 22, 598, 58), "right", "top"),
    ((644, 10, 996, 58), "right", "top"),
    ((495, 636, 605, 700), "center", "bottom"),
    ((785, 636, 958, 700), "right", "bottom"),
    ((972, 602, 1250, 700), "right", "bottom"),
)

# Critical controls, decision numbers, and modal popup core on detail: NEVER auto-exempted as peripheral self-motion.
_DETAIL_PROTECTED_ZONES: tuple[tuple[tuple[int, int, int, int], str, str], ...] = (
    *_DETAIL_SHARED_CORE_ZONES,
    ((830, 105, 1148, 435), "right", "top"),
    ((75, 235, 1280, 595), "stretch", "center"),
)

# Static UI core that must stay 100% untouched whenever 3D showroom micro-motion is evaluated.
_DETAIL_STATIC_CORE_ZONES: tuple[tuple[tuple[int, int, int, int], str, str], ...] = (
    *_DETAIL_SHARED_CORE_ZONES,
    ((0, 0, 1280, 66), "stretch", "top"),
    ((750, 100, 1152, 214), "right", "top"),
    ((68, 215, 439, 598), "left", "center"),
    ((68, 215, 439, 598), "left", "stretch"),
    ((68, 600, 336, 700), "left", "bottom"),
)

# Middle-right 3D car & showroom background viewport (disjoint from left stats, top wallet/rating, bottom controls).
_DETAIL_SHOWROOM_CANDIDATES: tuple[tuple[tuple[int, int, int, int], str, str], ...] = (
    ((440, 66, 1280, 720), "stretch", "stretch"),
    ((566, 66, 748, 215), "stretch", "top"),
)


def _zones_cells(zones, frame, *, ultrawide_top: bool = True) -> Cells:
    layout = layout_of_frame(frame)
    place, shape = layout.bounds_ltrb_to_canvas, frame.shape
    cells = Cells().union(*(_box_cells(place(area, anchor, v_anchor=vertical), shape)
                            for area, anchor, vertical in zones))
    if ultrawide_top and layout.is_ultrawide:
        cells |= _box_cells(place((636, 10, 996, 58), "stretch", v_anchor="top"), shape)
    return cells


def _detail_peripheral_envelope(frame) -> Cells:
    if frame is None or not hasattr(frame, "dtype"):
        return Cells()
    return Cells(product(range(GRID[0]), range(GRID[1]))) - _zones_cells(_DETAIL_PROTECTED_ZONES, frame)


def _detail_showroom_envelope(frame, seen: Sighting) -> tuple[Cells, tuple[int, int, int, int] | None]:
    if frame is None or not hasattr(frame, "dtype"):
        return Cells(), None
    blocked = _zones_cells(_DETAIL_STATIC_CORE_ZONES, frame) | (lively_cells(seen) if seen.spec else Cells())
    zone = _zones_cells(_DETAIL_SHOWROOM_CANDIDATES, frame, ultrawide_top=False) - blocked
    if not zone:
        return Cells(), None
    places = [_cell_place(c, frame.shape) for c in zone]
    return zone, (min(p[0] for p in places), min(p[1] for p in places),
                  max(p[2] for p in places), max(p[3] for p in places))


def _clean_marquee_text(raw: str, *, min_letters: int = 6) -> str | None:
    if not raw or _CURRENCY.search(raw) or _CJK.search(raw) or _MARQUEE_FORBID.search(raw):
        return None
    stripped = re.sub(r"(?:^[01](?=[A-Z])|(?<=[A-Z])[01]$)", "", raw.strip())
    letters = "".join(ch for ch in stripped if "A" <= ch <= "Z")
    if _MARQUEE_FORBID.search(stripped) or len(letters) < min_letters:
        return None
    if re.search(r"\d", stripped) and not (len(letters) >= 2 and sum(ch.isdigit() for ch in stripped) <= 4):
        return None
    return stripped


def _is_garage_shutter_icon(row, before: Sighting, after_frame) -> bool:
    import cv2
    import numpy as np

    before_frame = before.obs.frame
    raw = compact(row.get("text"))
    box = row.get("box")
    if (before.page != "detail" or raw not in _SHUTTER_GLYPHS or not box or len(box) != 4
            or before_frame is None or after_frame is None or before_frame is after_frame
            or not hasattr(before_frame, "shape") or not hasattr(after_frame, "shape")
            or before_frame.shape != after_frame.shape):
        return False
    place = layout_of_frame(after_frame).bounds_ltrb_to_canvas
    il, it, ir, ib = place((1156, 100, 1220, 160), "right", v_anchor="top")
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    if not (il <= cx <= ir and it <= cy <= ib):
        return False
    sl, st, sr, sb = (max(0, round(v)) for v in place((1162, 112, 1196, 154), "right", v_anchor="top"))
    sr, sb = min(after_frame.shape[1], sr), min(after_frame.shape[0], sb)
    if sr - sl < 16 or sb - st < 16 or not np.any(cv2.absdiff(before_frame, after_frame) > 16):
        return False
    patch = after_frame[st:sb, sl:sr]
    b, g, r = patch[:, :, 0].astype(int), patch[:, :, 1].astype(int), patch[:, :, 2].astype(int)
    white = (b > 205) & (g > 205) & (r > 205)
    navy = (r < 85) & (g < 95) & (b < 135) & (b >= r - 10) & ((r + g + b) > 15)
    mid = (np.abs(r - g) <= 25) & (b >= r - 15) & (r >= 40)
    return float(white.mean()) >= 0.40 and float((white | navy | mid).mean()) >= 0.92


def _is_self_moving_noise(row, before: Sighting, after_frame, self_moving_places,
                          proof_frames: tuple[Sighting, ...] = ()) -> bool:
    """Zero-new-risk/price/number/button-word filter strictly inside 3-frame proven peripheral self-moving zones."""
    if not self_moving_places or before.page != "detail" or not hasattr(after_frame, "dtype"):
        return False
    box = row.get("box")
    raw = compact(row.get("text"))
    if not raw or not box or len(box) != 4 or not any(_overlap(p, box) for p in self_moving_places):
        return False
    layout = layout_of_frame(after_frame)
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    for area, anchor, vertical in _DETAIL_PROTECTED_ZONES:
        pl, pt, pr, pb = layout.bounds_ltrb_to_canvas(area, anchor, v_anchor=vertical)
        if pl <= cx <= pr and pt <= cy <= pb:
            return False
    if assess_risk([row], after_frame).level is not Risk.CLEAR:
        return False
    upper = raw.upper()
    if (_CURRENCY.search(upper) or "#" in upper
            or _SELF_MOTION_FORBID.search(upper) or _MARQUEE_FORBID.search(upper)
            or upper in _BAD_SHORT_ASCII):
        return False
    no_digits = re.sub(r"\d+", "", upper)
    if (no_digits and _SPENDING_WORDS.search(no_digits)) or re.search(r"\d{2}", upper):
        return False
    if re.search(r"\d", upper):
        history = (before, *(s for s in proof_frames if s is not before))
        if any(old.get("box") and one_place(row, old)
               and compact(old.get("text")).upper().lstrip("0") == upper.lstrip("0")
               for s in history for old in s.obs.rows if re.search(r"\d", compact(old.get("text")))):
            return True
        if confidence(row, 1.0) < 0.65 and any(
            old.get("box") and one_place(row, old) and confidence(old, 1.0) >= 0.85
            for s in history for old in s.obs.rows
        ):
            return True
        return upper in {"0", "1"} and len(upper) == 1
    if _is_pure_symbol(raw):
        return True
    if _CJK.findall(upper):
        if upper == "图纸":
            al, at, ar, ab = layout.bounds_ltrb_to_canvas((60, 78, 170, 176), "left", v_anchor="top")
            scale = layout.canvas_height / 720.0
            return (al <= cx <= ar and at <= cy <= ab and box[3] <= round(15 * scale)
                    and cx >= al + (ar - al) * 0.45 and cy <= at + (ab - at) * 0.35)
        if len(upper) == 1 and upper not in _FORBID_SINGLE_CJK:
            il, it, ir, ib = layout.bounds_ltrb_to_canvas((1156, 100, 1220, 160), "right", v_anchor="top")
            return _is_garage_shutter_icon(row, before, after_frame) if (il <= cx <= ir and it <= cy <= ib) else True
        return False
    letters = re.findall(r"[A-Z]", upper)
    if 1 <= len(letters) <= 3:
        return True
    cl, ct, cr, cb = layout.bounds_ltrb_to_canvas((60, 78, 170, 204), "left", v_anchor="top")
    scale = layout.canvas_height / 720.0
    return bool(letters) and cl <= cx <= cr and ct <= cy <= cb and box[3] <= round(15 * scale)


def _same_top_bar_balance(row, before_rows, frame) -> bool:
    if assess_risk([row]).level is not Risk.CLEAR or not hasattr(frame, "shape"):
        return False
    box = row.get("box")
    if not box or len(box) != 4:
        return False
    _, top, _, bot = layout_of_frame(frame).bounds_ltrb_to_canvas((0, 0, 1280, 64), "left", v_anchor="top")
    if not (top <= box[1] + box[3] / 2 <= bot):
        return False
    match = _BALANCE_PLUS.fullmatch(compact(row.get("text")))
    if not match:
        return False
    digits = match.group(1)
    for old in before_rows:
        obox = old.get("box")
        if obox and len(obox) == 4 and one_place(row, old):
            omatch = _BALANCE_PLUS.fullmatch(compact(old.get("text")))
            if omatch and omatch.group(1) == digits:
                return True
    return False


def _static_icon_jitter(before: Sighting, after_frame, row) -> bool:
    import cv2
    import numpy as np

    before_frame = before.obs.frame
    raw = compact(row.get("text"))
    box = row.get("box")
    if (not raw or len(raw) > 3 or re.search(r"\d{2}|[¥￥$€£]", raw)
            or assess_risk([row]).level is not Risk.CLEAR
            or before_frame is None or after_frame is None or before_frame is after_frame
            or not hasattr(before_frame, "shape") or not hasattr(after_frame, "shape")
            or before_frame.shape != after_frame.shape or not box or len(box) != 4):
        return False
    seen_before = any(old.get("box") and one_place(row, old) and confidence(old, 1.0) < 0.6 for old in before.obs.rows)
    if not seen_before:
        layout = layout_of_frame(after_frame)
        cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
        in_icon_slot = False
        for area, anchor, v_anchor, max_conf in (
            ((0, 0, 1280, 64), "stretch", "top", 0.48),
            ((1015, 145, 1096, 224), "right", "top", 0.45),
            ((468, 638, 516, 692), "center", "bottom", 0.60),
        ):
            l, t, r, b = layout.bounds_ltrb_to_canvas(area, anchor, v_anchor=v_anchor)
            if l <= cx <= r and t <= cy <= b and len(raw) == 1 and confidence(row, 1.0) < max_conf:
                if max_conf > 0.50 and not _is_pure_symbol(raw):
                    continue
                in_icon_slot = True
                break
        if not in_icon_slot:
            return False
    h_img, w_img = after_frame.shape[:2]
    x, y, w, h = box
    x0, y0, x1, y1 = max(0, int(x)), max(0, int(y)), min(w_img, int(x + w)), min(h_img, int(y + h))
    if x1 <= x0 or y1 <= y0 or not np.any(cv2.absdiff(before_frame, after_frame) > 16):
        return False
    diff = cv2.absdiff(before_frame[y0:y1, x0:x1], after_frame[y0:y1, x0:x1])
    return int(np.count_nonzero(diff.max(axis=2) > 16)) < 6 and float(diff.mean()) <= 4.0


def _same_ticketed_start_button(row, before: Sighting, frame) -> bool:
    if before.page != "detail" or assess_risk([row], frame).level is not Risk.CLEAR or not hasattr(frame, "shape"):
        return False
    raw = compact(row.get("text")).upper()
    box = row.get("box")
    if not raw or not box or len(box) != 4:
        return False
    sl, st, sr, sb = layout_of_frame(frame).bounds_ltrb_to_canvas((972, 602, 1250, 700), "right", v_anchor="bottom")
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    if not (sl <= cx <= sr and st <= cy <= sb):
        return False
    costs: set[str | None] = set()
    for old in before.obs.rows:
        obox = old.get("box")
        if not obox or len(obox) != 4 or assess_risk([old], frame).level is not Risk.CLEAR:
            continue
        ocx, ocy = obox[0] + obox[2] / 2, obox[1] + obox[3] / 2
        if sl <= ocx <= sr and st <= ocy <= sb:
            if m := _TICKET_START_RE.fullmatch(compact(old.get("text")).upper()):
                costs.add(m.group(1))
    if not costs:
        return False
    if raw == "开始":
        return True
    allowed: set[str] = set()
    for cost in costs:
        if cost is not None:
            for g in ("", "A", "今", "令", "4"):
                if g:
                    allowed.add(f"开始{g}")
                allowed.add(f"{g}{cost}")
                allowed.add(f"开始{g}{cost}")
    return raw in allowed


def _is_store_toggle(row, before_rows, frame) -> bool:
    text = compact(row.get("text"))
    box = row.get("box")
    if text not in _STORE_TOGGLE or not box or len(box) != 4 or not hasattr(frame, "shape"):
        return False
    l, t, r, b = layout_of_frame(frame).bounds_ltrb_to_canvas((960, 0, 1280, 64), "right", v_anchor="top")
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    if not (l <= cx <= r and t <= cy <= b):
        return False
    return any(old.get("box") and compact(old.get("text")) in _STORE_TOGGLE
               and l <= old["box"][0] + old["box"][2] / 2 <= r and t <= old["box"][1] + old["box"][3] / 2 <= b
               for old in before_rows)


def _is_detail_badge_noise(row, before: Sighting, after_frame, moving_places) -> bool:
    raw = compact(row.get("text"))
    box = row.get("box")
    if (before.page != "detail" or not raw or not box or len(box) != 4
            or re.search(r"\d{2}|[¥￥$€£]", raw) or assess_risk([row]).level is not Risk.CLEAR
            or not hasattr(after_frame, "shape")):
        return False
    conf = confidence(row, 1.0)
    layout = layout_of_frame(after_frame)
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    bl, bt, br, bb = layout.bounds_ltrb_to_canvas((170, 160, 218, 196), "left", v_anchor="top")
    if bl <= cx <= br and bt <= cy <= bb:
        return (not _CJK.search(raw) and len(raw) <= 3 and raw.upper() not in _BAD_SHORT_ASCII and conf < 0.60
                and any(old.get("box") and one_place(row, old) and confidence(old, 1.0) < 0.60
                        and not re.search(r"\d{2}|[¥￥$€£]", compact(old.get("text")))
                        for old in before.obs.rows))
    if _DIGIT_OR_CURRENCY.search(raw):
        return False
    ml, mt, mr, mb = layout.bounds_ltrb_to_canvas((0, 268, 62, 376), "left", v_anchor="center")
    if ml <= cx <= mr and mt <= cy <= mb:
        if _is_pure_symbol(raw) or raw in _SHUTTER_GLYPHS:
            return True
        return len(raw) == 1 and conf < 0.50 and bool(moving_places) and any(_overlap(p, box) for p in moving_places)
    al, at, ar, ab = layout.bounds_ltrb_to_canvas((60, 78, 170, 176), "left", v_anchor="top")
    if al <= cx <= ar and at <= cy <= ab:
        if raw in {"图纸", "八", "入", "人"} and box[3] <= round(15 * (layout.canvas_height / 720.0)):
            return cx >= al + (ar - al) * 0.45 and cy <= at + (ab - at) * 0.35
        return not _CJK.search(raw) and len(raw) == 1 and conf < 0.55
    return False


def _is_marquee_scroll(raw: str, ml: float, mt: float, mr: float, mb: float,
                       before: Sighting, proof_frames: tuple[Sighting, ...], layout=None) -> bool:
    clean = _clean_marquee_text(raw, min_letters=1)
    if not clean:
        return False
    cl, ct, cr, cb = layout.bounds_ltrb_to_canvas((60, 160, 170, 204), "left", v_anchor="top") if layout else (0, 0, 0, 0)
    has_before_title = False
    long_titles: set[str] = set()
    for frame_s in (before, *(s for s in proof_frames if s is not before)):
        frame_parts: list[str] = []
        for old in frame_s.obs.rows:
            obox = old.get("box")
            if not obox or len(obox) != 4 or assess_risk([old]).level is not Risk.CLEAR:
                continue
            ocx, ocy = obox[0] + obox[2] / 2, obox[1] + obox[3] / 2
            otext = compact(old.get("text")).upper()
            if cl <= ocx <= cr and ct <= ocy <= cb:
                if mlong := _clean_marquee_text(otext, min_letters=6):
                    long_titles.add(mlong)
            if not (ml <= ocx <= mr and mt <= ocy <= mb):
                continue
            if ofrag := _clean_marquee_text(otext, min_letters=1):
                frame_parts.append(ofrag)
            if frame_s is before and _clean_marquee_text(otext, min_letters=2):
                has_before_title = True
            if olong := _clean_marquee_text(otext, min_letters=6):
                long_titles.add(olong)
        if joined := _clean_marquee_text("".join(frame_parts), min_letters=6):
            long_titles.add(joined)
    if not long_titles or not has_before_title:
        return False
    letters = "".join(ch for ch in clean if "A" <= ch <= "Z")
    long_letters = ["".join(ch for ch in t if "A" <= ch <= "Z") for t in long_titles]
    if len(letters) < 6:
        if any(letters in ol for ol in long_letters):
            return True
        if len(letters) >= 4 and any(ol.endswith(letters[:2]) or ol.startswith(letters[-2:]) for ol in long_letters):
            return True
        return len(long_titles) >= 2 and len(letters) >= 3 and any(
            letters[1:] in ol or letters[:-1] in ol for ol in long_letters)
    if any(any(letters[i:i + 4] in ol for i in range(len(letters) - 3)) for ol in long_letters):
        return True
    return has_before_title and len(long_titles) >= 2


def _is_mini_card_shimmer(row, raw: str, layout, cl: float, ct: float, cr: float, cb: float,
                          before: Sighting, proof_frames: tuple[Sighting, ...]) -> bool:
    box = row["box"]
    scale = layout.canvas_height / 720.0
    digits = sum(ch.isdigit() for ch in raw)
    raw_letters = "".join(ch for ch in raw if "A" <= ch <= "Z")
    model_digits_ok = len(raw_letters) >= 6 and digits <= 4
    if not model_digits_ok and (digits > (1 if box[3] <= round(11 * scale) else 0) or re.search(r"\d{2}", raw)):
        return False
    norm_raw = raw.translate(str.maketrans("01", "OI")) if (digits and not model_digits_ok) else raw
    if _MARQUEE_FORBID.search(norm_raw):
        return False
    letters = "".join(ch for ch in norm_raw if "A" <= ch <= "Z")
    if (box[3] <= round(7 * scale) and digits <= 1 and 1 <= len(letters) <= 4
            and norm_raw not in _BAD_SHORT_ASCII and letters not in _BAD_SHORT_ASCII
            and confidence(row, 1.0) < 0.70):
        return True
    tl, tt, tr, tb = layout.bounds_ltrb_to_canvas((165, 90, 445, 166), "left", v_anchor="top")
    refs = []
    for frame_s in (before, *(s for s in proof_frames if s is not before)):
        for old in frame_s.obs.rows:
            obox = old.get("box")
            if not obox or len(obox) != 4 or assess_risk([old]).level is not Risk.CLEAR:
                continue
            ocx, ocy = obox[0] + obox[2] / 2, obox[1] + obox[3] / 2
            if (tl <= ocx <= tr and tt <= ocy <= tb) or (cl <= ocx <= cr and ct <= ocy <= cb):
                orig_upper = str(old.get("text") or "").upper()
                oraw = compact(orig_upper)
                if oraw and not _CURRENCY.search(oraw) and not _CJK.search(oraw) and (
                    not re.search(r"\d", oraw) or len(re.findall(r"[A-Z]", oraw)) >= 6
                ):
                    refs.append(oraw)
                    refs.extend(re.findall(r"[A-Z]{3,}", orig_upper))
    if 2 <= len(letters) <= 3 and box[3] <= round(13 * scale) and letters not in _BAD_SHORT_ASCII:
        return digits == 0 and any(letters in ref for ref in refs if 3 <= len(ref) <= 5)
    min_len = 4 if box[3] <= round(13 * scale) else 5
    if len(letters) < min_len:
        return False
    if len(letters) == 4:
        return any(letters in ref for ref in refs)
    return any(SequenceMatcher(None, norm_raw, ref).ratio() >= 0.48 for ref in refs)


def _is_car_title_scroll(row, before: Sighting, after_frame, proof_frames: tuple[Sighting, ...] = ()) -> bool:
    if before.page != "detail" or assess_risk([row]).level is not Risk.CLEAR or not hasattr(after_frame, "shape"):
        return False
    raw = compact(row.get("text")).upper()
    box = row.get("box")
    if not raw or not box or len(box) != 4 or _CURRENCY.search(raw) or _CJK.search(raw):
        return False
    layout = layout_of_frame(after_frame)
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    ml, mt, mr, mb = layout.bounds_ltrb_to_canvas((165, 116, 462, 166), "left", v_anchor="top")
    if ml <= cx <= mr and mt <= cy <= mb:
        return _is_marquee_scroll(raw, ml, mt, mr, mb, before, proof_frames, layout)
    cl, ct, cr, cb = layout.bounds_ltrb_to_canvas((60, 78, 170, 204), "left", v_anchor="top")
    if cl <= cx <= cr and ct <= cy <= cb and box[3] <= round(24 * (layout.canvas_height / 720.0)):
        return _is_mini_card_shimmer(row, raw, layout, cl, ct, cr, cb, before, proof_frames)
    return False


class DetailMotionGuard:
    """Default ``PageMotionPolicy`` for car-detail and shared top-bar UI jitter."""

    def decision_rois(self, page: str | None) -> tuple[tuple[str, tuple[int, int, int, int], str, str], ...]:
        return DETAIL_DECISION_ROIS if page == "detail" else ()

    def preserved_rows(self, seen: Sighting, frame: Any, places: Any) -> list[dict]:
        score = seen.facts.get("score")
        if seen.page != "detail" or type(score) is not int or not hasattr(frame, "shape"):
            return []
        formatted = f"{score:,}"
        if any(compact(r.get("text")) in (formatted, str(score)) for r in seen.obs.rows):
            return []
        sbox = [round(v) for v in layout_of_frame(frame).roi_xywh_to_canvas((945, 122, 92, 34), "right", v_anchor="top")]
        if any(_overlap(p, sbox) for p in places):
            return []
        return [{"text": formatted, "confidence": 1.0, "box": sbox}]

    def mute_diff_regions(self, seen: Sighting, frame: Any) -> list[tuple[int, int, int, int]]:
        if seen.page != "detail" or not hasattr(frame, "shape"):
            return []
        ml, mt, mr, mb = layout_of_frame(frame).bounds_ltrb_to_canvas((165, 116, 462, 166), "left", v_anchor="top")
        if any(r.get("box") and len(r["box"]) == 4
               and ml <= r["box"][0] + r["box"][2] / 2 <= mr and mt <= r["box"][1] + r["box"][3] / 2 <= mb
               and _clean_marquee_text(compact(r.get("text")).upper(), min_letters=6)
               for r in seen.obs.rows):
            return [(int(ml), int(mt), int(mr), int(mb))]
        return []

    def discover_self_motion(self, proof: Any, *, starting: bool = True,
                             changed_fn: Callable[..., Cells] = changed_cells) -> tuple[Cells, Cells]:
        if proof.seen.page != "detail":
            return Cells(), Cells()
        frames = [seen.obs for seen in proof.read if seen.complete][:4]
        if len(frames) < (3 if starting else 2) or not hasattr(frames[0].frame, "dtype"):
            return Cells(), Cells()
        shape = frames[0].frame.shape
        envelope = _detail_peripheral_envelope(frames[0].frame)
        if not envelope:
            return Cells(), Cells()
        place = layout_of_frame(frames[0].frame).bounds_ltrb_to_canvas
        periodic = _zones_cells((
            ((40, 78, 170, 204), "left", "top"), ((168, 156, 306, 204), "left", "top"),
            ((364, 0, 392, 26), "left", "top"), ((578, 0, 640, 30), "left", "top"),
            ((0, 268, 64, 420), "left", "center"), ((340, 600, 430, 690), "left", "bottom"),
        ), frames[0].frame, ultrawide_top=False) & envelope
        if self.mute_diff_regions(proof.seen, frames[0].frame):
            periodic |= _box_cells(place((165, 116, 462, 166), "left", v_anchor="top"), shape) & envelope
        detect = (lambda a, b: changed_cells(a, b, limit=5.0, level=8, strokes=3)) if changed_fn is changed_cells else changed_fn
        raw_changed = Cells().union(*(detect(a.frame, b.frame) & envelope for a, b in combinations(frames, 2)))
        if not raw_changed and not periodic:
            return Cells(), Cells()
        self_moving = set(_dilate_cells(raw_changed, envelope)) | set(periodic)
        crown_cells = _box_cells(place((228, 0, 316, 60), "left", v_anchor="top"), shape)
        for widget_area, anchor, vertical in (
            ((60, 78, 170, 204), "left", "top"), ((165, 116, 462, 166), "left", "top"),
            ((168, 156, 290, 206), "left", "top"), ((472, 138, 566, 226), "left", "top"),
            ((16, 268, 62, 346), "left", "center"), ((1156, 100, 1220, 160), "right", "top"),
            ((340, 600, 430, 690), "left", "bottom"),
        ):
            wcells = _box_cells(place(widget_area, anchor, v_anchor=vertical), shape) & envelope
            if raw_changed & wcells:
                self_moving |= wcells
        sm_frozen = Cells(self_moving)
        crisp = Cells().union(*(_crisp_step_cells(a.frame, b.frame, sm_frozen) for a, b in zip(frames, frames[1:])))
        stroke_moving = (sm_frozen - crown_cells) | (
            _dilate_cells(_dilate_cells(crisp, sm_frozen), sm_frozen) if crisp else Cells()
        )
        return sm_frozen, stroke_moving

    def discover_smooth_backdrop(self, proof: Any, *, starting: bool = True,
                                 changed_fn: Callable[..., Cells] = changed_cells
                                 ) -> tuple[Cells, tuple[int, int, int, int] | None]:
        if not starting or proof.seen.page != "detail" or changed_fn is not changed_cells:
            return Cells(), None
        frames = [seen.obs for seen in proof.read if seen.complete and not seen.obs.ocr_reused][:4]
        if (len(frames) < 3 or getattr(frames[0].frame, "ndim", 0) != 3
                or str(getattr(frames[0].frame, "dtype", "")) != "uint8"):
            return Cells(), None
        zone, bounds = _detail_showroom_envelope(frames[0].frame, proof.seen)
        if not zone or bounds is None:
            return Cells(), None
        proven = Cells()
        for newer, older in zip(frames, frames[1:3]):
            if older.frame is None or newer.frame is None or older.frame.shape != newer.frame.shape:
                return Cells(), None
            pair = changed_cells(older.frame, newer.frame) & zone
            if pair and not smooth_backdrop_ok(older.frame, newer.frame, pair, bounds):
                return Cells(), None
            proven |= pair
        return (zone, bounds) if proven else (Cells(), None)

    def verify_smooth_backdrop(self, seen: Sighting, fresh: Any, backdrop_news: Cells,
                               bounds: tuple[int, int, int, int] | None) -> bool:
        return (seen.page == "detail" and bool(backdrop_news) and bounds is not None
                and smooth_backdrop_ok(seen.obs.frame, fresh.frame, backdrop_news, bounds))

    def effective_self_moving(self, before: Sighting, moving: Cells, self_moving: Cells,
                              proof_frames: tuple[Sighting, ...]) -> Cells:
        return self_moving or (moving if before.page == "detail" and len(proof_frames) >= 3 else Cells())

    def explain_word(self, row: Mapping[str, Any], before: Sighting, after_frame: Any, *,
                     moving_places: Any, self_moving_places: Any, proof_frames: tuple[Sighting, ...]) -> str | None:
        if (_same_ticketed_start_button(row, before, after_frame)
                or _same_top_bar_balance(row, before.obs.rows, after_frame)
                or _static_icon_jitter(before, after_frame, row)):
            return "known"
        if (_is_store_toggle(row, before.obs.rows, after_frame)
                or _is_car_title_scroll(row, before, after_frame, proof_frames)):
            return "clock"
        if (_is_garage_shutter_icon(row, before, after_frame)
                or _is_detail_badge_noise(row, before, after_frame, moving_places or self_moving_places)
                or _is_self_moving_noise(row, before, after_frame, self_moving_places, proof_frames)):
            return "known"
        return None


DEFAULT_MOTION_GUARD: PageMotionPolicy = DetailMotionGuard()


def unexplained(before: Sighting, after: Sighting, cells: Cells, strokes=new_strokes, moving=Cells(), size=0,
                *, allow_icon_jitter: bool = False, proof_frames: tuple[Sighting, ...] = (),
                self_moving: Cells = Cells(), backdrop_moving: Cells = Cells(),
                motion_policy: PageMotionPolicy = DEFAULT_MOTION_GUARD) -> str | None:
    """Reconcile changed cells via ``motion_policy`` (defaults to ``DEFAULT_MOTION_GUARD``)."""
    return reconcile_changed_frame(
        before, after, cells, strokes=strokes, moving=moving, size=size,
        allow_icon_jitter=allow_icon_jitter, proof_frames=proof_frames,
        self_moving=self_moving, backdrop_moving=backdrop_moving, motion_policy=motion_policy,
    )
