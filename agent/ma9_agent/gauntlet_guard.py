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

from .common_popups import PopupCategory, classify_common_popup
from .currency_guard import is_forbidden_purchase_visual
from .mp_control import cancellable_sleep, click, stopping
from .mp_stats import parse_top_bar_currencies
from .screen_risk import CRITICAL as _CRITICAL, SPEND as _SPEND, spend_text, store_grid, price_near, vehicle_risk_rows


FULL = (0, 0, 1280, 720)
_NEW_FRAME = object()


def compact(text):
    return "".join(unicodedata.normalize("NFKC", str(text)).upper().split())


def merged(words):
    return "".join(compact(w.get("text", "")) for w in words)


def join_ticket_parts(words):
    """Join only adjacent high-confidence pieces of the same counter."""
    import re
    from .gauntlet_controls import center, inside, credible
    rows = sorted((r for r in words if compact(r.get("text",""))
                   and inside(center(r), (465,134,169,37))), key=lambda r: center(r)[0])
    if len(rows) != 2 or not all(map(credible,rows)):
        return words
    a, b = rows
    x, y, w, h = a["box"]
    u, v, width, height = b["box"]
    if (not re.fullmatch("[0-5]", compact(a["text"])) or compact(b["text"]) != "/5"
            or abs(center(a)[1]-center(b)[1]) > 6 or not -4 <= u-x-w <= 7
            or not 35 <= u+width-x <= 83):
        return words
    return [r for r in words if r not in rows] + [dict(
        text=merged(rows), confidence=min(r["confidence"] for r in rows),
        box=[x,min(y,v),u+width-x,max(y+h,v+height)-min(y,v)], source="joined_ticket")]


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
            or getattr(frame, "shape", None) != (720, 1280, 3)):
        return rows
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
                and 60<=x<=1200 and min(abs(y-178),abs(y-405))<=2):
            strip = frame[y-4:y+16,x-55:x+65]
            mask = ((strip[:,:,1]>197)&(strip[:,:,2]>245)).astype(np.uint8)
            centers = sorted(a+width/2 for a,b,width,height,n in
                             cv2.connectedComponentsWithStats(mask)[2][1:]
                             if 9<=width<=13 and 9<=height<=13 and 55<=n<=90)
            if (len(centers)>=5 and all(16<=j-i<=19 for i,j in zip(centers,centers[1:]))
                    and any(53<=c<=55+w+2 for c in centers)):
                return True
        if not (1240 <= x < 1260 and 1278 <= x+w <= 1280 and 40 <= h <= 55):
            return False
        for top in (335, 562):
            if not top-12 <= y <= top:
                continue
            brand = frame[top:top+14, 1254:].mean(axis=(0,1))
            b, g, r = frame[top+35:top+43, 1254:].mean(axis=(0,1))
            return bool(min(brand) > 145 and b > 120 and b > g+30 and g > r+40 and r < 30)
        return False
    return [row for row in rows if not fragment(row)]


