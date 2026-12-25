"""Stop, frame ownership and local evidence for one Gauntlet daily run."""
from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Callable
import json
import re
from pathlib import Path
import unicodedata
from uuid import uuid4

import cv2
import numpy as np

from .common_popups import CommonPopupKind, PopupCategory, classify_common_popup, guide_controls, is_checkbox_guide
from .currency_guard import is_forbidden_purchase_visual
from .mp_control import cancellable_sleep, click, stopping
from .mp_stats import parse_top_bar_currencies
from .screen_risk import CRITICAL as _CRITICAL, SPEND as _SPEND, spend_text, store_grid, price_near, vehicle_risk_rows, daily_loot_bg_risk_rows
from .viewport import full_frame_roi, layout_of_frame, to_height_720p, try_to_height_720p


FULL = (0, 0, 1280, 720)
_NEW_FRAME = object()


def _validate_guard_frame(frame):
    """Accept canonical Expand canvases or ADB short-side-720 landscape frames."""
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3 or frame.dtype != np.uint8:
        raise Halt("invalid_frame")
    h, w = frame.shape[:2]
    if (h == 720 and 1280 <= w <= 2160) or (w == 1280 and 720 <= h <= 1080):
        return frame
    if h == 720 and 900 <= w < 1280:
        canvas, _ = to_height_720p(frame)
        return canvas
    raise Halt("invalid_frame")


def compact(text):
    return "".join(unicodedata.normalize("NFKC", str(text)).upper().split())


def merged(words):
    return "".join(compact(w.get("text", "")) for w in words)


def join_ticket_parts(words, *, frame=None):
    """Join only adjacent high-confidence pieces of the same counter."""
    import re
    from .gauntlet_controls import center, inside, credible
    roi = layout_of_frame(frame).roi_xywh_to_canvas((465, 134, 169, 37), "center", v_anchor="top")
    rows = sorted((r for r in words if compact(r.get("text",""))
                   and inside(center(r, frame=frame), roi)), key=lambda r: center(r, frame=frame)[0])
    if len(rows) != 2 or not all(map(credible,rows)):
        return words
    a, b = rows
    x, y, w, h = a["box"]
    u, v, width, height = b["box"]
    if (not re.fullmatch("[0-5]", compact(a["text"])) or compact(b["text"]) != "/5"
            or abs(center(a, frame=frame)[1]-center(b, frame=frame)[1]) > 6 or not -4 <= u-x-w <= 7
            or not 35 <= u+width-x <= 83):
        return words
    return [r for r in words if r not in rows] + [dict(
        text=merged(rows), confidence=min(r["confidence"] for r in rows),
        box=[x,min(y,v),u+width-x,max(y+h,v+height)-min(y,v)], source="joined_ticket")]


def faint_ticket_fragment(frame, row, shift):
    """Locate a weak fragment, never infer its value. The red digit can shift inside the bar."""
    layout = layout_of_frame(frame)
    dx = int(round(layout.x_to_canvas(0, "center")))
    x, y, w, h = row["box"]
    if (not 0 <= row.get("confidence", 1) < .55 or not 0 < w <= 24 or not 0 < h <= 29
            or not re.fullmatch("[0-9A-Z.·_—-]?", compact(row["text"]))):
        return False
    rel_x = x - dx - shift
    if 489 <= rel_x <= 505:
        return True
    if not shift or not 505 < rel_x <= 523 or abs(y+h/2-150) > 6:
        return False
    # Short countdown: the orange ticket moves left farther than the digit.
    # Require a separate red glyph on the black strip under this OCR box.
    left = 495 + dx + shift
    b, g, r = cv2.split(frame[134:168, left:left+50])
    ink = ((r > 188) & (g < 70) & (b < 139)).astype(np.uint8)
    shapes = [s for s in cv2.connectedComponentsWithStats(ink)[2][1:] if s[4] >= 25]
    if len(shapes) != 1:
        return False
    dx_s, dy_s, width, height, pixels = shapes[0]
    return (8 <= width <= 22 and 18 <= height <= 27 and 50 <= pixels <= 260
            and abs(left+dx_s+width/2-x-w/2) <= 5 and abs(134+dy_s+height/2-y-h/2) <= 6)


def overlapping_ticket_parts(rows):
    """Two OCR boxes can share the slash. Return a constraint, never a ticket count."""
    if len(rows) != 2:
        return None
    a,b = sorted(rows, key=lambda r: r["box"][0])
    x,y,w,h = a["box"]
    u,v,width,height = b["box"]
    if (not re.fullmatch(r"[0-5]/", compact(a["text"])) or compact(b["text"]) != "/5"
            or not all(.8 <= r.get("confidence",0) <= 1 for r in rows)
            or not 1 <= x+w-u <= 14 or not 35 <= u+width-x <= 83
            or abs(y+h/2-v-height/2) > 5):
        return None
    return compact(a["text"]) + "5"


class Halt(Exception):
    """End the current run, including nested reads. Never request another frame."""

    def __init__(self, reason, status="stop_safety_blocked"):
        super().__init__(reason)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class GuardedHook:
    """A hook can share the caller's frame and balance without changing its public API."""
    run: Callable

    def __call__(self, context, *args, **kwargs):
        return self.run(context, *args, guard=None, **kwargs)


@dataclass(frozen=True)
class Sample:
    frame: np.ndarray
    words: list[dict]
    blue: int | None
    coins: int | None


def garage_edge_words(frame, rows):
    """A clipped blue card's brand strip can read as an isolated dollar sign."""
    text = merged(rows)
    if ("车辆选择" not in text or "赛道选择车辆" not in text or "自动选择" not in text
            or not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3):
        return rows
    fh, fw = frame.shape[:2]
    if fw < 1280 or fh < 720:
        return rows
    layout = layout_of_frame(frame)
    dy = int(round(layout.y_to_canvas(0, "center")))
    star_ys = (178 + dy, 405 + dy)
    edge_tops = (335 + dy, 562 + dy)
    def fragment(row):
        box = row.get("box") or ()
        if (compact(row.get("text", "")) != "$" or row.get("confidence", 1) >= .70
                or len(box) != 4):
            return False
        x, y, w, h = box
        if price_near(rows, row):
            return False
        # A row of gold stars can yield a tiny isolated "$". Verify the
        # repeated bright shapes across the glyph, not just its location.
        if (row.get("confidence",1)<.15 and 8<=w<=22 and 8<=h<=14
                and 60<=x<=fw-80 and min(abs(y-star_ys[0]),abs(y-star_ys[1]))<=2):
            strip = frame[y-4:y+16,x-55:x+65]
            mask = ((strip[:,:,1]>197)&(strip[:,:,2]>245)).astype(np.uint8)
            centers = sorted(a+width/2 for a,b,width,height,n in
                             cv2.connectedComponentsWithStats(mask)[2][1:]
                             if 9<=width<=13 and 9<=height<=13 and 55<=n<=90)
            if (len(centers)>=5 and all(16<=j-i<=19 for i,j in zip(centers,centers[1:]))
                    and any(53<=c<=55+w+2 for c in centers)):
                return True
        if not (fw - 40 <= x < fw - 20 and fw - 2 <= x+w <= fw and 40 <= h <= 55):
            return False
        for top in edge_tops:
            if not top-12 <= y <= top:
                continue
            brand = frame[top:top+14, fw-26:].mean(axis=(0,1))
            b, g, r = frame[top+35:top+43, fw-26:].mean(axis=(0,1))
            return bool(min(brand) > 145 and b > 120 and b > g+30 and g > r+40 and r < 30)
        return False
    return [row for row in rows if not fragment(row)]


