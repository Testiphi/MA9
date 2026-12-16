"""Only the passive two-card Hall showcase. No offers or generic confirmations."""

import re
from pathlib import Path

import cv2

from . import daily_event_screen as screen
from .currency_guard import is_forbidden_purchase_visual
from .screen_risk import CRITICAL, SPEND, spend_text, store_grid


def reward_images(module):
    # Resolve only this checkout or the marked package containing this agent.
    root = Path(module).resolve().parents[2]
    if root.name == "ma9-agent" and root.parent.name == "agent":
        package = root.parent.parent
        if (package / ".ma9-portable-root").is_file():
            return package / "resource/image"
    images = root / "resource/image"
    return images if images.is_dir() else root / "assets/resource/image"


def hall_cards(frame, rows, images=None):
    if frame is None or frame.shape != (720, 1280, 3) or len(rows) != 7:
        return None
    if any(r.get("confidence", 0) < 0.88 for r in rows):
        return None

    def label(box):
        return screen.text_in(rows, box, 0.88)

    if (
        label((140, 25, 390, 75)) != "名人堂"
        or label((142, 76, 430, 130)) != "狂野之星组"
        or label((286, 218, 383, 269)) != "金币"
        or label((687, 218, 785, 269)) != "蓝币"
        or label((1080, 610, 1250, 702)) != "继续"
    ):
        return None
    coins = label((140, 444, 379, 509))
    tokens = label((556, 444, 766, 509))
    if not re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3}){0,2}", coins) or not re.fullmatch(r"[1-9]\d{0,3}", tokens):
        return None
    clean = [r for r in rows if r["text"] != "蓝币"]
    text = spend_text(clean)
    if (
        len(clean) != 6
        or CRITICAL.search(text)
        or SPEND.search(text)
        or store_grid(rows)
        or is_forbidden_purchase_visual(frame)
    ):
        return None
    if images is None:
        images = reward_images(__file__)
    try:
        token = screen.match(
            cv2.resize(frame, (853, 480)), images / "daily_events", "token", (364, 169, 518, 305), 0.95
        )
        pos = screen.match(frame, images / "daily_loot", "prize_next", (1020, 610, 1270, 714), 0.93)
    except (OSError, cv2.error):
        return None
    if token and pos:
        return dict(tokens=int(tokens), coins=int(coins.replace(",", "")), target=pos)