def lineup_words(rows):
    text = merged(rows)
    if ("选择对手" in text and "立即刷新" in text and
            sum(compact(r.get("text")) == "挑战1" for r in rows) == 3):
        # Nickname punctuation, never a standalone currency or an amount.
        def board_name(r):
            b = r.get("box") or ()
            return (len(b)==4 and 326 <= b[1] <= 340 and 15 <= b[3] <= 34
                    and any(abs(b[0]+b[2]/2-x)<22 for x in (192,597,1001))
                    and r.get("confidence",0) >= .90 and not price_near(rows,r)
                    and re.fullmatch(r"[一-龥]+€[一-龥]+",compact(r.get("text"))))
        rows = [dict(r, text=r["text"].replace("€","")) if board_name(r) else r for r in rows]
    # An opponent emblem on the challenge lineup produced an isolated ￥.
    # Only remove that weak glyph inside the avatar, never an amount or button.
    if ("挑战" in text and "自动选车" in text and "VS" in text
            and text.count("选择车辆") + text.count("更换车辆") >= 1):
        # The expanded panel moves by one collapsed column per slot.
        # Bind the badge to the same panel's verified vehicle button.
        anchors = [137]
        for item in rows:
            b = item.get("box") or ()
            if (compact(item.get("text", "")) in ("更换车辆", "选择车辆")
                    and item.get("confidence", 0) >= .90 and len(b) == 4
                    and 480 <= b[1] <= 512 and 0 < b[2] <= 180):
                anchors.extend(137 + offset for offset in (113, 227, 340, 454)
                               if abs(b[0] + b[2]/2 - 625 - offset) <= 14)
        def emblem(row):
            box = row.get("box") or ()
            if compact(row.get("text")) in ("¥", "£") and price_near(rows, row):
                return False
            # Tiny club badge below the opponent name, distinct from
            # the avatar and outside the controls. Never erase an amount.
            if (compact(row.get("text","")) in ("£", "¥") and row.get("confidence",1)<.25
                    and len(box)==4 and 498<=box[1]<=511 and 0<box[2]<=23 and 0<box[3]<=23
                    and any(abs(box[0]-x-52)<=6 for x in anchors)
                    and any(len(name.get("box") or ())==4 and name.get("confidence",0)>=.9
                            and abs(name["box"][0]-box[0])<=9 and 474<=name["box"][1]<=487
                            and compact(name["text"]) for name in rows)):
                return True
            return (compact(row.get("text", "")) == "¥" and row.get("confidence", 1) < .4
                    and len(box) == 4 and any(abs(box[0] - x) <= 12 for x in anchors) and 474 <= box[1] <= 510
                    and 0 < box[2] <= 48 and 0 < box[3] <= 45)
        return [r for r in rows if not emblem(r)]
    return rows


def reject_risk(sample, *, words=None, popup=None):
    """Check an entire screen including weak spend words, even outside a dialog."""
    rows = sample.words if words is None else words
    text = merged(lineup_words(rows))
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
    if (("点击任意位置跳过" in text and "你获得了这些奖励" in text
         and ("图纸" in text or "交易价格" in text))
            or "欢迎来到对决模式" in text):
        raise Halt("unverified_passive_overlay")
    if popup and popup.category in (PopupCategory.CURRENCY_SAFETY, PopupCategory.INTERRUPTION):
        raise Halt("popup:" + popup.kind.value)
    if store_grid(rows) or _SPEND.search(spend_text(lineup_words(vehicle_risk_rows(rows, sample.frame)))) or is_forbidden_purchase_visual(sample.frame):
        raise Halt("spend_or_refill_prompt")


def require_clear(sample, *, words=None, allow_close_x=True):
    """For a nested transaction no other popup may inherit the designated input."""
    rows = sample.words if words is None else words
    popup = classify_common_popup(lineup_words(rows), frame=sample.frame, inspect_loading_overlay=True,
                                  allow_generic_close_x=allow_close_x)
    reject_risk(sample, words=rows, popup=popup)
    if popup:
        raise Halt("unexpected_popup:" + popup.kind.value)