def lineup_words(rows, *, frame=None):
    text = merged(rows)
    layout = layout_of_frame(frame)
    dx = int(round(layout.x_to_canvas(0, "center")))
    dy = int(round(layout.y_to_canvas(0, "center")))
    if ("选择对手" in text and "立即刷新" in text and
            sum(compact(r.get("text")) == "挑战1" for r in rows) == 3):
        # Nickname punctuation, never a standalone currency or an amount.
        def board_name(r):
            b = r.get("box") or ()
            return (len(b)==4 and 326+dy <= b[1] <= 340+dy and 15 <= b[3] <= 34
                    and any(abs(b[0]+b[2]/2-(x+dx))<22 for x in (192,597,1001))
                    and r.get("confidence",0) >= .90 and not price_near(rows,r)
                    and re.fullmatch(r"[一-龥]+€[一-龥]+",compact(r.get("text"))))
        rows = [dict(r, text=r["text"].replace("€","")) if board_name(r) else r for r in rows]
    # An opponent emblem on the challenge lineup produced an isolated ￥.
    # Only remove that weak glyph inside the avatar, never an amount or button.
    if ("挑战" in text and "自动选车" in text and "VS" in text
            and text.count("选择车辆") + text.count("更换车辆") >= 1):
        # The expanded panel moves by one collapsed column per slot.
        # Bind the badge to the same panel's verified vehicle button.
        anchors = [137 + dx]
        for item in rows:
            b = item.get("box") or ()
            if (compact(item.get("text", "")) in ("更换车辆", "选择车辆")
                    and item.get("confidence", 0) >= .90 and len(b) == 4
                    and 480+dy <= b[1] <= 512+dy and 0 < b[2] <= 180):
                anchors.extend(137 + dx + offset for offset in (113, 227, 340, 454)
                               if abs(b[0] + b[2]/2 - (625 + dx) - offset) <= 14)
        def emblem(row):
            box = row.get("box") or ()
            if compact(row.get("text")) in ("¥", "£") and price_near(rows, row):
                return False
            # Tiny club badge below the opponent name, distinct from
            # the avatar and outside the controls. Never erase an amount.
            if (compact(row.get("text","")) in ("£", "¥") and row.get("confidence",1)<.25
                    and len(box)==4 and 498+dy<=box[1]<=511+dy and 0<box[2]<=23 and 0<box[3]<=23
                    and any(abs(box[0]-x-52)<=6 for x in anchors)
                    and any(len(name.get("box") or ())==4 and name.get("confidence",0)>=.9
                            and abs(name["box"][0]-box[0])<=9 and 474+dy<=name["box"][1]<=487+dy
                            and compact(name["text"]) for name in rows)):
                return True
            return (compact(row.get("text", "")) == "¥" and row.get("confidence", 1) < .4
                    and len(box) == 4 and any(abs(box[0] - x) <= 12 for x in anchors) and 474+dy <= box[1] <= 510+dy
                    and 0 < box[2] <= 48 and 0 < box[3] <= 45)
        return [r for r in rows if not emblem(r)]
    return rows


def reject_risk(sample, *, words=None, popup=None):
    """Check an entire screen including weak spend words, even outside a dialog."""
    rows = sample.words if words is None else words
    text = merged(lineup_words(rows, frame=sample.frame))
    if popup and popup.category is PopupCategory.SYSTEM_CRITICAL:
        raise Halt("popup:" + popup.kind.value, "stop_handoff_critical")
    if _CRITICAL.search(text):
        raise Halt("account_or_network_interruption", "stop_handoff_critical")
    if not popup and ("恭喜" in text or "欢迎来到对决模式" in text):
        from .passive_screen import passive_screen
        passive = passive_screen(sample.frame, rows)
        if passive:
            raise Halt("passive_screen:" + passive)
    if popup and popup.kind.value in ("reward_animation", "duel_info"):
        raise Halt("passive_screen:" + popup.reason)
    if ("点击任意位置跳过" in text and "你获得了这些奖励" in text
            and ("图纸" in text or "交易价格" in text)):
        raise Halt("unverified_passive_overlay")
    if "欢迎来到对决模式" in text and not (
            popup and popup.kind == CommonPopupKind.GAUNTLET_WELCOME_GUIDE and is_checkbox_guide(popup)
            and guide_controls(popup.kind, sample.frame, sample.words)):
        raise Halt("unverified_passive_overlay")
    if popup and popup.category in (PopupCategory.CURRENCY_SAFETY, PopupCategory.INTERRUPTION):
        raise Halt("popup:" + popup.kind.value)
    if store_grid(rows) or _SPEND.search(spend_text(lineup_words(daily_loot_bg_risk_rows(vehicle_risk_rows(rows, sample.frame), sample.frame), frame=sample.frame))) or is_forbidden_purchase_visual(sample.frame):
        raise Halt("spend_or_refill_prompt")


def require_clear(sample, *, words=None, allow_close_x=True):
    """For a nested transaction no other popup may inherit the designated input."""
    rows = sample.words if words is None else words
    popup = classify_common_popup(lineup_words(rows, frame=sample.frame), frame=sample.frame, inspect_loading_overlay=True,
                                  allow_generic_close_x=allow_close_x)
    reject_risk(sample, words=rows, popup=popup)
    if popup:
        raise Halt("unexpected_popup:" + popup.kind.value)


