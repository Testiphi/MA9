"""Bounded pre-entry recovery. No action here can select a race or authorize spending."""
from __future__ import annotations

import cv2

from . import daily_event_screen as screen
from .daily_event_tickets import Refill
from .game_client import local_android
from .mp_event_screen import _back_arrow
from .screen_risk import risk_words
from .td_hud_reader import is_race_hud_alive
from .track_recognizer import mp_navigation_blocked
from .viewport import layout_of_frame
from .vision import control_pixels


BLOCKED = "daily_recovery_unverified"
MISSING = "daily_loot_unavailable"


def _require(ok):
    if not ok:
        raise RuntimeError(BLOCKED)


def _home_control_ocr_fallback(session, frame, layout, *, template_selected=False):
    """Cross-aspect zero-spend fallback for Home -> Daily Events when template matching misses."""
    rows = getattr(session, "rows", None) or ()
    if frame is None or getattr(frame, "ndim", 0) != 3 or not rows:
        return None
    ch, cw = int(frame.shape[0]), int(frame.shape[1])
    if ch < 360 or cw < 640 or _back_arrow(frame) or risk_words(rows):
        return None

    # Confirm genuine Home bottom navigation bar (requires Multiplayer + Daily + >=1 other tab).
    tabs_rect = layout.bounds_ltrb_to_canvas((0, 605, 1280, 720), "stretch", v_anchor="bottom")
    tab_words = screen.region(rows, tabs_rect, 0.78)
    tab_texts = {t for _, _, t in tab_words}
    has_mp = bool(tab_texts & {"多人", "多人游戏"})
    other_tabs = sum(
        (
            bool(tab_texts & {"通行证", "传奇通行证"}),
            bool(tab_texts & {"赛季", "赛季赛事"}),
            bool(tab_texts & {"俱乐部", "我的俱乐部"}),
            bool(tab_texts & {"单人", "单人模式"}),
        )
    )
    if not has_mp or other_tabs < 1:
        return None

    # Locate the Daily Events bottom tab center from live OCR.
    # Start right of the Season Events tab (x=435) so "赛季赛事"'s "赛事" can
    # never be mistaken for "每日赛事".
    daily_rect = layout.bounds_ltrb_to_canvas((435, 605, 720, 720), "center", v_anchor="bottom")
    daily_anchors = []
    event_hits = []
    season_hits = []
    mp_hits = []
    for row in rows:
        box = row.get("box")
        if not box or len(box) != 4 or row.get("confidence", 0) < 0.78:
            continue
        x, y, w, h = box
        cx, cy = x + w / 2.0, y + h / 2.0
        if not (tabs_rect[0] <= cx < tabs_rect[2] and tabs_rect[1] <= cy < tabs_rect[3]):
            continue
        txt = screen.compact(row.get("text", ""))
        if daily_rect[0] <= cx < daily_rect[2] and daily_rect[1] <= cy < daily_rect[3]:
            if "每日" in txt:
                daily_anchors.append((cx, cy))
            elif txt == "赛事":
                event_hits.append((cx, cy))
        if txt in ("赛季", "赛季赛事"):
            season_hits.append((cx, cy))
        elif txt in ("多人", "多人游戏"):
            mp_hits.append((cx, cy))
    daily_hits = list(daily_anchors)
    if daily_anchors:
        anchor_x = sum(p[0] for p in daily_anchors) / len(daily_anchors)
        daily_hits.extend(p for p in event_hits if abs(p[0] - anchor_x) <= 65)
    elif other_tabs >= 3 and season_hits and mp_hits:
        # Bright glare on the active Multiplayer tab can wash out the unselected
        # Daily Events text ("每日赛事"). When all surrounding Home bar tabs are
        # intact, Daily Events sits midway between 赛季赛事 and 多人游戏.
        sx = sum(p[0] for p in season_hits) / len(season_hits)
        sy = sum(p[1] for p in season_hits) / len(season_hits)
        mx = sum(p[0] for p in mp_hits) / len(mp_hits)
        my = sum(p[1] for p in mp_hits) / len(mp_hits)
        mid_x, mid_y = (sx + mx) / 2.0, (sy + my) / 2.0
        if (cw * 0.25 <= (mx - sx) <= cw * 0.42
                and daily_rect[0] <= mid_x < daily_rect[2]
                and daily_rect[1] <= mid_y < daily_rect[3]):
            daily_hits.append((mid_x, mid_y))
    if not daily_hits:
        return None
    tab_pt = (
        int(round(sum(p[0] for p in daily_hits) / len(daily_hits))),
        int(round(sum(p[1] for p in daily_hits) / len(daily_hits))),
    )

    # Locate right-side Daily Events entry CTA ("探索赛事" / "领奖") if currently visible.
    cta_rect = (
        int(round(layout.x_to_canvas(780, "center"))),
        int(round(layout.y_to_canvas(400, "center"))),
        min(cw, int(round(layout.x_to_canvas(1265, "right")))),
        min(ch, int(round(layout.y_to_canvas(635, "bottom")))),
    )
    explore_pt = None
    claim_pt = None
    for row in rows:
        box = row.get("box")
        if not box or len(box) != 4 or row.get("confidence", 0) < 0.80:
            continue
        x, y, w, h = box
        cx, cy = x + w / 2.0, y + h / 2.0
        if not (cta_rect[0] <= cx < cta_rect[2] and cta_rect[1] <= cy < cta_rect[3]):
            continue
        txt = screen.compact(row.get("text", ""))
        if "探索赛事" in txt:
            explore_pt = (int(round(cx)), int(round(cy)))
            break
        if txt in ("领取", "领奖", "领取奖励") and claim_pt is None:
            claim_pt = (int(round(cx)), int(round(cy)))

    # Active Home bottom tab tile has bright white fill (same rule as nav_index).
    y0, y1 = max(0, ch - 78), max(1, ch - 14)
    x0, x1 = max(0, tab_pt[0] - 70), min(cw, tab_pt[0] + 70)
    patch = control_pixels(frame, frame[y0:y1, x0:x1])
    tab_white = float((patch.min(axis=2) >= 210).mean()) if patch.size else 0.0
    daily_tab_active = bool(template_selected or tab_white >= 0.30)
    if not daily_anchors:
        # Midpoint fallback can only switch to an unselected Daily tab, never tap a CTA.
        return None if (daily_tab_active or explore_pt is not None) else (False, tab_pt)
    if daily_tab_active or explore_pt is not None:
        # Only accept "领取" CTA when the Daily tab itself is verified active (never Club's "领取").
        cta_pt = explore_pt or (claim_pt if daily_tab_active else None)
        return (True, cta_pt) if cta_pt is not None else None
    return (False, tab_pt)


