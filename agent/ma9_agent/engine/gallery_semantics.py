"""Text anchors for the daily carousel. Only navigate to a preview or event details."""
from __future__ import annotations

import re

from ..screen_evidence import compact, only
from ..viewport import action_layout, capture_overlay
from .evidence import Control

_CLOCK = re.compile(r"\d{1,2}(?:天\d{1,2}小时|小时\d{1,2}分|分\d{1,2}秒)")
_CTA = re.compile("领取|确认|购买|进入|开始|比赛|充值|广告|解锁|继续|兑换|价格|支付|补充|[¥￥$€£]")


def _covered(frame, x, y, dx, dy):
    box = capture_overlay(frame)
    return bool(box and box[0] < x+dx and box[2] > x-dx and box[1] < y+dy and box[3] > y-dy)


def loot_heading(obs):
    """Require an actual heading, not a mention in the event description."""
    if "限时充值奖励" in obs.text or "精选奖励" in obs.text:
        return False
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
        if "".join(w.text for w in line) == "每日车辆战利品":
            return True
    return False


def carousel_slots(obs):
    """Locate complete unselected card bodies from countdown rows, without reading their cost."""
    frame = obs.frame
    layout = action_layout(frame)
    if not layout:
        return ()
    h = layout.canvas_height
    band = layout.bounds_ltrb_to_canvas((0, 422, 1280, 538), "stretch", v_anchor="bottom")
    clocks = [w for w in obs.evidence.region(band, .8) if 13 <= w.height <= 50
              and 64 <= w.width <= 200 and _CLOCK.fullmatch(compact(w.text))]
    # An elevated countdown belongs to the active card. Only the aligned row may be previewed.
    slots = []
    for clock in sorted(clocks, key=lambda w: w.x):
        if not any(115 <= abs(other.x-clock.x) <= 340 and abs(other.y-clock.y) <= 12 for other in clocks):
            continue
        x = round(clock.x + clock.width*.15)
        y = round(layout.y_to_canvas(575, "bottom"))
        if (not layout.active_left+90 <= x <= layout.active_right-90 or y >= h-95
                or not 60 <= y-clock.y <= 165 or _covered(frame, x, y, 55, 42)
                or any(abs(x-old[0]) < 100 for old in slots)):
            continue
        if any(_CTA.search(w.text) and abs(w.x-x) <= 75+w.width/2 and abs(w.y-y) <= 35+w.height/2
               for w in obs.evidence.words):
            continue
        slots.append((x, y))
    return tuple(slots)


def gallery_context(obs, title, slots):
    if title:
        return bool("活动规则" in obs.text or enter_control(obs))
    if not slots:
        return False
    return bool(obs.word("精选奖励", (920, 105, 1278, 295), anchor="right", v_anchor="center", threshold=.8)
                or obs.word("每日赛事", (20, 60, 650, 285), anchor="stretch", threshold=.85))


def enter_control(obs):
    layout = action_layout(obs.frame)
    if not layout:
        return None
    band = layout.bounds_ltrb_to_canvas((0, 618, 1280, 706), "stretch", v_anchor="bottom")
    hit = only(w for w in obs.evidence.region(band, .80) if w.text == "进入")
    if not hit or hit.score < .85 or not 24 <= hit.width <= 135 or not 14 <= hit.height <= 65:
        return None
    x, y = hit.point
    if (not layout.active_left+45 <= x <= layout.active_right-45 or _covered(obs.frame, x, y, 60, 25)
            or any(w is not hit and abs(w.x-x) < 80 and abs(w.y-y) < 28
                   and re.search(r"\d|购买|确认|领取|支付|[¥￥$€£]", w.text) for w in obs.evidence.words)):
        return None
    return Control("进入", hit.point, (round(hit.width)+24, round(hit.height)+16), navigates=True)


def next_preview(run, seen):
    """Recheck the live card at dispatch. Remember only local thumbnails within this search."""
    import cv2

    for name, target in seen.read.controls.items():
        if not name.startswith("预览赛事卡"):
            continue
        x, y = target.point
        crop = seen.obs.frame[y-34:y+34, x-50:x+50]
        if crop.shape[:2] != (68, 100):
            continue
        tile = cv2.resize(crop, (24, 16), interpolation=cv2.INTER_AREA)
        if any(float(cv2.absdiff(tile, old).mean()) < 12 for old in run.memo.inspected):
            continue
        def remember(_facts, sent, tile=tile):
            run.memo.inspected.append(tile)
            run.memo.preview_uncertain = not sent
        return name, remember
    return None
