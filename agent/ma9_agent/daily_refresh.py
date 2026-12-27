"""Beijing day rollover. Only a verified empty gallery can request a client restart."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re

import cv2
import numpy as np

from . import daily_event_screen as screen
from .daily_event_tickets import Refill
from .daily_recovery import MISSING, LootRecovery, _back_arrow, _require, _strip, home_control
from .game_client import local_android
from .mp_control import wait_or_stop
from .screen_risk import PRICE_OR_CONFIRMATION, dialog_conflict, risk_words, spend_text, store_grid
from .td_hud_reader import is_race_hud_alive
from .track_recognizer import mp_navigation_blocked

BEIJING = timezone(timedelta(hours=8))
GRACE = 5 * 60
MIN_CARDS = 10
PENDING = "daily_reset_pending"
INCOMPLETE = "daily_gallery_incomplete"
USED = "daily_restart_used"


@dataclass(frozen=True)
class Slots:
    """A contiguous row of live countdown strips and the artwork below them."""
    centers: tuple
    bodies: tuple
    stride: float
    width: int

    @classmethod
    def read(cls, frame):
        # This projection is evidence for coverage only. It never identifies
        # a game mode or authorizes a card tap. A notification or a red car
        # touching the strip must not fuse two cards into one.
        height, width = frame.shape[:2]
        scale = height / 720
        top, end = round(480 * scale), round(511 * scale)
        band = frame[top:end, :, :3]
        red = cv2.inRange(band, (0, 0, 181), (144, 104, 255))
        columns = (np.count_nonzero(red, axis=0) > .54 * len(red)).astype(np.uint8)
        runs = cv2.morphologyEx(columns[None], cv2.MORPH_CLOSE,
                                np.ones((1, round(9 * scale)), np.uint8))
        radius = round(46 * scale)
        centers, bodies = [], []
        for x, _, w, _, _ in cv2.connectedComponentsWithStats(runs)[2][1:]:
            cx = int(x) + round(81 * scale)
            if not (111 * scale <= w <= 133 * scale and radius <= cx <= width - radius):
                continue
            art = frame[round(552 * scale):round(636 * scale), cx-radius:cx+radius, :3]
            if not art.size or np.std(art, axis=(0, 1)).max() < 12:
                return None
            centers.append(cx)
            bodies.append(cv2.resize(art, (32, 28), interpolation=cv2.INTER_AREA))
        stride = 185 * scale
        if len(centers) < 2 or any(abs(b-a-stride) > 9*scale for a, b in zip(centers, centers[1:])):
            return None
        return cls(tuple(centers), tuple(bodies), stride, width)


class GalleryCoverage:
    """Count slots from left to right, proving overlap at every swipe.

    Similar neighbouring illustrations are separate when seen side by side.
    A returning page, a gap, or ambiguous overlap cannot add to the count.
    """
    def __init__(self):
        self.last = None
        self.count = 0
        self.valid = True
        self.pages = 0

    @staticmethod
    def _same(left, right):
        # A clipped countdown can shift its estimated centre by a few
        # original pixels. Register only horizontally, within one column.
        return min(cv2.absdiff(left[:, 1:-1], right[:, i:i+30]).mean()
                   for i in range(3)) < 8

    def add(self, frame, *, promo):
        if not self.valid:
            return
        row = Slots.read(frame)
        if not row:
            self.valid = False
            return
        if self.last is None:
            # Allow exactly one selected promotional tile before the first
            # timer. Never count it as a playable event.
            limit = (2.05 if promo else 1.12) * row.stride
            if row.centers[0] > limit:
                self.valid = False
                return
            self.count = len(row.centers)
        else:
            prev = self.last
            if prev.width != row.width or prev.stride != row.stride:
                self.valid = False
                return
            overlaps = []
            for n in range(1, min(len(prev.bodies), len(row.bodies))+1):
                offsets = [x-y for x, y in zip(prev.centers[-n:], row.centers)]
                if min(offsets) < -4 or max(offsets)-min(offsets) > 6:
                    continue
                if all(self._same(a, b) for a, b in zip(prev.bodies[-n:], row.bodies)):
                    overlaps.append(n)
            if len(overlaps) != 1:
                self.valid = False
                return
            self.count += len(row.centers) - overlaps[0]
        self.last = row
        self.pages += 1

    @property
    def complete(self):
        return (self.valid and self.pages >= 2 and self.count >= MIN_CARDS
                and self.last.centers[-1] >= self.last.width - 1.12 * self.last.stride)


def calculating(rows, frame):
    """Recognize the two-line result status inside a tile, never an arbitrary popup."""
    h, w = frame.shape[:2]
    scale = h / 720
    headers, endings = [], []
    for row in rows:
        box = row.get("box") or ()
        if len(box) != 4:
            continue
        x, y, bw, bh = box
        cx, cy = x + bw/2, y + bh/2
        if not (48*scale < cx < w-48*scale and 561*scale < cy < 659*scale
                and 24*scale < bw < 145*scale and 10*scale <= bh <= 34*scale):
            continue
        text = screen.compact(row.get("text", ""))
        if text == "正在计算" and row.get("confidence", 0) >= .90:
            headers.append((cx, cy))
        elif re.fullmatch(r"结果[.…。]*", text) and row.get("confidence", 0) >= .50:
            endings.append((cx, cy))
    return any(abs(l-r) <= 12*scale and 10*scale <= b-t <= 35*scale
               for l, t in headers for r, b in endings)


def claim_restart(root, day, session):
    """Consume before dispatch, including a failed dispatch or process death."""
    folder = Path(root) / "config" / "daily-refresh"
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / (day.isoformat() + ".json")
    try:
        with marker.open("x", encoding="utf8") as out:
            json.dump(dict(day=day.isoformat(), session=session, action="restart_current"), out)
            out.flush()
            os.fsync(out.fileno())
    except FileExistsError:
        raise RuntimeError(USED) from None


def midnight_recovery(session, fallback):
    """Only a normal rotation spanning midnight or started during the grace period."""
    cycle = getattr(getattr(session, "ctx", None), "basic_cycle", None)
    progress = getattr(session, "run_progress", None)
    args = getattr(session, "args", None)
    if (cycle is None or cycle.kind != "regular" or cycle.pending != "daily_loot"
            or not args or args.mode != "race" or getattr(args, "track", None) != "自动识别"
            or not getattr(args, "auto_navigate", False) or session.tape_mode != "daily_car_loot"
            or any(getattr(args, k, False) for k in ("coin_run", "manual_23028", "rail_left31",
                                                    "compare_rail", "arena", "require_milestones"))
            or not progress or not session.session_day or progress.day != session.session_day
            or progress.in_flight or progress.settled or progress.wallet_breaks
            or getattr(cycle, "verified_loot_day", None) == session.session_day):
        return fallback
    midnight = datetime.combine(session.session_day, datetime.min.time(), BEIJING).timestamp()
    if not midnight - cycle.duration < cycle.wall < midnight + GRACE:
        return fallback
    return MidnightRecovery(cycle, midnight, wallet=fallback.wallet, expected_blue=fallback.expected_blue)


class MidnightRecovery(LootRecovery):
    """No input while waiting. Re-enter once, then require complete live coverage."""
    def __init__(self, cycle, midnight, **kwargs):
        super().__init__(restart=True, **kwargs)
        self.cycle = cycle
        self.midnight = midnight
        self.coverage = GalleryCoverage()
        self.saw_card = False
        self.reentry = False
        self.claimed = False

    def check_cached_entry(self, session):
        """Do not carry yesterday's open hub into a new-day dispatch."""
        from .daily_loot import guard_reason, read_balances
        from .navigation import recover_navigation

        if self.cycle.wall >= self.midnight or not session.hub():
            return
        self.wait_for_reset(session)
        for delay in (0, .35):
            session.read(delay)
            self.checkpoint(session)
            _require(session.hub() and not guard_reason(session.frame, session.rows)
                     and not dialog_conflict(session.rows, session.frame)
                     and not is_race_hud_alive(session.frame, bgr=True).alive
                     and not mp_navigation_blocked(session.frame, session.rows))
            self.verify_wallet(read_balances(session.frame, session.rows))
        _require(recover_navigation(session.ctx, session.bundle_root, "main", startup="stop",
                                    menu_only=True, checkpoint=lambda: self.checkpoint(session)))
        session.read()
        self.verify_home(session)
        self.attempts = 1
        session.record("daily_reset_reenter", origin="previous_hub", frame=session.n)

    def verify_home(self, session):
        _require(not dialog_conflict(session.rows, session.frame))
        super().verify_home(session)

    def checkpoint(self, session):
        from .cycle_policy import RACE_STATE_IDLE, RACE_STATE_RETURNED

        session.check()
        session.check_start_budget()
        cycle, progress = self.cycle, session.run_progress
        wall, elapsed = cycle.now(), cycle.clock() - cycle.started
        _require(cycle is session.ctx.basic_cycle and cycle.kind == "regular"
                 and cycle.pending == "daily_loot" and not cycle.expired()
                 and not cycle.protected and not cycle.preview and not cycle.placement
                 and not cycle.active_start and not cycle.sending and not cycle.suspected_start
                 and cycle.lifecycle.get("state") in (RACE_STATE_IDLE, RACE_STATE_RETURNED)
                 and not cycle.reservations and not progress.in_flight and not progress.settled
                 and progress.rounds == cycle.pending_rounds and progress.remaining > 0
                 and datetime.fromtimestamp(wall, BEIJING).date() == progress.day == session.session_day
                 and 0 <= elapsed < cycle.duration and abs(wall - cycle.wall - elapsed) <= 5
                 and not any(Refill(session.root, False).pending()))
        return wall - self.midnight

    def wait_for_reset(self, session):
        now = self.checkpoint(session)
        if now >= GRACE:
            return
        session.check_start_budget(wait_seconds=GRACE-now)
        session.progress("等待北京时间 00:05 后重新进入每日赛事")
        session.record("daily_reset_wait", seconds=round(GRACE-now, 2))
        # Recompute from both clocks. Stop is checked during the sleep, and
        # a graceful finish is honoured before any later input.
        for _ in range(64):
            wait_or_stop(session.ctx, min(5., GRACE-now))
            now = self.checkpoint(session)
            if now >= GRACE:
                return
        raise RuntimeError(PENDING)

    def _target(self, session):
        if ("每日车辆战利品" in session.text or session.loot_card_selected()
                or session.match("loot", session._bounds((0, 440, 1280, 720), "stretch", "bottom"), .91)):
            return True
        diag = {}
        points = screen.locate_loot_tile_points(session.frame, session.rows, session.directory, diag=diag)
        return bool(points or diag.get("card_hit"))

    def _read_empty(self, session):
        """No action. Every veto outside the already certified banner is kept."""
        from .daily_loot import guard_reason, read_balances

        self.checkpoint(session)
        frame, rows = session.frame, session.rows
        _require(not dialog_conflict(rows, frame)
                 and session.gallery() and "精选奖励" in session.text and _back_arrow(frame)
                 and not mp_navigation_blocked(frame, rows) and not is_race_hud_alive(frame, bgr=True).alive)
        promo = "限时充值奖励" in session.text
        if promo:
            evidence = session._promo_evidence(rows)
            _require(evidence)
            clean, wallet, tickets = evidence
        else:
            clean, wallet, tickets = rows, read_balances(frame, rows), session.current_tickets()
        _require(not guard_reason(frame, clean) and not risk_words(clean) and not store_grid(clean, frame=frame)
                 and not PRICE_OR_CONFIRMATION.search(spend_text(clean, frame=frame))
                 and tickets is not None and self.tickets in (None, tickets))
        self.verify_wallet(wallet)
        self.tickets = tickets
        if self._target(session):
            self.saw_card = True
            return None
        _require(not self.saw_card and not getattr(session, "_saw_loot_art", False))
        pending = calculating(rows, frame)
        if not pending and any(t in session.text for t in ("正在计算", "计算结果", "结果…", "结果..")):
            raise RuntimeError(PENDING)
        _require(pending or list(screen.timed_centers(frame)))
        return promo, pending

    def _pair(self, session):
        state = self._read_empty(session)
        if state is None:
            return None
        previous = _strip(session.frame).copy()
        session.read(.35)
        latest = self._read_empty(session)
        if latest is None:
            return None
        _require(state == latest and previous.shape == _strip(session.frame).shape
                 and cv2.absdiff(previous, _strip(session.frame)).mean() < 2)
        return state

    def page(self, session):
        """Return control for normal selection, an empty-page swipe, or safe re-entry."""
        _require(not dialog_conflict(session.rows, session.frame))
        if self._target(session):
            self.saw_card = True
            return "normal"
        state = self._pair(session)
        if state is None:
            return "normal"
        if self.attempts == 0:
            self.reentry = True
            if state[1]:
                session.record("daily_reset_calculating", frame=session.n)
            return "reenter"
        if state[1]:
            raise RuntimeError(PENDING)
        self.promo = state[0]
        return "scroll"

    def swept(self, session, sweep):
        # The first edge is the leftmost page. Only the ordered pass from
        # there to the rightmost page can prove distinct slots.
        if sweep.edges in (1, 2):
            self.coverage.add(session.frame, promo=self.promo)
            session.record("daily_gallery_scan", cards=self.coverage.count,
                           continuous=self.coverage.valid, edges=sweep.edges, frame=session.n)

    def recover(self, session, sweep):
        self.checkpoint(session)
        if self.attempts >= 2:
            raise RuntimeError(MISSING)
        if not self.attempts:
            _require(self.reentry)
            self.wait_for_reset(session)
            # Never act on the pre-wait image. A card that arrived while
            # waiting must undergo the normal selection and price checks.
            session.read()
            if self._pair(session) is None:
                return
            _require(self.checkpoint(session) >= GRACE)
            self.attempts = 1
            session.record("daily_reset_reenter", frame=session.n)
            session.progress("重新进入每日赛事核对战利品")
            session.tap(*session._pt((40, 28), "left", "top"), "daily_gallery_back")
            session.read(1.6)
            self.verify_home(session)
            return
        if local_android(session.ctx):
            raise RuntimeError(MISSING)
        if not (sweep.edges == 2 and sweep.moved_between_edges and self.coverage.complete):
            raise RuntimeError(INCOMPLETE)
        self.attempts = 2
        session.progress("战利品仍缺失，核对当前客户端和结算状态")
        self._restart(session, sweep)

    def _confirm_missing(self, session, sweep):
        _require(self.checkpoint(session) >= GRACE and self.attempts == 2 and not self.claimed
                 and self.coverage.complete and sweep.edges == 2 and sweep.moved_between_edges)
        session.read()
        state = self._pair(session)
        _require(state and not state[1] and sweep.unchanged(session.frame)
                 and self.checkpoint(session) >= GRACE and self.cycle.wallet in (None, self.wallet))
        claim_restart(session.root, session.session_day, self.cycle.log.name)
        self.claimed = True
        self.cycle.begin_daily_refresh(session.session_day, self.coverage.count, self.wallet)
        session.record("daily_restart_reserved", day=session.session_day.isoformat(), cards=self.coverage.count)
        return True

    def _restart(self, session, sweep):
        from .daily_loot import guard_reason, read_balances
        from .game_client import restart_current, wake
        from .navigation import recover_navigation

        def checkpoint():
            self.checkpoint(session)

        session.check_start_budget(wait_seconds=45)
        channel = restart_current(session.ctx, checkpoint=checkpoint,
                                  confirm=lambda: self._confirm_missing(session, sweep))
        checkpoint()
        if not self.claimed or not channel:
            raise RuntimeError("daily_restart_unverified")
        session.progress("等待同服游戏回到主页")
        ready = recover_navigation(session.ctx, session.bundle_root, "main", startup="stop",
                                   menu_only=True, huawei=channel == "华为", checkpoint=checkpoint)
        _require(ready)
        first = None
        for delay in (0, .35):
            session.read(delay)
            checkpoint()
            frame, rows = session.frame, session.rows
            info = wake(session.ctx, inspect_only=True, checkpoint=checkpoint)
            wallet = read_balances(frame, rows)
            if (info.get("status") != "inspected" or info.get("foreground") != channel
                    or info.get("huawei_overlay") or not home_control(session) or not wallet
                    or dialog_conflict(rows, frame) or guard_reason(frame, rows)
                    or risk_words(rows) or store_grid(rows, frame=frame)
                    or PRICE_OR_CONFIRMATION.search(spend_text(rows, frame=frame))
                    or first not in (None, wallet)):
                raise RuntimeError("daily_restart_unverified")
            first = wallet
        checkpoint()
        gap = self.cycle.finish_daily_refresh(first)
        session.run_progress.resume_wallet(first, gap, refresh_day=self.cycle.refresh_day)
        self.wallet = first
        self.tickets = None
        self.coverage = GalleryCoverage()
        session.record("daily_restart_confirmed", channel=channel, seconds=round(gap, 2), wallet=first)