class DailyGuard:
    """The latest decision frame is kept in memory, never recaptured on error."""

    def __init__(self, context, capture_fn, ocr_fn, sleep, evidence_dir):
        self.context = context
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
        if not point or not (0 <= point[0] < 1280 and 0 <= point[1] < 720):
            raise Halt("invalid_target:" + reason, "stop_missing_target")
        success = click(self.context, *point)
        self.check()
        if not success:
            raise Halt(reason, "stop_click_failed")

    def keep(self, frame, stage):
        self.check()
        self.stage = stage
        self.frame = None
        if not isinstance(frame, np.ndarray) or frame.shape != (720, 1280, 3) or frame.dtype != np.uint8:
            raise Halt("invalid_frame")
        self.frame = frame
        return frame

    def capture(self, stage, *, source=None):
        self.check()
        self.stage = stage
        self.frame = None
        acquire = self.capture_fn if source is None else source
        return self.keep(acquire(self.context), stage)

    def observe(self, frame, words, stage, *, expected_blue=None):
        """Accept only an icon-backed blue balance. Never ignore a visible decrease."""
        self.keep(frame, stage)
        raw = [parse_top_bar_currencies([row]) for row in words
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

    def read(self, stage, *, frame=_NEW_FRAME, expected_blue=None):
        if frame is _NEW_FRAME:
            frame = self.capture(stage)
        else:
            self.keep(frame, stage)
        self.check()
        words = list(self.ocr_fn(self.context, frame, FULL))
        self.check()
        title = merged(words)
        # Notification badge on the top clipboard can flash as a pound
        # sign. Acquire new frames without deleting any risk observation.
        if "自动选车" in title and "挑战" in title and "VS" in title:
            from .screen_risk import risk_words
            for _ in range(3):
                if risk_words(words) != ("£",) or not any(
                        compact(r.get("text"))=="£" and r.get("confidence",1)<.3
                        and len(r.get("box",()))==4 and 412<=r["box"][0]<=431
                        and 0<=r["box"][1]<=12 and not price_near(words,r) for r in words):
                    break
                if is_forbidden_purchase_visual(frame) or store_grid(words):
                    break
                self.wait(.25)
                frame = self.capture(stage)
                words = list(self.ocr_fn(self.context, frame, FULL))
                self.check()
                title = merged(words)
                if not all(k in title for k in ("自动选车","挑战","VS")):
                    raise Halt("lineup_changed_on_recheck")
            if "开始" in title and not _SPEND.search(spend_text(words)):
                words = self.opponent_clocks(frame, words)
        if expected_blue is None and "选择对手" in title and "立即刷新" in title:
            words = self.opponent_coin_balance(frame, words)
        # On the opponents page a transition can leave only the final
        # three digits. Never repair a quote or a purchase receipt.
        if (expected_blue is None and "选择对手" in title and "立即刷新" in title
                and type(self.latest) is int and self.latest >= 10000):
            blue_rows = [r for r in words if parse_top_bar_currencies([r])["blue_tokens"] is not None]
            if (len(blue_rows) == 1 and blue_rows[0]["box"][0] >= 720
                    and compact(blue_rows[0]["text"]).rstrip("+") == f"{self.latest%1000:03d}"):
                for factor in (3,4):
                    self.check()
                    zoom = cv2.resize(frame[8:48,684:781], None, fx=factor, fy=factor,
                                      interpolation=cv2.INTER_CUBIC)
                    rows = self.ocr_fn(self.context, zoom, (0,0,zoom.shape[1],zoom.shape[0]))
                    if (len(rows)!=1 or rows[0].get("confidence",0)<.95
                            or compact(rows[0]["text"]) != f"{self.latest:,}"):
                        break
                else:
                    words = [r for r in words if r is not blue_rows[0]]
                    words.append(dict(text=f"{self.latest:,}",confidence=.95,box=[684,8,97,40],
                                      source="two_scale_blue"))
        if "防御" in title and "挑战" in title and "重置还需" in title and "/22" in title:
            from .gauntlet_controls import center, inside
            counter_rows = [r for r in words if inside(center(r),(830,99,90,40)) and compact(r["text"])]
            if (len(counter_rows)==1 and compact(counter_rows[0]["text"]) in ("0/5+","0/5")
                    and .75 <= counter_rows[0].get("confidence",0) < .90):
                for factor in (3,4):
                    self.check()
                    zoom = cv2.resize(frame[100:139,824:891],None,fx=factor,fy=factor,
                                      interpolation=cv2.INTER_CUBIC)
                    rows = self.ocr_fn(self.context, zoom, (0,0,zoom.shape[1],zoom.shape[0]))
                    if (len(rows)!=1 or compact(rows[0]["text"])!="0/5"
                            or rows[0].get("confidence",0)<.93):
                        break
                else:
                    words = [r for r in words if r is not counter_rows[0]]
                    words.append(dict(rows[0],box=[824,100,67,39],source="two_scale_lobby_counter"))
        if "对手信息" in title and "用户ID" in title and "挑战失败" not in title:
            words = self.profile_scores(frame, words)
        if (sum(compact(w.get("text","")) == "挑战1" for w in words) == 2
                and "立即刷新" in title and "对手" in title):
            from .gauntlet_controls import center, inside
            for x in (252,655,1058):
                items = [r for r in words if inside(center(r),(x-145,510,290,52)) and compact(r["text"])]
                if len(items)!=1 or compact(items[0]["text"])!="挑战":
                    continue
                for factor in (2,3):
                    self.check()
                    zoom = cv2.resize(frame[509:564,x+28:x+72], None, fx=factor,fy=factor,
                                      interpolation=cv2.INTER_CUBIC)
                    digits = self.ocr_fn(self.context,zoom,(0,0,zoom.shape[1],zoom.shape[0]))
                    if (len(digits)!=1 or compact(digits[0]["text"])!="1"
                            or digits[0].get("confidence",0)<.95):
                        break
                else:
                    words = [dict(r,text="挑战1",box=[x-63,516,123,39],source="two_scale_cost")
                             if r is items[0] else r for r in words]
        if sum(compact(w.get("text","")) == "挑战1" for w in words) == 3:
            import re
            words = join_ticket_parts(words)
            # A shorter refresh countdown re-centres the ticket group.
            # Locate the orange icon, never infer the count from its position.
            b,g,r = cv2.split(frame[134:167,410:545])
            orange = np.where((r>200)&(g>80)&(g<185)&(b<65))[1]
            shift = 0
            if 260 <= len(orange) <= 520 and 21 <= np.ptp(orange) <= 30:
                shift = int(orange.min()) + 410 - 458
            def counter(w):
                b = w.get("box") or ()
                return (len(b)==4 and 473 <= b[0]+b[2]/2-shift <= 578 and 134 <= b[1]+b[3]/2 <= 171)
            header = [r for r in words if counter(r)]
            # A tiny fragment of the red leading digit can be OCR'd as 7.
            # Never use that value. Require two independent enlarged reads.
            substantial = [r for r in header if not (
                r.get("confidence",1)<.55 and 489<=r["box"][0]-shift<=505
                and r["box"][2]<=24 and r["box"][3]<=29
                and re.fullmatch("[0-9A-Z.·_—-]?",compact(r["text"])))]
            missing_digit = "".join(compact(r["text"]) for r in sorted(
                substantial, key=lambda row: row["box"][0])) == "/5"
            overlap = overlapping_ticket_parts(header)
            if missing_digit or overlap or (not any("/" in compact(r["text"]) for r in header) and all(
                    (re.fullmatch(r"[0-9'’| ]*", compact(r["text"]))
                     or (compact(r["text"]) == "-" and r.get("confidence", 1) < .4
                         and 510 <= r["box"][0] <= 545 and r["box"][2] <= 18)) for r in header)):
                reads = []
                for factor in ((4,5) if missing_digit else (3,4)):
                    self.check()
                    zoom = cv2.resize(frame[132:169,480+shift:589+shift], None, fx=factor, fy=factor,
                                      interpolation=cv2.INTER_CUBIC)
                    rows = self.ocr_fn(self.context, zoom, (0,0,zoom.shape[1],zoom.shape[0]))
                    self.check()
                    values = [r for r in rows if compact(r["text"])]
                    if len(values)==1 and values[0].get("confidence",0)>=.90:
                        reads.append(compact(values[0]["text"]))
                if (len(reads)==2 and reads[0]==reads[1] and re.fullmatch(r"[0-5]/5",reads[0])
                        and (not overlap or overlap == reads[0])):
                    words = [r for r in words if not counter(r)]
                    words.append(dict(text=reads[0], box=[490+shift,132,80,34], confidence=.90,
                                      source="two_scale_ticket"))
        from .gauntlet_progress import recover_counter, located
        reward = any(compact(w.get("text")) == "每日挑战奖励" and located(w,(480,125,800,225))
                     for w in words)
        if reward or sum(compact(w.get("text")) == "挑战1" for w in words) == 3:
            words = recover_counter(self, frame, words, reward=reward)
        return self.observe(frame, words, stage, expected_blue=expected_blue)

    def opponent_clocks(self, frame, words):
        """Review only weak seconds digits in the small opponent clocks, never a missing time."""
        clock = re.compile(r"0[0-2]:[0-5]\d\.\d{3}")
        clocks = [r for r in words if clock.fullmatch(compact(r.get("text", "")))]
        if len(clocks) != 5:
            return words
        for row in clocks:
            if not .75 <= row.get("confidence", 0) < .95 or len(row.get("box", ())) != 4:
                continue
            x, y, w, h = row["box"]
            cx = round(x+w/2)
            if not (58 <= cx <= 1222 and abs(y+h/2-372) <= 4 and 60 <= w <= 82 and 11 <= h <= 22):
                continue
            before = compact(row["text"])
            values = []
            for factor in (3, 4):
                self.check()
                zoom = cv2.resize(frame[357:387, cx-47:cx+47], None, fx=factor, fy=factor,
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
        candidates = [r for r in words if inside(center(r), (854, 10, 144, 44))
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
            zoom = cv2.resize(frame[8:48, 853:1000], None, fx=factor, fy=factor,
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
        from .screen_risk import weak_receipt_symbol
        if not weak_receipt_symbol(sample.frame, sample.words):
            return sample
        def identity(s):
            return read_banner(s.words, (s.frame.shape[1], s.frame.shape[0]))
        banner = identity(sample)
        if banner[0] is None or banner[1] is None:
            return sample
        clean = 0
        for _ in range(6):
            self.wait(.4)
            sample = self.read("bo5_currency_recheck")
            if identity(sample) != banner:
                raise Halt("bo5_result_changed")
            if weak_receipt_symbol(sample.frame, sample.words):
                clean = 0
                continue
            require_clear(sample, allow_close_x=False)
            clean += 1
            if clean == 2:
                return sample
        raise Halt("bo5_currency_unconfirmed")

    def profile_scores(self, frame, words):
        """Read truncated numerals inside their own plaques, leaving grades untouched."""
        import re
        from .gauntlet_controls import center
        for x in (152, 371, 590, 809, 1028):
            cells = [r for r in words if (p := center(r)) and abs(p[0]-x)<=83 and abs(p[1]-464)<=15]
            # A short plaque can merge its boxed D into the number (7210).
            # Require both the original three digits and a separate low grade
            # in their own positions at two scales. Never strip a digit alone.
            if len(cells) == 1:
                row = cells[0]
                short = re.fullmatch(r"([3-9]\d{2})[0O□口〇○]", compact(row["text"]))
                if (short and abs(center(row)[0]-x) <= 12 and 95 <= row["box"][2] <= 118
                        and 24 <= row["box"][3] <= 42 and "对手信息" in merged(words)
                        and "用户ID" in merged(words) and not is_forbidden_purchase_visual(frame)
                        and not _SPEND.search(spend_text(words))):
                    grades = []
                    for factor in (3, 4):
                        self.check()
                        zoom = cv2.resize(frame[447:481, x-30:x+61], None, fx=factor, fy=factor,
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
                      and 0 < r.get("confidence", 1) < .85 and abs(center(r)[0]-x) <= 9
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
                zoom = cv2.resize(frame[448:480,x-35:x+34], None, fx=factor, fy=factor,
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
                words.append(dict(text=values[0], box=[x-35,448,69,32], confidence=.85,
                                  source="two_scale_profile"))
        return words

    def missing_map_rows(self, sample, layout, *, catalog=None, replaced=None):
        """Read collapsed headers twice. Never overwrite a competing known name."""
        diag = layout.get("diagnostics", {})
        cells = diag.get("cells", [])
        if layout.get("layout") != "challenge" or len(cells) != 5:
            return []
        extra = []
        for slot, (left, right) in zip(layout["slots"], cells):
            if (slot.get("reason") != "missing_map" or not slot.get("opponent_time")
                    or not 100 < right-left < 128):
                continue
            observed = slot.get("observed") or []
            source = None
            if observed:
                boxes = slot.get("boxes") or []
                if (not catalog or replaced is None or len(observed) != 1 or len(boxes) != 1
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
            top, bottom = (217, 265) if source is not None else (218, 256)
            reads = []
            for factor in (3, 4):
                self.check()
                crop = cv2.resize(sample.frame[top:bottom, x:round(right)], None,
                                  fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
                rows = self.ocr_fn(self.context, crop, (0, 0, crop.shape[1], crop.shape[0]))
                self.check()
                if len(rows) != 2 or any(r.get("confidence", 0) < .8 for r in rows):
                    break
                reads.append([dict(text=r["text"], confidence=r["confidence"],
                                   box=[round(n/factor)+offset for n, offset in
                                        zip(r["box"], (x, top, 0, 0))])
                              for r in sorted(rows, key=lambda r: r["box"][1])])
            # The collapsed pass caption loses the left radical at this size.
            # Restrict the correction to the exact second line, then let the
            # ordinary catalog and slot checks verify the complete pair.
            for pair in reads:
                if pair[1]["text"] == "冰封地堡" and pair[0]["text"] in ("神山亚口", "神山垃口"):
                    pair[0]["text"] = "神山垭口"
            if len(reads) != 2 or any(a["text"] != b["text"] for a,b in zip(*reads)):
                continue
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
                    if (not .55 <= source.get("confidence", 1) < .90 or source["box"][3] < 30
                            or any(original in pair for pair in catalog)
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