def home_control(session):
    """Recognise the two daily tab variants across 16:9 / 16:10 / 3:2 / 20:9.

    Leave the input guard to the caller.
    """
    if "多人" not in session.text or ("赛事" not in session.text and "每日" not in session.text):
        return None

    frame = getattr(session, "frame", None)
    layout = layout_of_frame(frame)

    def nav(icon, rect, anchor="center", v_anchor="bottom"):
        return session.match(
            "../navigation/daily_" + icon,
            layout.bounds_ltrb_to_canvas(rect, anchor, v_anchor=v_anchor),
            .91,
        )

    selected = nav("selected", (460, 605, 680, 720), "center", "bottom")
    if selected:
        pos = (
            nav("claim", (930, 460, 1245, 610), "center", "bottom")
            or nav("explore", (920, 460, 1245, 610), "center", "bottom")
            or nav("claim", (930, 460, 1245, 610), "right", "bottom")
            or nav("explore", (920, 460, 1245, 610), "right", "bottom")
        )
        if pos:
            return (True, pos)
    else:
        pos = (
            nav("unselected_reward", (440, 605, 690, 720), "center", "bottom")
            or nav("unselected", (440, 605, 690, 720), "center", "bottom")
        )
        if pos:
            return (False, pos)

    return _home_control_ocr_fallback(session, frame, layout, template_selected=bool(selected))


def _strip(frame):
    layout = layout_of_frame(frame)
    x0, y0, x1, y1 = layout.bounds_ltrb_to_canvas((100, 532, 1180, 619), "stretch", v_anchor="bottom")
    return frame[y0:y1, x0:x1]


