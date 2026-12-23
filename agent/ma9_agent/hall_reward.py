"""Passive Hall previews and the final two-card showcase. No offers or generic confirmations."""

import re
from pathlib import Path

import cv2

from . import daily_event_screen as screen
from .currency_guard import is_forbidden_purchase_visual
from .screen_risk import CRITICAL, SPEND, spend_text, store_grid, risk_words
from .viewport import action_layout, template_scales


def reward_images(module):
    # Resolve only this checkout or the marked package containing this agent.
    root = Path(module).resolve().parents[2]
    if root.name == "ma9-agent" and root.parent.name == "agent":
        package = root.parent.parent
        if (package / ".ma9-portable-root").is_file():
            return package / "resource/image"
    images = root / "resource/image"
    return images if images.is_dir() else root / "assets/resource/image"


def _title(rows, view):
    def text(rect):
        return screen.text_in(rows, view.bounds_ltrb_to_canvas(rect, "left", v_anchor="top"), .88)
    return text((140,25,390,75)) == "名人堂" and text((142,76,430,130)) == "狂野之星组"


def preview_coins(frame, rows, images=None):
    """Read the visible gold cards. Never return a target or approve the animation."""
    view = action_layout(frame)
    if not view or not _title(rows, view):
        return None
    text = spend_text(rows)
    if (risk_words(rows) or CRITICAL.search(text) or store_grid(rows, frame=frame)
            or is_forbidden_purchase_visual(frame) or any(s in text for s in ("购买","确认","支付","继续","充值","商店"))):
        return None
    prompt = view.bounds_ltrb_to_canvas((482,622,800,707), "center", v_anchor="bottom")
    if screen.text_in(rows, prompt, .92) != "点击任意位置跳过":
        return None
    # The animated blueprint to the right may itself display a conversion price.
    count = sum(row.get("text") == "金币" for row in rows)
    if count > 1:
        return _gold_row(frame, rows, view, images or reward_images(__file__), count)
    if count != 1:
        return None
    for scale in template_scales(view.canvas_height):
        def area(l,t,r,b):
            return view.bounds_ltrb_to_canvas((l,round(360+(t-360)*scale),round(r*scale),
                                                round(360+(b-360)*scale)), "left", v_anchor="center")
        if screen.text_in(rows, area(100,200,201,250), .94) != "金币":
            continue
        numbers = screen.region(rows, area(0,427,162,487), 0)
        if len(numbers) != 1:
            continue
        amount = numbers[0][2]
        if (re.fullmatch(r"[1-9]\d{0,2},\d{3}", amount)
                and screen.text_in(rows, area(0,427,162,487), .94) == amount):
            return int(amount.replace(",", ""))
    return None


def _gold_row(frame, words, view, images, count):
    """Associate moving amounts with their own labels and credit icons."""
    from .screen_evidence import Evidence, only
    from .vision import load_template
    from .mp_event_rewards import CREDIT_ART
    art = load_template(images, *CREDIT_ART)
    if art is None:
        return None
    rows = Evidence.for_frame(words, frame)
    cy = view.y_to_canvas(360, "center")
    labels = sorted((w for w in rows.words if w.text == "金币"), key=lambda w: w.x)
    if len(labels) != count or any(abs(b.x-a.x-283) > 6 for a,b in zip(labels, labels[1:])):
        return None
    amounts = []
    for label in labels:
        cx = label.x-77
        value = only(rows.region((cx-70, cy+68, cx+70, cy+119), 0))
        if (label.score < .94 or abs(label.y-cy+136) > 6 or not value or value.score < .95
                or abs(value.y-cy-95) > 5 or abs(value.x-cx) > 5
                or not re.fullmatch(r"[1-9][0-9]{0,2},[0-9]{3}", value.text)):
            return None
        # Keep at least 80% of the credit artwork even at the left edge.
        x, y = value.point
        h, w = art.shape[:2]
        left, top = x-w//2-6, y-121-h//2-6
        cut = max(0, -left)
        region = frame[top:top+h+12, max(0,left):left+w+12]
        if (cut > w//5 or region.shape[0] < h or region.shape[1] < w-cut
                or not _credit_art(region, art, cut)):
            return None
        amounts.append(int(value.text.replace(",", "")))
    return tuple(amounts)


