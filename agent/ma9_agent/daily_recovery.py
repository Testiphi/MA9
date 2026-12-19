"""Bounded pre-entry recovery. No action here can select a race or authorize spending."""
from __future__ import annotations

import cv2

from . import daily_event_screen as screen
from .daily_event_tickets import Refill
from .mp_event_screen import _back_arrow
from .td_hud_reader import is_race_hud_alive
from .track_recognizer import mp_navigation_blocked


BLOCKED = "daily_recovery_unverified"
MISSING = "daily_loot_unavailable"


def _require(ok):
    if not ok:
        raise RuntimeError(BLOCKED)


def home_control(session):
    """Recognise the two daily tab variants. Leave the input guard to the caller."""
    if "多人" not in session.text or "赛事" not in session.text:
        return None

    def nav(icon, rect):
        return session.match("../navigation/daily_" + icon, rect, .91)

    selected = nav("selected", (480, 605, 660, 715))
    if selected:
        pos = nav("claim", (950, 470, 1220, 590)) or nav("explore", (940, 470, 1230, 590))
    else:
        pos = nav("unselected_reward", (450, 610, 680, 720)) or nav("unselected", (450, 610, 680, 720))
    return (bool(selected), pos) if pos else None


def _strip(frame):
    return frame[532:619, 100:1180]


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
                     and not session.match("loot", (0, 440, 1280, 720), .91)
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
        ready = recover_navigation(session.ctx, session.root, "main", startup="stop",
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
        if self.attempts >= (2 if self.restart else 1):
            raise RuntimeError(MISSING)
        _require(self.eligible and sweep.edges == 2 and sweep.moved_between_edges
                 and self.wallet is not None and self.tickets is not None)
        self.attempts += 1
        session.record("daily_recovery", attempt=self.attempts)
        if self.attempts == 1:
            self._confirm_missing(session, sweep)
            session.progress("重新进入每日赛事")
            session.tap(40, 28, "daily_gallery_back")
            session.read(1.6)
        else:
            session.progress("重启当前游戏后再检查一次")
            self._restart(session, sweep)
        session.check()
        self.verify_home(session)