def _map_lines(io, frame, area, factors, minimum):
    left, top, right, bottom = area
    reads = []
    for factor in factors:
        io.check()
        crop = cv2.resize(frame[top:bottom, left:right], None,
                          fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
        rows = io.ocr_fn(io.context, crop, (0, 0, crop.shape[1], crop.shape[0]))
        io.check()
        if len(rows) != 2 or any(not minimum <= r.get("confidence", 0) <= 1 for r in rows):
            break
        reads.append([dict(text=r["text"], confidence=r["confidence"],
                           box=[round(n/factor)+offset for n, offset in
                                zip(r["box"], (left, top, 0, 0))])
                      for r in sorted(rows, key=lambda r: r["box"][1])])
    return reads


class DailyGuard:
    """The latest decision frame is kept in memory, never recaptured on error."""

    def __init__(self, context, capture_fn, ocr_fn, sleep, evidence_dir, *, checkpoint=None):
        self.context = context
        self.checkpoint = checkpoint
        self.capture_fn = capture_fn
        self.ocr_fn = ocr_fn
        self._sleep = cancellable_sleep(context, sleep)
        self.evidence_dir = evidence_dir
        self.frame = None
        self.stage = "observe"
        self.baseline = self.latest = None
        self.decrease = None
        self.readings = 0
        self.nitro_unresponsive = 0
        self.drive_blocked = None
        self.weak_opponent = False
        self.weak_losses = 0

    def check(self):
        if stopping(self.context):
            raise Halt("tasker_stopping", "stopped")
        if self.checkpoint:
            self.checkpoint()

    def wait(self, seconds):
        self.check()
        self._sleep(seconds)
        self.check()

    def invoke(self, hook, *args, verify_return=None):
        """Keep the two-argument boolean contract for injected race drivers.

        The production driver also waits for the caller's receipt before it
        commits a series slot. Reject every non-boolean result without reading.
        """
        self.check()
        if isinstance(hook, GuardedHook):
            if verify_return is not None:
                result = hook.run(self.context, *args, guard=self, verify_return=verify_return)
            else:
                result = hook.run(self.context, *args, guard=self)
        else:
            result = hook(self.context, *args)
            self.check()
            if result is True and verify_return is not None:
                verify_return()
        self.check()
        return result

    def tap(self, point, reason):
        self.check()
        max_w, max_h = (
            (int(self.frame.shape[1]), int(self.frame.shape[0]))
            if isinstance(self.frame, np.ndarray) and self.frame.ndim >= 2
            else (1280, 720)
        )
        if not point or not (0 <= point[0] < max_w and 0 <= point[1] < max_h):
            raise Halt("invalid_target:" + reason, "stop_missing_target")
        success = click(self.context, *point)
        self.check()
        if not success:
            raise Halt(reason, "stop_click_failed")

    def keep(self, frame, stage):
        self.check()
        self.stage = stage
        self.frame = None
        validated = _validate_guard_frame(frame)
        self.frame = validated
        return validated

    def capture(self, stage, *, source=None):
        self.check()
        self.stage = stage
        self.frame = None
        acquire = self.capture_fn if source is None else source
        return self.keep(acquire(self.context), stage)

    def observe(self, frame, words, stage, *, expected_blue=None):
        """Accept only an icon-backed blue balance. Never ignore a visible decrease."""
        kept = self.keep(frame, stage)
        if isinstance(kept, np.ndarray):
            frame = kept
        layout = layout_of_frame(frame)
        raw = [parse_top_bar_currencies([row], layout=layout) for row in words
               if type(row.get("confidence")) in (float, int) and .80 <= row["confidence"] <= 1]
        amounts = {r["blue_tokens"] for r in raw if r["blue_tokens"] is not None}
        gold = {r["coins"] for r in raw if r["coins"] is not None}
        if len(amounts) > 1:
            raise Halt("blue_tokens_conflicting")
        value = parse_top_bar_currencies(words, frame=frame)["blue_tokens"] if amounts else None
        if expected_blue is not None:
            if type(expected_blue) is not int or value != expected_blue or amounts != {expected_blue}:
                raise Halt("ticket_blue_debit_unverified")
        elif self.latest is not None and amounts and min(amounts) < self.latest:
            self.decrease = [self.latest, min(amounts)]
            if value is not None:
                self.latest = value
                self.readings += 1
            raise Halt("blue_tokens_decreased")
        if value is not None:
            if self.baseline is None:
                self.baseline = value
            self.latest = value
            self.readings += 1
        self.check()
        return Sample(frame, words, value, next(iter(gold)) if len(gold) == 1 else None)

    def read(self, stage, *, frame=_NEW_FRAME, expected_blue=None, _review_crest=True):
        if frame is _NEW_FRAME:
            frame = self.capture(stage)
        else:
            kept = self.keep(frame, stage)
            if isinstance(kept, np.ndarray):
                frame = kept
        self.check()
        words = list(self.ocr_fn(self.context, frame, full_frame_roi(frame)))
        self.check()
        layout = layout_of_frame(frame)
        dx_center = int(round(layout.x_to_canvas(0, "center")))
        dy_center = int(round(layout.y_to_canvas(0, "center")))
        dx_right = int(round(layout.x_to_canvas(0, "right")))
        title = merged(words)
        # Notification badge on the top clipboard can flash as a pound
        # sign. Acquire new frames without deleting any risk observation.
        if "自动选车" in title and "挑战" in title and "VS" in title:
            from .screen_risk import clean_pair, isolated_symbols, review_wallet

            def clipboard(image, rows):
                cur_dx = int(round(layout_of_frame(image).x_to_canvas(0, "center")))
                marks = isolated_symbols(image, rows)
                return bool(marks and compact(marks[0]["text"]) == "£"
                            and 0 < marks[0].get("confidence", 1) < .3
                            and 412 + cur_dx <= marks[0]["box"][0] <= 431 + cur_dx and 0 <= marks[0]["box"][1] <= 12)

            if expected_blue is None and clipboard(frame, words):
                initial = self.observe(frame, words, stage)
                unchanged = review_wallet(initial.blue, initial.coins)

                def probe(delay):
                    self.wait(delay)
                    image = self.capture(stage)
                    rows = list(self.ocr_fn(self.context, image, full_frame_roi(image)))
                    self.check()
                    fresh = self.observe(image, rows, stage)
                    if (not all(k in merged(rows) for k in ("自动选车", "挑战", "VS"))
                            or not unchanged(fresh.blue, fresh.coins)):
                        raise Halt("lineup_changed_on_recheck")
                    if clipboard(image, rows):
                        return None
                    require_clear(fresh, allow_close_x=False)
                    return fresh

                checked = clean_pair(probe, interval=.25)
                if checked is None:
                    raise Halt("lineup_changed_on_recheck")
                frame, words = checked.frame, checked.words
                layout = layout_of_frame(frame)
                dx_center = int(round(layout.x_to_canvas(0, "center")))
                dy_center = int(round(layout.y_to_canvas(0, "center")))
                dx_right = int(round(layout.x_to_canvas(0, "right")))
                title = merged(words)
            if "开始" in title and not _SPEND.search(spend_text(words)):
                words = self.opponent_clocks(frame, words)
        if expected_blue is None and "选择对手" in title and "立即刷新" in title:
            words = self.opponent_coin_balance(frame, words)
        # On the opponents page a transition can leave only the final
        # three digits. Never repair a quote or a purchase receipt.
        if (expected_blue is None and "选择对手" in title and "立即刷新" in title
                and type(self.latest) is int and self.latest >= 10000):
            blue_rows = [r for r in words if parse_top_bar_currencies([r], layout=layout)["blue_tokens"] is not None]
            bx0, by0, bw, bh = layout.roi_xywh_to_canvas((684, 8, 97, 40), "right", v_anchor="top")
            if (len(blue_rows) == 1 and blue_rows[0]["box"][0] >= 720 + dx_right
                    and compact(blue_rows[0]["text"]).rstrip("+") == f"{self.latest%1000:03d}"):
                for factor in (3,4):
                    self.check()
                    zoom = cv2.resize(frame[by0:by0+bh, bx0:bx0+bw], None, fx=factor, fy=factor,
                                      interpolation=cv2.INTER_CUBIC)
                    rows = self.ocr_fn(self.context, zoom, (0,0,zoom.shape[1],zoom.shape[0]))
                    if (len(rows)!=1 or rows[0].get("confidence",0)<.95
                            or compact(rows[0]["text"]) != f"{self.latest:,}"):
                        break
                else:
                    words = [r for r in words if r is not blue_rows[0]]
                    words.append(dict(text=f"{self.latest:,}",confidence=.95,box=[bx0,by0,bw,bh],
                                      source="two_scale_blue"))
        if "防御" in title and "挑战" in title and "重置还需" in title and "/22" in title:
            from .gauntlet_controls import center, inside
            counter_roi = layout.roi_xywh_to_canvas((830, 99, 90, 40), "right", v_anchor="top")
            crop_x, crop_y, crop_w, crop_h = layout.roi_xywh_to_canvas((824, 100, 67, 39), "right", v_anchor="top")
            counter_rows = [r for r in words if inside(center(r, frame=frame), counter_roi) and compact(r["text"])]
            if (len(counter_rows)==1 and compact(counter_rows[0]["text"]) in ("0/5+","0/5")
                    and .75 <= counter_rows[0].get("confidence",0) < .90):
                for factor in (3,4):
                    self.check()
                    zoom = cv2.resize(frame[crop_y:crop_y+crop_h, crop_x:crop_x+crop_w],None,fx=factor,fy=factor,
                                      interpolation=cv2.INTER_CUBIC)
                    rows = self.ocr_fn(self.context, zoom, (0,0,zoom.shape[1],zoom.shape[0]))
                    if (len(rows)!=1 or compact(rows[0]["text"])!="0/5"
                            or rows[0].get("confidence",0)<.93):
                        break
                else:
                    words = [r for r in words if r is not counter_rows[0]]
                    words.append(dict(rows[0],box=[crop_x,crop_y,crop_w,crop_h],source="two_scale_lobby_counter"))
        if "对手信息" in title and "用户ID" in title and "挑战失败" not in title:
            words = self.profile_scores(frame, words)
            words = self.profile_labels(frame, words)
        if (sum(compact(w.get("text","")) == "挑战1" for w in words) == 2
                and "立即刷新" in title and "对手" in title):
            from .gauntlet_controls import center, inside
            for base_x in (252,655,1058):
                x = base_x + dx_center
                items = [r for r in words if inside(center(r, frame=frame),(x-145,510+dy_center,290,52)) and compact(r["text"])]
                if len(items)!=1 or compact(items[0]["text"])!="挑战":
                    continue
                for factor in (2,3):
                    self.check()
                    zoom = cv2.resize(frame[509+dy_center:564+dy_center,x+28:x+72], None, fx=factor,fy=factor,
                                      interpolation=cv2.INTER_CUBIC)
                    digits = self.ocr_fn(self.context,zoom,(0,0,zoom.shape[1],zoom.shape[0]))
                    if (len(digits)!=1 or compact(digits[0]["text"])!="1"
                            or digits[0].get("confidence",0)<.95):
                        break
                else:
                    words = [dict(r,text="挑战1",box=[x-63,516+dy_center,123,39],source="two_scale_cost")
                             if r is items[0] else r for r in words]
        if sum(compact(w.get("text","")) == "挑战1" for w in words) == 3:
            import re
            words = join_ticket_parts(words, frame=frame)
            # A shorter refresh countdown re-centres the ticket group.
            # Locate the orange icon, never infer the count from its position.
            b,g,r = cv2.split(frame[134:167,410+dx_center:545+dx_center])
            orange = np.where((r>200)&(g>80)&(g<185)&(b<65))[1]
            shift = 0
            if 260 <= len(orange) <= 520 and 21 <= np.ptp(orange) <= 30:
                shift = int(orange.min()) + 410 - 458
            def counter(w):
                b = w.get("box") or ()
                return (len(b)==4 and 473 <= b[0]+b[2]/2-dx_center-shift <= 578 and 134 <= b[1]+b[3]/2 <= 171)
            header = [r for r in words if counter(r)]
            # A tiny fragment of the red leading digit can be OCR'd as 7.
            # Never use that value. Require two independent enlarged reads.
            substantial = [r for r in header if not faint_ticket_fragment(frame, r, shift)]
            missing_digit = "".join(compact(r["text"]) for r in sorted(
                substantial, key=lambda row: row["box"][0])) == "/5"
            overlap = overlapping_ticket_parts(header)
            if missing_digit or overlap or (not any("/" in compact(r["text"]) for r in header) and all(
                    (re.fullmatch(r"[0-9'’| ]*", compact(r["text"]))
                     or (compact(r["text"]) == "-" and r.get("confidence", 1) < .4
                         and 510 + dx_center <= r["box"][0] <= 545 + dx_center and r["box"][2] <= 18)) for r in header)):
                reads = []
                for factor in ((4,5) if missing_digit else (3,4)):
                    self.check()
                    zoom = cv2.resize(frame[132:169,480+dx_center+shift:589+dx_center+shift], None, fx=factor, fy=factor,
                                      interpolation=cv2.INTER_CUBIC)
                    rows = self.ocr_fn(self.context, zoom, (0,0,zoom.shape[1],zoom.shape[0]))
                    self.check()
                    values = [r for r in rows if compact(r["text"])]
                    if len(values)==1 and values[0].get("confidence",0)>=.90:
                        reads.append(compact(values[0]["text"]))
                if (len(reads)==2 and reads[0]==reads[1] and re.fullmatch(r"[0-5]/5",reads[0])
                        and (not overlap or overlap == reads[0])):
                    words = [r for r in words if not counter(r)]
                    words.append(dict(text=reads[0], box=[490+dx_center+shift,132,80,34], confidence=.90,
                                      source="two_scale_ticket"))
            elif len(header) == 2:
                from .gauntlet_counters import review_ticket_parts
                words = review_ticket_parts(self, frame, words, header)
        from .gauntlet_progress import recover_counter, located
        reward_bounds = layout.bounds_ltrb_to_canvas((480, 125, 800, 225), "center", v_anchor="top")
        reward = any(compact(w.get("text")) == "每日挑战奖励" and located(w, reward_bounds, frame=frame)
                     for w in words)
        if reward or sum(compact(w.get("text")) == "挑战1" for w in words) == 3:
            words = recover_counter(self, frame, words, reward=reward)
        sample = self.observe(frame, words, stage, expected_blue=expected_blue)
        if (_review_crest and expected_blue is None and "选择对手" in title and "立即刷新" in title
                and "¥" in title and sum(compact(w.get("text")) == "挑战1" for w in words) == 3):
            from .gauntlet_crest import review_crest
            return review_crest(self, sample, stage)
        return sample

    def opponent_clocks(self, frame, words):
        """Review only weak seconds digits in the small opponent clocks, never a missing time."""
        clock = re.compile(r"0[0-2]:[0-5]\d\.\d{3}")
        clocks = [r for r in words if clock.fullmatch(compact(r.get("text", "")))]
        if len(clocks) != 5:
            return words
        layout = layout_of_frame(frame)
        y_clock = int(round(layout.y_to_canvas(372, "center")))
        fw = int(frame.shape[1])
        for row in clocks:
            if not .75 <= row.get("confidence", 0) < .95 or len(row.get("box", ())) != 4:
                continue
            x, y, w, h = row["box"]
            cx = round(x+w/2)
            if not (58 <= cx <= fw - 58 and abs(y+h/2-y_clock) <= 4 and 60 <= w <= 82 and 11 <= h <= 22):
                continue
            before = compact(row["text"])
            values = []
            for factor in (3, 4):
                self.check()
                zoom = cv2.resize(frame[y_clock-15:y_clock+15, cx-47:cx+47], None, fx=factor, fy=factor,
                                  interpolation=cv2.INTER_CUBIC)
                rows = self.ocr_fn(self.context, zoom, (0, 0, zoom.shape[1], zoom.shape[0]))
                self.check()
                if len(rows) != 1 or not .97 <= rows[0].get("confidence", 0) <= 1:
                    break
                value = compact(rows[0]["text"])
                if (not clock.fullmatch(value) or value[:4] != before[:4] or value[5:] != before[5:]
                        or value == before or (value.startswith("00:0") and int(value[4]) < 5)):
                    break
                values.append(value)
            if len(values) == 2 and values[0] == values[1]:
                words = [dict(r, text=values[0], original_text=before, source="two_scale_opponent_clock")
                         if r is row else r for r in words]
        return words

    def opponent_coin_balance(self, frame, words):
        """Confirm a misread thousands separator in the balance, never a quote or a modal."""
        from .gauntlet_controls import center, inside
        layout = layout_of_frame(frame)
        roi = layout.roi_xywh_to_canvas((854, 10, 144, 44), "right", v_anchor="top")
        cx0, cy0, cw, ch = layout.roi_xywh_to_canvas((853, 8, 147, 40), "right", v_anchor="top")
        candidates = [r for r in words if inside(center(r, frame=frame), roi)
                      and compact(r.get("text", ""))]
        if len(candidates) != 1:
            return words
        row = candidates[0]
        raw = compact(row["text"])
        if ("." not in raw or not re.fullmatch(r"[1-9]\d{0,2}(?:[.,]\d{3}){1,2}\+", raw)
                or not .90 <= row.get("confidence", 0) <= 1
                or sum(compact(w.get("text")) == "挑战1" for w in words) != 3
                or re.search("确认|确定|取消|是否|购买|支付|CONFIRM|CANCEL", merged(words))
                or is_forbidden_purchase_visual(frame)):
            return words
        value = raw.replace(".", ",")
        for factor in (3, 4):
            self.check()
            zoom = cv2.resize(frame[cy0:cy0+ch, cx0:cx0+cw], None, fx=factor, fy=factor,
                              interpolation=cv2.INTER_CUBIC)
            rows = self.ocr_fn(self.context, zoom, (0, 0, zoom.shape[1], zoom.shape[0]))
            self.check()
            if (len(rows) != 1 or not .93 <= rows[0].get("confidence", 0) <= 1
                    or compact(rows[0]["text"]) != value):
                return words
        return [dict(w, text=value, source="two_scale_coin_balance") if w is row else w for w in words]

    def recheck_bo5(self, sample):
        """Only on a numbered race receipt, outside ticket and purchase operations."""
        from .gauntlet_bo5 import read_banner
        from .screen_risk import clean_pair, review_wallet, weak_receipt_symbol
        if not weak_receipt_symbol(sample.frame, sample.words):
            return sample
        def identity(s):
            return read_banner(s.words, (s.frame.shape[1], s.frame.shape[0]))
        banner = identity(sample)
        if banner[0] is None or banner[1] is None:
            return sample
        unchanged = review_wallet(sample.blue, sample.coins)
        def probe(delay):
            self.wait(delay)
            fresh = self.read("bo5_currency_recheck")
            if identity(fresh) != banner or not unchanged(fresh.blue, fresh.coins):
                raise Halt("bo5_result_changed")
            if weak_receipt_symbol(fresh.frame, fresh.words):
                return None
            require_clear(fresh, allow_close_x=False)
            return fresh

        confirmed = clean_pair(probe, interval=.4)
        if confirmed is None:
            raise Halt("bo5_currency_unconfirmed")
        return confirmed

    def profile_labels(self, frame, words):
        """Re-read short plaques and a missed X without dropping risk rows."""
        from .gauntlet_controls import center, nearby, find_modal_pink_close_x
        from .gauntlet_daily_fsm import card_profile
        from .screen_evidence import confidence
        from .screen_risk import risk_words
        layout = layout_of_frame(frame)
        dx = int(round(layout.x_to_canvas(0, "center")))
        dy = int(round(layout.y_to_canvas(0, "center")))
        close_pt = layout.point_to_canvas((1159, 153), "center", v_anchor="center")
        text = merged(words)
        if ("对手信息" not in text or "用户ID" not in text or risk_words(words)
                or re.search("确认|取消|购买|支付|充值|价格|商店|是否|确定|CONFIRM|CANCEL", text)
                or store_grid(words) or is_forbidden_purchase_visual(frame)
                or not nearby(find_modal_pink_close_x(frame), close_pt, 12)):
            return words

        from .gauntlet_plaques import review_short_fields
        words = review_short_fields(self, frame, words)

        def probe(crop, factor):
            self.check()
            zoom = cv2.resize(crop, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
            rows = self.ocr_fn(self.context, zoom, (0, 0, zoom.shape[1], zoom.shape[0]))
            self.check()
            return rows

        for base_x in (152, 371, 590, 809, 1028):
            x = base_x + dx
            cy = 464 + dy
            cells = [r for r in words if (p := center(r, frame=frame)) and abs(p[0]-x)<=83 and abs(p[1]-cy)<=15
                     and compact(r.get("text", ""))]
            if len(cells) not in (1, 2):
                continue
            cells.sort(key=lambda r: center(r, frame=frame)[0])
            digits = compact(cells[0]["text"])
            grade = compact(cells[1]["text"]) if len(cells) == 2 else ""
            # The right stroke of the numeric plaque can merge with its adjacent
            # grade. Re-read both fields together, without guessing the letter.
            boxed = (re.fullmatch(r"[1-5][,.]\d{3}", digits) and re.fullmatch("[同口□J][RSABCD]", grade)
                     and cells[0].get("confidence", 0) >= .85 and 0 < cells[1].get("confidence", 1) < .70
                     and abs(center(cells[0], frame=frame)[0]-x) <= 12 and abs(center(cells[1], frame=frame)[0]-x-58) <= 8
                     and 29 <= cells[1]["box"][2] <= 51 and 23 <= cells[1]["box"][3] <= 42)
            # A reflection over a merged rating can turn the letter into □.
            # Never infer it from the rating or copy it from an earlier frame.
            score_conf = confidence(cells[0])
            # An invalid fifth digit after a thousands separator can be the
            # outlined D. Require a separate double read of the grade itself
            # in addition to both full plaque reads, also for faint squares.
            extra_grade = digits.endswith("0") or score_conf < .85
            square = (len(cells) == 1 and re.fullmatch(r"[1-5][,.]\d{3}[□0]", digits)
                      and .75 <= score_conf <= 1 and (digits[-1] != "0" or score_conf < .90)
                      and abs(center(cells[0], frame=frame)[0]-x-15) <= 8 and abs(center(cells[0], frame=frame)[1]-cy) <= 5
                      and 115 <= cells[0]["box"][2] <= 145 and 30 <= cells[0]["box"][3] <= 42)
            if boxed or square:
                expected = digits[:-1] if square else digits
                confirmed = "" if square else grade[-1]
                crop = frame[448+dy:480+dy, x-36:x+78] if square else frame[444+dy:484+dy, x-35:x+79]
                if square and digits.endswith("0"):
                    crop = frame[449+dy:479+dy, x-33:x+77]
                for factor in (3, 4):
                    pair = probe(crop, factor)
                    if (len(pair) != 2 or risk_words(pair)
                            or not all(center(r) and (.95 if square else .90) <= r.get("confidence", 0) <= 1
                                       for r in pair)):
                        break
                    value, letter = sorted(pair, key=lambda r: center(r)[0])
                    current = compact(letter["text"])
                    if (compact(value["text"]) != expected or not re.fullmatch("[RSABCD]", current)
                            or (confirmed and current != confirmed)
                            or abs(center(value)[0]/factor-35) > 9
                            or abs(center(letter)[0]/factor-96) > 7):
                        break
                    if square and extra_grade:
                        glyph = probe(frame[448+dy:480+dy, x+46:x+76], factor)
                        if (len(glyph) != 1 or current != "D" or compact(glyph[0]["text"]) != current
                                or not .95 <= confidence(glyph[0]) <= 1
                                or not center(glyph[0]) or not nearby(tuple(n/factor for n in center(glyph[0])),
                                                                     (15, 16), 5)):
                            break
                    confirmed = current
                else:
                    words = [dict(r, text=expected+confirmed if square else confirmed,
                                  confidence=.95 if square else .90, source="two_scale_profile_grade")
                             if r is cells[-1] else r for r in words]
                continue
            if (not re.fullmatch(r"[3-9]\d{2}", digits) or cells[0].get("confidence", 0) < .9
                    or abs(center(cells[0], frame=frame)[0]-x)>12 or not 24<=cells[0]["box"][3]<=42
                    or (grade and (grade not in ("C", "D") or abs(center(cells[1], frame=frame)[0]-x-42)>9))
                    or not grade and not 95<=cells[0]["box"][2]<=118):
                continue
            for factor in ((3, 4) if grade else (2, 4)):
                rows = probe(frame[447+dy:481+dy, x-30:x+61], factor)
                if len(rows)!=2 or not all(center(r) and r.get("confidence", 0)>=(.88 if len(cells)==2 else .9)
                                           for r in rows):
                    break
                a, b = sorted(rows, key=lambda r: center(r)[0])
                if (compact(a["text"])!=digits or compact(b["text"]) not in ("C", "D")
                        or (grade and grade!=compact(b["text"])) or abs(center(a)[0]/factor-25)>8
                        or abs(center(b)[0]/factor-72)>7):
                    break
                grade = compact(b["text"])
            else:
                words = [r for r in words if all(r is not c for c in cells)]
                words.append(dict(text=digits+grade, confidence=.88, box=[x-30,447+dy,91,34],
                                  source="two_scale_short_profile"))
        reliable = [r for r in words if r.get("confidence", 1) >= .55]
        if not card_profile(reliable, frame, words):
            return words
        # The circular GP badge sometimes fuses with its digits as G1,234.
        # Verify the full badge and exactly the same digits at two scales.
        # No assumptions about the player's ID format are needed.
        gp_pt = layout.point_to_canvas((323, 239), "center", v_anchor="center")
        for row in reliable:
            match = re.fullmatch(r"G(\d{1,2},\d{3}|\d{3,5})", compact(row.get("text", "")))
            if not match or not nearby(center(row, frame=frame), gp_pt, 10):
                continue
            for factor in (3,4):
                parts = probe(frame[219+dy:257+dy,239+dx:387+dx], factor)
                if not all(center(r) for r in parts) or risk_words(parts):
                    break
                parts = sorted((r for r in parts if center(r)[0] > 32*factor), key=lambda r: center(r)[0])
                if (len(parts) != 2 or not all(r.get("confidence", 0) >= .90 for r in parts)
                        or compact(parts[0]["text"]) != "GP" or compact(parts[1]["text"]) != match[1]
                        or abs(center(parts[0])[0]/factor-58)>5 or abs(center(parts[1])[0]/factor-96)>8):
                    break
            else:
                words = [dict(r,text="GP"+match[1],source="two_scale_gp",confidence=.9)
                         if r is row else r for r in words]
            break
        if any(compact(r.get("text", ""))=="X" and nearby(center(r, frame=frame),close_pt,30) for r in reliable):
            return words
        rx, ry = 1125+dx, 120+dy
        for factor in (3, 4):
            rows = probe(frame[ry:ry+64, rx:rx+68], factor)
            if risk_words(rows) or any(compact(r.get("text", "")) not in ("", "X") for r in rows):
                return words
            if (len(rows)!=1 or compact(rows[0]["text"])!="X" or not .8 <= confidence(rows[0]) <= 1
                    or not center(rows[0]) or not nearby(tuple(v/factor for v in center(rows[0])), (34,33),12)):
                break
        else:
            box = [round(v/4) for v in rows[0]["box"]]
            box[0] += rx
            box[1] += ry
            return [*words, dict(rows[0], box=box, source="two_scale_profile_close")]

        # When the original X was faint, look for exactly the same two white
        # strokes on the verified tab. Keep all original OCR and all vetoes.
        from .popup_vision import white_crosses
        nearby_text = [r for r in words if nearby(center(r, frame=frame), close_pt, 30)]
        if (len(nearby_text) != 1 or compact(nearby_text[0]["text"]) != "X"
                or not .4 <= confidence(nearby_text[0]) < .55):
            return words
        glyphs = list(white_crosses(frame[ry:ry+64, rx:rx+68]))
        if len(glyphs) != 1:
            return words
        x, y, w, h = glyphs[0]
        gx, gy = rx+x, ry+y
        if not nearby((gx+w/2, gy+h/2), center(nearby_text[0], frame=frame), 6):
            return words
        pad = 4*((max(w, h)+7)//8)  # Half a glyph, rounded up to four pixels.
        patch = frame[gy-pad:gy+h+pad, gx-pad:gx+w+pad]
        if patch.shape[:2] != (h+2*pad, w+2*pad):
            return words
        ink = cv2.inRange(patch, (181, 181, 181), (255, 255, 255))
        if cv2.countNonZero(ink) != cv2.countNonZero(ink[pad:pad+h, pad:pad+w]):
            return words
        tile = cv2.cvtColor(cv2.bitwise_not(ink), cv2.COLOR_GRAY2BGR)
        for factor in (3, 4):
            rows = probe(tile, factor)
            if (len(rows) != 1 or compact(rows[0]["text"]) != "X" or not .8 <= confidence(rows[0]) <= 1
                    or not center(rows[0]) or not nearby(tuple(v/factor for v in center(rows[0])),
                                                        (pad+w/2, pad+h/2), 6)):
                return words
        return [*words, dict(rows[0], box=[gx, gy, w, h], source="two_scale_profile_glyph")]

    def profile_scores(self, frame, words):
        """Read truncated numerals inside their own plaques, leaving grades untouched."""
        import re
        from .gauntlet_controls import center
        layout = layout_of_frame(frame)
        dx = int(round(layout.x_to_canvas(0, "center")))
        dy = int(round(layout.y_to_canvas(0, "center")))
        cy = 464 + dy
        for base_x in (152, 371, 590, 809, 1028):
            x = base_x + dx
            cells = [r for r in words if (p := center(r, frame=frame)) and abs(p[0]-x)<=83 and abs(p[1]-cy)<=15]
            # A short plaque can merge its boxed D into the number (7210).
            # Require both the original three digits and a separate low grade
            # in their own positions at two scales. Never strip a digit alone.
            if len(cells) == 1:
                row = cells[0]
                short = re.fullmatch(r"([3-9]\d{2})[0O□口〇○]", compact(row["text"]))
                if (short and abs(center(row, frame=frame)[0]-x) <= 12 and 95 <= row["box"][2] <= 118
                        and 24 <= row["box"][3] <= 42 and "对手信息" in merged(words)
                        and "用户ID" in merged(words) and not is_forbidden_purchase_visual(frame)
                        and not _SPEND.search(spend_text(words))):
                    grades = []
                    for factor in (3, 4):
                        self.check()
                        zoom = cv2.resize(frame[447+dy:481+dy, x-30:x+61], None, fx=factor, fy=factor,
                                          interpolation=cv2.INTER_CUBIC)
                        rows = self.ocr_fn(self.context, zoom, (0, 0, zoom.shape[1], zoom.shape[0]))
                        self.check()
                        if (len(rows) != 2 or not all(center(r) and r.get("confidence", 0) >= .9 for r in rows)):
                            break
                        digits, grade = sorted(rows, key=lambda r: center(r)[0])
                        if (compact(digits["text"]) != short[1] or compact(grade["text"]) not in ("C", "D")
                                or abs(center(digits)[0]/factor-25) > 8
                                or abs(center(grade)[0]/factor-72) > 7):
                            break
                        grades.append(compact(grade["text"]))
                    if len(grades) == 2 and grades[0] == grades[1]:
                        words = [dict(r, text=short[1]+grades[0], source="two_scale_short_profile",
                                      confidence=.9) if r is row else r for r in words]
                        continue
            nums = [r for r in cells if re.fullmatch(r"[0-9,.]+", compact(r["text"]))]
            # The vertical rating caption can merge into the number as €.
            # Restrict recovery to a known car plaque, never a price button.
            prefix = [r for r in cells if re.fullmatch(r"[€¥￥][1-5][,.]\d{3}", compact(r["text"]))
                      and 0 < r.get("confidence", 1) < .85 and abs(center(r, frame=frame)[0]-x) <= 9
                      and 80 <= r["box"][2] <= 108 and 24 <= r["box"][3] <= 42]
            if (not nums and len(prefix) == 1 and "对手信息" in merged(words)
                    and "用户ID" in merged(words) and not is_forbidden_purchase_visual(frame)
                    and not re.search("确认|取消|购买|支付|充值|价格|商店|是否", merged(words))
                    and not _SPEND.search(spend_text([w for w in words if w is not prefix[0]]))):
                nums = prefix
            if (len(nums)!=1 or len(re.sub(r"\D", "", nums[0]["text"])) not in (2,3,4)
                    or nums[0].get("confidence", 0) >= .85
                    or not any(compact(r["text"]) in ("R","S","A","B","C","D") for r in cells)):
                continue
            values = []
            for factor in (3,4):
                self.check()
                zoom = cv2.resize(frame[448+dy:480+dy,x-35:x+34], None, fx=factor, fy=factor,
                                  interpolation=cv2.INTER_CUBIC)
                rows = self.ocr_fn(self.context, zoom, (0,0,zoom.shape[1],zoom.shape[0]))
                self.check()
                if len(rows)!=1 or rows[0].get("confidence",0)<.85:
                    break
                value = compact(rows[0]["text"])
                if re.fullmatch(r"[1-5][,.]?\d{3}", value):
                    values.append(re.sub(r"\D", "", value))
            if (len(values)==2 and values[0]==values[1]
                    and re.sub(r"\D", "", nums[0]["text"]) in values[0]):
                words = [r for r in words if r is not nums[0]]
                words.append(dict(text=values[0], box=[x-35,448+dy,69,32], confidence=.85,
                                  source="two_scale_profile"))
        return words

    def missing_map_rows(self, sample, layout, *, catalog=None, replaced=None, ranked_tracks=None):
        """Read collapsed headers twice. Never overwrite a competing known name."""
        diag = layout.get("diagnostics", {})
        cells = diag.get("cells", [])
        defense = (layout.get("layout") == "defense_cards" and diag.get("page_title")=="防御"
                   and (diag.get("anchor") or {}).get("kind")=="horizontal_map_header"
                   and ranked_tracks is not None and len(ranked_tracks)==5)
        if (not defense and layout.get("layout") != "challenge") or len(cells) != 5:
            return []
        fw = int(sample.frame.shape[1])
        dy = int(round(layout_of_frame(sample.frame).y_to_canvas(0, "center")))
        extra = []
        for slot, (left, right) in zip(layout["slots"], cells):
            if (slot.get("reason") not in ("missing_map","cell_text_conflict")
                    or not (slot.get("opponent_time") or defense)
                    or not 0.078 * fw < right-left < 0.100 * fw):
                continue
            observed = slot.get("observed") or []
            if defense:
                if slot.get("reason")!="missing_map" or slot.get("slot") not in range(1,6):
                    continue
                wanted = ranked_tracks[slot["slot"]-1]
                if observed and (len(observed)!=1 or observed[0] not in wanted):
                    continue
            source = None
            split = None
            if slot.get("reason") == "cell_text_conflict":
                # A single small-map line can be split into adjacent words.
                # Read every original box. Rejoin only a complete catalog pair
                # that two independent crops also see as exactly two lines.
                boxes = slot.get("boxes") or []
                if (not catalog or replaced is None or len(observed)!=3 or len(boxes)!=3
                        or any(len(b)!=4 for b in boxes)
                        or not all(re.fullmatch(r"[\u4e00-\u9fff]{1,10}", t) for t in observed)):
                    continue
                parts = []
                for t,box in zip(observed,boxes):
                    hits = [r for r in sample.words if compact(r.get("text"))==t
                            and len(r.get("box",()))==4 and r.get("confidence",0)>=.8
                            and all(abs(a-b)<=4 for a,b in zip(r["box"],box))]
                    if len(hits)!=1:
                        break
                    parts.append(hits[0])
                if len(parts)!=3:
                    continue
                parts.sort(key=lambda r:r["box"][1])
                upper = parts[0]
                a,b = sorted(parts[1:],key=lambda r:r["box"][0])
                split = compact(upper["text"]),compact(a["text"]+b["text"])
                if (split not in catalog or upper.get("confidence",0)<.90
                        or not 10<=a["box"][1]-upper["box"][1]<=24
                        or abs(a["box"][1]-b["box"][1])>4
                        or not -3<=b["box"][0]-a["box"][0]-a["box"][2]<=6):
                    continue
            elif observed:
                boxes = slot.get("boxes") or []
                if ((not catalog and not defense) or replaced is None or len(observed) != 1 or len(boxes) != 1
                        or len(boxes[0]) != 4 or not re.fullmatch(r"[\u4e00-\u9fff]{2,12}", observed[0])):
                    continue
                hits = [r for r in sample.words if compact(r.get("text")) == observed[0]
                        and len(r.get("box", ())) == 4
                        and all(abs(a-b) <= 4 for a,b in zip(r["box"], boxes[0]))]
                if len(hits) != 1:
                    continue
                source = hits[0]
            x = round(left)
            # Preserve the lower line's descenders inside a merged tall box.
            top, bottom = (217 + dy, 265 + dy) if source is not None else (218 + dy, 256 + dy)
            if defense:
                top, bottom = 215 + dy, 260 + dy
            reads = _map_lines(self, sample.frame, (x, top, round(right), bottom), (3, 4), .8)
            # The collapsed pass caption loses the left radical at this size.
            # Restrict the correction to the exact second line, then let the
            # ordinary catalog and slot checks verify the complete pair.
            for pair in reads:
                if pair[1]["text"] == "冰封地堡" and pair[0]["text"] in ("神山亚口", "神山垃口"):
                    pair[0]["text"] = "神山垭口"
            if len(reads) != 2 or any(a["text"] != b["text"] for a,b in zip(*reads)):
                continue
            # On a collapsed attack card, trim the slanted borders only if
            # both full-width reads already agree on one real catalog pair.
            names = tuple(compact(r["text"]) for r in reads[0])
            if (not defense and not split and catalog and names in catalog
                    and any(r["confidence"] < .95 for pair in reads for r in pair)
                    and (source is None or any(min(r["confidence"] for r in p) >= .95 for p in reads))):
                narrow = _map_lines(self, sample.frame, (x+13, 216+dy, round(right)-13, 259+dy), (2, 3), .95)
                if len(narrow) == 2 and all(tuple(compact(r["text"]) for r in pair) == names
                                            and pair[1]["box"][1]-pair[0]["box"][1] >= 7 for pair in narrow):
                    reads = narrow
                elif any(tuple(compact(r["text"]) for r in pair) != names for pair in narrow):
                    continue
            if defense:
                if (any(r["confidence"] < .9 for pair in reads for r in pair)
                        or any(pair[1]["box"][1]-pair[0]["box"][1]<7 for pair in reads)
                        or tuple(compact(r["text"]) for r in reads[0])!=tuple(wanted)):
                    continue
                if source is not None:
                    replaced.append(source)
                extra.extend(reads[0])
                continue
            if split:
                if (tuple(compact(r["text"]) for r in reads[0])!=split
                        or any(r["confidence"]<.95 for pair in reads for r in pair)
                        or any(pair[1]["box"][1]-pair[0]["box"][1]<7 for pair in reads)):
                    continue
                replaced.extend(parts)
            if source is not None:
                names = tuple(compact(r["text"]).replace("櫻","樱") for r in reads[0])
                if (names not in catalog or any(r["confidence"] < .95 for pair in reads for r in pair)
                        or any(pair[1]["box"][1] - pair[0]["box"][1] < 7 for pair in reads)):
                    continue
                original = observed[0].replace("櫻","樱")
                if original not in names:
                    # A single, tall detection can swallow both lines and
                    # corrupt a character. Preserve all real catalog conflicts.
                    city = names[0]
                    single_error = (len(city) == len(original) and sum(a!=b for a,b in zip(city,original)) == 1
                                    or len(city) == len(original)+1
                                    and any(city[:i]+city[i+1:] == original for i in range(len(city))))
                    if source["box"][3] < 30 or any(original in pair for pair in catalog):
                        continue
                    if (original == "冰水" and names == ("冰火岛","破冰船")
                            and 34 <= source["box"][3] <= 42 and 45 <= source["box"][2] <= 65
                            and .55 <= source.get("confidence", 1) < .95):
                        # One tall box straddled both three-character lines.
                        # A tighter crop at a third scale must read both names.
                        self.check()
                        narrow = sample.frame[216+dy:258+dy, x+30:round(right)-20]
                        zoom = cv2.resize(narrow, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
                        rows = self.ocr_fn(self.context, zoom, (0, 0, zoom.shape[1], zoom.shape[0]))
                        self.check()
                        if (len(rows)!=2 or any(r.get("confidence",0)<.99 for r in rows)
                                or tuple(r["text"] for r in sorted(rows,key=lambda r: r["box"][1]))!=names
                                or abs(rows[1]["box"][1]-rows[0]["box"][1])<14):
                            continue
                    elif (not .55 <= source.get("confidence", 1) < .90
                          or len(original) < 3 or not single_error):
                        continue
                replaced.append(source)
            extra.extend(reads[0])
        return extra

    def evidence(self, status, reason):
        record = dict(stage=self.stage, status=status, reason=reason)
        if self.decrease:
            record["blue_tokens_decrease"] = self.decrease
        if self.evidence_dir is None or stopping(self.context):
            return record
        try:
            folder = Path(self.evidence_dir) / uuid4().hex
            folder.mkdir(parents=True, exist_ok=False)
            record["case"] = folder.name
            if self.frame is not None:
                ok, data = cv2.imencode(".png", self.frame)
                if ok:
                    (folder / "frame.png").write_bytes(data.tobytes())
                    record["frame"] = "frame.png"
            (folder / "report.json").write_text(
                json.dumps(record, ensure_ascii=False, indent=2), encoding="utf8")
        except Exception as exc:
            record["write_error"] = type(exc).__name__
        return record