def _credit_art(region, art, cut):
    """Passive evidence only. A cyan reveal bar can hide the base of the stack."""
    if cv2.matchTemplate(region, art[:,cut:], cv2.TM_CCOEFF_NORMED).max() >= .94:
        return True
    if cut:
        return False
    # Never combine two partial views. Require the intact upper two thirds,
    # with a stronger match, and a full-width scan line below them.
    top = 2 * len(art) // 3
    b, g, r = cv2.split(region[top:])
    sweep = ((b > 213) & (g > 188) & (r < 146) & (b >= g)).mean(axis=1) > .95
    return (sweep.sum() >= 5 and
            cv2.matchTemplate(region[:top+12], art[:top], cv2.TM_CCOEFF_NORMED).max() >= .98)


class PreviewCredits:
    """Join successive card windows by overlap, never sum repeated observations."""
    def __init__(self):
        self.cards = ()
        self.samples = 0
        self.previous = None

    def observe(self, amount):
        # A single isolated number has no supporting neighbour.
        repeated = amount == self.previous
        self.previous = amount
        if not amount or (isinstance(amount, int) and not repeated):
            return
        row = (amount,) if isinstance(amount, int) else amount
        overlap = next((n for n in range(min(len(row),len(self.cards)),0,-1)
                        if self.cards[-n:] == row[:n]), 0)
        if self.cards and not overlap:
            raise RuntimeError("名人堂金币奖励不一致")
        self.cards += row[overlap:]
        self.samples += 2 if isinstance(amount, int) else 1

    @property
    def total(self):
        return sum(self.cards) if self.samples >= 2 else None


def _card_labels(rows, view, scale):
    def label(rect):
        l,t,r,b = rect
        top, bottom = (round(360+(v-360)*scale) for v in (t,b))
        return screen.text_in(rows, view.bounds_ltrb_to_canvas(
            (l,top,r,bottom), "center", v_anchor="center"), .88)
    if label((286,218,383,269)) != "金币" or label((687,218,785,269)) != "蓝币":
        return None
    coins = label((140,444,379,509))
    tokens = label((556,444,766,509))
    if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3}){0,2}", coins) and re.fullmatch(r"[1-9]\d{0,3}", tokens):
        return int(tokens), int(coins.replace(",", ""))


def _token_present(frame, images, scales):
    h, w = frame.shape[:2]
    for scale in scales:
        # Normalize the center-anchored card art into the original 480p crop.
        size = round(w * 853 / (1280 * scale)), round(h * 480 / (720 * scale))
        dx, dy = (size[0]-853)//2, (size[1]-480)//2
        if screen.match(cv2.resize(frame, size), images / "daily_events", "token",
                        (364+dx,169+dy,518+dx,305+dy), .95):
            return True
    return False


def hall_cards(frame, rows, images=None):
    view = action_layout(frame)
    if not view or len(rows) != 7 or any(r.get("confidence", 0) < .88 for r in rows):
        return None
    confirm = view.bounds_ltrb_to_canvas((1080,610,1250,702), "right", v_anchor="bottom")
    if not _title(rows, view) or screen.text_in(rows, confirm, .88) != "继续":
        return None
    scales = template_scales(view.canvas_height)
    answers = {answer for s in scales if (answer := _card_labels(rows, view, s))}
    if len(answers) != 1:
        return None
    tokens, coins = answers.pop()
    clean = [r for r in rows if r["text"] != "蓝币"]
    text = spend_text(clean)
    if (len(clean) != 6 or CRITICAL.search(text) or SPEND.search(text)
            or store_grid(rows, frame=frame) or is_forbidden_purchase_visual(frame)):
        return None
    if images is None:
        images = reward_images(__file__)
    try:
        if not _token_present(frame, images, scales):
            return None
        region = view.bounds_ltrb_to_canvas((1020,610,1270,714), "right", v_anchor="bottom")
        pos = screen.match(frame, images / "daily_loot", "prize_next", region, .93)
    except (OSError, cv2.error):
        return None
    if pos:
        return dict(tokens=tokens, coins=coins, target=pos)