class GallerySweep:
    """Share the gallery motion detector. Individual tasks retain their own search order."""
    def __init__(self, direction, *, confirmations=1):
        self.direction = direction
        self.confirmations = confirmations
        self.edges = 0
        self.moved_between_edges = False
        self.reset_view()

    def reset_view(self):
        self.previous = None
        self.still = 0

    def observe(self, frame):
        current = _strip(frame)
        if self.previous is not None:
            diff = cv2.absdiff(current, self.previous).mean()
            if diff >= 7 and self.edges == 1:
                self.moved_between_edges = True
            self.still = self.still + 1 if diff < 2 else 0
            if self.still >= self.confirmations:
                self.direction *= -1
                self.edges += 1
                self.still = 0
        self.previous = current.copy()

    def unchanged(self, frame):
        return self.previous is not None and cv2.absdiff(_strip(frame), self.previous).mean() < 2


class LootRecovery:
    """A fresh search may re-enter once, then optionally restart the same client once."""
    def __init__(self, *, restart, wallet=None, expected_blue=None):
        self.restart = restart is True
        self.attempts = 0
        self.wallet = wallet
        self.expected_blue = expected_blue
        self.tickets = None
        self.eligible = True

    def verify_wallet(self, wallet):
        _require(wallet and self.wallet in (None, wallet)
                 and self.expected_blue in (None, wallet[0]))
        self.wallet = wallet

    def observe(self, session):
        from .daily_loot import read_balances

        # Free loot never needs activity tickets. An unreadable count only
        # disallows recovery. It must not enable a refill or imply an empty list.
        self.verify_wallet(read_balances(session.frame, session.rows))
        count = screen.tickets(session.frame, session.rows, session.directory)
        if count is None:
            self.eligible = False
        else:
            _require(self.tickets in (None, count))
            self.tickets = count

    def _confirm_missing(self, session, sweep):
        from .daily_loot import guard_reason

        session.check()
        _require(not any(Refill(session.root, False).pending()))
        for delay in (0, .35):
            session.read(delay)
            session.check()
            frame, rows = session.frame, session.rows
            _require(session.gallery() and "精选奖励" in session.text and _back_arrow(frame)
                     and not guard_reason(frame, rows) and not mp_navigation_blocked(frame, rows)
                     and not is_race_hud_alive(frame, bgr=True).alive
                     and sweep.unchanged(frame) and list(screen.timed_centers(frame))
                     and "每日车辆战利品" not in session.text
                     and not session.match("loot", session._bounds((0, 440, 1280, 720), "stretch", "bottom"), .91)
                     and not list(screen.loot_tiles(frame, rows, session.directory)))
            self.observe(session)
            _require(self.eligible)
        return True

    def _restart(self, session, sweep):
        from .game_client import restart_current, wake
        from .navigation import recover_navigation

        channel = restart_current(session.ctx, checkpoint=session.check,
                                  confirm=lambda: self._confirm_missing(session, sweep))
        session.check()
        _require(channel)
        ready = recover_navigation(session.ctx, getattr(session, "bundle_root", session.root), "main", startup="stop",
                                   huawei=channel == "华为", checkpoint=session.check, menu_only=True)
        session.check()
        _require(ready)
        info = wake(session.ctx, inspect_only=True, checkpoint=session.check)
        session.check()
        _require(info.get("status") == "inspected" and info.get("foreground") == channel
                 and not info.get("huawei_overlay"))
        session.read()
        self.verify_home(session)
        if session.gate_wallet is not None:
            session.check_milestones()

    def verify_home(self, session):
        from .daily_loot import guard_reason, read_balances

        session.check()
        _require(home_control(session) and not guard_reason(session.frame, session.rows))
        self.verify_wallet(read_balances(session.frame, session.rows))

    def recover(self, session, sweep):
        session.check()
        if self.attempts >= (2 if self.restart and not local_android(session.ctx) else 1):
            raise RuntimeError(MISSING)
        _require(self.eligible and sweep.edges == 2 and sweep.moved_between_edges
                 and self.wallet is not None and self.tickets is not None)
        self.attempts += 1
        session.record("daily_recovery", attempt=self.attempts)
        if self.attempts == 1:
            self._confirm_missing(session, sweep)
            session.progress("重新进入每日赛事")
            session.tap(*session._pt((40, 28), "left", "top"), "daily_gallery_back")
            session.read(1.6)
        else:
            session.progress("重启当前游戏后再检查一次")
            self._restart(session, sweep)
        session.check()
        self.verify_home(session)
