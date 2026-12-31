"""Bounded, read-only inventory pass over the global garage (Android DevicePort)."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
from threading import Lock
import time
from uuid import uuid4

import cv2
import numpy as np

from .. import global_garage_prepare_executor as controls
from .. import global_garage_screen as screen
from .. import user_garage_processing as processing
from .. import user_garage_tail as tail
from ..account_memo import AccountMemoStore, resolve_account_memo_path
from ..device_port import capture_page
from ..gauntlet_mobile_garage import garage_page, garage_views
from ..global_garage_prepare_observation import observe
from ..screen_risk import CRITICAL
from ..viewport import capture_overlay, layout_of_frame
from .account_memo_boundaries import inventory_base_path
from .garage_scan_fast import complete_slots, confirmation_roi, stationary
from .garage_scan_layout import control_delta, extra_height, grid_view, panel_view
from .common_pages import _back, _home, _tabs
from .evidence import Observation, Risk, assess_risk
from .ledger import CLOSED, Entry
from .menu_evidence import button_risk, extract_garage_total_cars_from_texts, navigation_modal

_SCAN = Lock()
# Keep the normal scan cutoff. Only verified cleanup can use the extra window.
_RESTORE_RESERVE = 21.
_RESTORE_GRACE = 10.
_TAP_MAX_AGE = 3.
_SCROLL_MAX_AGE = 5.5
_FORBIDDEN = re.compile(r"试驾|未解锁|尚未解锁|锁定|未拥有|租借|限时免费|TRIAL|LOCKED|RENTAL")
_UNSAFE = re.compile(r"TOUCHDRIVE|匹配中|比赛结果|车辆选择|开始比赛|升级车辆|解锁车辆|断开连接")


class _Stop(Exception):
    pass


def _check(test, reason):
    if not test:
        raise _Stop(reason)


@dataclass(frozen=True)
class _View:
    obs: Observation
    page: str
    point: tuple | None = None
    owned: str = ""
    hint: int = 0
    offset: int = 0
    origin: bool = False


def _center(roi, offset):
    x, y, w, h = roi
    return (offset + x + w // 2, y + h // 2)


def _panel(obs):
    # The modal is centered, whereas the garage funnel belongs to the right edge.
    projected = panel_view(obs)
    frame = projected.frame
    width, height = screen.SUPPORTED_SIZE
    layout = layout_of_frame(frame)
    left, right = layout.safe_content_bounds()
    if right - left < width or frame.shape[0] != height:
        return None
    for x in dict.fromkeys(((left + right - width) // 2, (frame.shape[1] - width) // 2, left)):
        if x < left or x+width > right:
            continue
        crop = frame[:, x:x+width]
        if screen.classify_page(crop)["page"] != screen.PAGE_FILTER_PANEL:
            continue
        rows = []
        for row in projected.rows:
            if len(row.get("box") or ()) == 4:
                l, t, w, h = row["box"]
                if x <= l and l+w <= x+width:
                    rows.append(dict(row, box=[l-x, t, w, h]))
        state = controls.observe_owned_control(crop, rows)[0]
        if state in ("on", "off") and controls.observe_done_control(crop, rows)[0]:
            return _View(obs, "filter", owned=state, offset=x)
    return None


def _car_icon(obs, count):
    """The counter OCR may include the white car. Require roof, windshield, body and wheels."""
    layout = layout_of_frame(obs.frame)
    x, y, w, h = layout.roi_xywh_to_canvas((0, 4, 300, 49), "left", v_anchor="top")
    words = [word for word in obs.evidence.region((x, y, x+w, y+h), .97) if word.text == str(count)]
    if not count:
        # A fused icon + digits is only a locator, never inventory evidence.
        words = [w for w in obs.evidence.region((x, y, x+w, y+h), .75)
                 if re.fullmatch(r"门[1-9]\d{1,2}", w.text) and w.width > 1.8*h]
    if len(words) != 1:
        return None
    mask = (obs.frame[y:y+h, x:x+w].min(axis=2) > 150).astype(np.uint8)
    hits = []
    for l, t, width, height, area in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if not (.65*h <= width <= 1.5*h and 1.4 <= width/height <= 1.95 and .43 < area/(width*height) < .78):
            continue
        cx, cy = x+int(l+width//2), y+int(t+height//2)
        if not (.32*width < words[0].x-cx < 1.6*width and abs(words[0].y-cy) < .3*height):
            continue
        tile = mask[t:t+height, l:l+width]
        def fill(a, b, c, d):
            return tile[round(b*height):round(d*height), round(a*width):round(c*width)].mean()
        if (fill(.3, 0, .7, .1) > .30 and fill(.29, .12, .71, .29) < .14
                and fill(.1, .65, .9, .87) > .89 and fill(.3, .92, .7, 1) < .2
                and min(fill(0, .9, .13, 1), fill(.87, .9, 1, 1)) > .35):
            hits.append((cx, cy))
    return hits[0] if len(hits) == 1 else None


def _identify(obs, root):
    if panel := _panel(obs):
        return panel
    frame = obs.frame
    if obs.once(_tabs) >= 3:
        labels = {"车库", "我的车库", "GARAGE"}
        entry = obs.word(labels, (0, 0, screen.SUPPORTED_SIZE[0]*.36, screen.SUPPORTED_SIZE[1]*.18), threshold=.93)
        count = extract_garage_total_cars_from_texts(obs.evidence.words, frame)
        point = entry.point if entry else _car_icon(obs, count)
        return _View(obs, "home", point, hint=count or 0) if point else None
    grid = obs.once(grid_view) or obs
    if garage_page(grid.frame, grid.rows):
        views = list(garage_views(grid.frame, grid.rows))
        if not views:
            return None
        first, rows = views[0]
        dy = control_delta(frame, "filter")
        right = frame[dy:dy+screen.SUPPORTED_SIZE[1]] if dy else views[-1][0]
        if controls.observe_filter_control(right)[0]:
            layout = layout_of_frame(frame)
            _, end = layout.safe_content_bounds()
            x, y = _center(controls.FILTER_BUTTON_ROI, end-right.shape[1])
            point = (x, y+dy)
            reading = observe(first, rows, session_id="garage", frame_id=obs.seq)
            return _View(obs, "list", point, origin=reading.observation.at_d_start is True)
    if extra_height(frame) and ("车库等级" in obs.text or "筛选条件" in obs.text):
        return None  # Unverified inventory is not a navigation page.
    exit_control = _home(obs, root).get("主页") or _back(obs).get("返回")
    return _View(obs, "exit", exit_control.point) if exit_control else None


def _proofs(obs, catalog, session):
    """Global cards have different geometry from race cards. Use the RAW inventory parser."""
    obs = obs.once(grid_view) or obs
    proofs, disputes = {}, set()
    by_id = {car["id"]: car for car in catalog}
    for image, rows in garage_views(obs.frame, obs.rows):
        offset = (image.ctypes.data - obs.frame.ctypes.data) // obs.frame.strides[1]
        page = screen.read_page(image, rows, catalog, card_boxes=complete_slots(image),
                                **processing.owned_parser_flags(session))
        for card in page["cards"]:
            if card["owned"] != "owned" or card["explicit_state"] not in ("normal", "upgrade_ready"):
                continue
            x, y, w, h = card["card"]
            area = (x + offset, y, x + offset + w, y + h)
            if any(_FORBIDDEN.search(word.text.upper()) for word in obs.evidence.region(area, 0)):
                continue
            vid, basis = processing.project_card(card, catalog)
            if vid not in by_id or not basis or basis == "existing_parser:fuzzy_full_name":
                continue
            item = by_id[vid]
            grade = card["class_observation"].get("value")
            if grade and grade != item["class"]:
                continue
            score = (card["performance"] or [None])[0]
            row = {"id": vid, "class": item["class"], "title": item["title"],
                   "rank": score, "stars": (card["stars"] or {}).get("lit")}
            previous = proofs.setdefault(vid, (row, area))
            if previous[0] != row or max(abs(a-b) for a,b in zip(previous[1], area)) > 6:
                disputes.add(vid)
    return {k: v for k, v in proofs.items() if k not in disputes}


class _End:
    """Count only successful DevicePort swipes followed by two stable terminal layouts."""

    def __init__(self):
        self.last = None
        self.streak = 0
        self.r_seen = False
        self.single_column = False

    def update(self, views, swiped):
        grids = (v.obs.once(grid_view) or v.obs for v in views)
        images = [list(garage_views(o.frame, o.rows))[-1][0] for o in grids]
        a, b = map(tail.layout, images)
        self.single_column = any(len(layout.get("top", ())) == len(layout.get("bottom", ())) == 1
                                 for layout in (a, b))
        for layout in (a, b):
            if layout.get("different_section_marker_visible"):
                self.r_seen = False
            if layout.get("r_marker_score", 0) >= .98:
                self.r_seen = True
            layout["candidate"] = bool(self.r_seen and layout.get("grid_candidate"))
        stationary = tail.convergence(images[0], a, images[1], b)["passed"]
        same = (stationary and swiped and self.last is not None
                and tail.convergence(*self.last, images[1], b)["passed"])
        self.streak = self.streak + 1 if same else 0
        self.last = (images[1], b) if stationary else None
        return self.streak >= 2


def _ledger_clear(path):
    # StartLedger construction performs recovery. Only inspect the persisted receipts here.
    if not path.exists():
        return
    raw = path.read_bytes()
    _check(not raw or raw.endswith(b"\n"), "ledger_incomplete")
    latest = {}
    for i, line in enumerate(raw.splitlines()):
        data = json.loads(line)
        if i == 0 and "carried" in data:
            continue
        entry = Entry(**data)
        latest[entry.id] = entry.phase
    _check(all(p in CLOSED for p in latest.values()), "start_pending")


def _safe_view(obs, root):
    from .screen_risk import wrapped_trial_rows
    _check(obs.rows and not navigation_modal(obs) and not CRITICAL.search(obs.text)
           and not _UNSAFE.search(obs.text), "risk_veto")
    if assess_risk(obs.rows, obs.frame).level is Risk.CLEAR:
        return _identify(obs, root)
    # Only the home/back arrow may leave a verified passive trial introduction.
    copy = wrapped_trial_rows(obs.rows, obs.frame) if "试驾赛事" in obs.text else ()
    _check(copy and assess_risk(obs.rows, obs.frame, explained=copy).level is Risk.CLEAR, "risk_veto")
    view = _identify(obs, root)
    _check(view and view.page == "exit", "risk_veto")
    return view


def _same_view(first, second):
    return (first and second and first.obs.frame.shape == second.obs.frame.shape
            and (first.page, first.owned, first.hint, first.offset) ==
            (second.page, second.owned, second.hint, second.offset) and
            (first.point == second.point or first.point and second.point and math.dist(first.point, second.point) <= 5))


class _Scan:
    def __init__(self, host, channel, seconds, progress, stop):
        self.host = host
        self.context = getattr(host, "context", host)
        self.port = getattr(self.context, "port", getattr(host, "port", self.context))
        storage = getattr(self.context, "storage", getattr(host, "storage", None))
        self.root = Path(getattr(storage, "bundle_root", getattr(host, "root", Path(__file__).resolve().parents[3])))
        data = getattr(storage, "data_root", getattr(host, "data_root", None))
        self.package = channel or getattr(host, "channel_package", "") or getattr(self.context, "channel_package", "")
        path = inventory_base_path(data, self.package)
        self.ledger = Path(getattr(host, "folder", path.parent.parent / "debug/engine")) / "starts.jsonl"
        self.memo = AccountMemoStore(path, channel_package=self.package,
                                     account_anchor=getattr(self.context, "account_anchor", ""))
        self.session = uuid4().hex
        self.progress, self.stop = progress, stop
        self.until = time.monotonic() + seconds
        self.seen = set()
        self.hint = self.seq = 0
        self.previous = None
        self.last_proofs = None
        self.frame_ids = set()
        self.changed = False
        self.filter_cost = 0.
        self.complete = False
        self.epoch = getattr(self.port, "action_epoch", None)

    def check(self):
        if (self.stop and self.stop()) or getattr(self.port, "stopping", lambda: False)():
            raise _Stop("cancelled")
        _check(time.monotonic() < self.until, "timeout")
        _check(getattr(self.port, "action_epoch", None) == self.epoch, "external_input")
        current = getattr(self.context, "channel_package", "") or getattr(self.host, "channel_package", "")
        _check(not current or current == self.package, "channel_changed")
        _check(getattr(self.context, "account_anchor", "") == self.memo.account_anchor, "account_changed")
        ledger = getattr(self.host, "ledger", None)
        _check(not (getattr(ledger, "current", None) or getattr(ledger, "in_flight", False)
                    or getattr(self.context, "event_start_attempted", False)), "start_pending")

    def wait(self, seconds):
        end = time.monotonic() + seconds
        while (remaining := end - time.monotonic()) > 0:
            self.check()
            time.sleep(min(.04, remaining))

    def pixels(self):
        self.check()
        frame = capture_page(lambda port: port.capture(), self.port)
        at = time.monotonic()
        self.check()
        _check(isinstance(frame, np.ndarray) and frame.ndim == 3 and frame.shape[2] == 3, "missing_frame")
        if overlay := capture_overlay(frame):
            l, t, r, b = overlay
            _check(r <= l or b <= t, "obstructed")
        _check(self.previous is None or not np.shares_memory(frame, self.previous), "reused_frame")
        self.previous = frame
        native_id = getattr(frame, "frame_id", getattr(self.port, "frame_id", None))
        if native_id is not None:
            _check(native_id not in self.frame_ids, "reused_frame")
            self.frame_ids.add(native_id)
        self.seq += 1
        return Observation(self.seq, at, frame)

    def read(self, shot, roi=None):
        rows = tuple(self.port.ocr(shot.frame, roi))
        self.check()
        if roi and not rows:
            return self.read(shot)
        obs = Observation(shot.seq, shot.at, shot.frame, rows, complete=roi is None)
        return _safe_view(obs, self.root)

    def capture(self):
        return self.read(self.pixels())

    def scroll_pair(self):
        # Acquire two fresh snapshots before running either model. A motion
        # probe never supplies a swipe, an endpoint receipt or an owned ID.
        first = self.pixels()
        for _ in range(7):
            self.wait(.035)
            second = self.pixels()
            if stationary(first.frame, second.frame):
                break
            first = second
        else:
            return self.pair("list")
        roi = confirmation_roi(first.frame, second.frame)
        a = self.read(first, roi)
        b = self.read(second)
        if not (a and a.page == "list" and _same_view(a, b)):
            return self.pair("list")
        return a, b

    def pair(self, *pages):
        first = None
        for _ in range(8):
            view = self.capture()
            if not view or (pages and view.page not in pages):
                first = None
            elif _same_view(first, view):
                return first, view
            else:
                first = view
            self.wait(.035 if view and view.page == "list" else .08)
        raise _Stop("unverified_page")

    def act(self, view, action, *, paired=False):
        self.check()
        _ledger_clear(self.ledger)
        _check(view.obs.complete and view.obs.seq == self.seq, "stale_frame")
        scrolling = action in ("scroll", "rewind")
        max_age = _SCROLL_MAX_AGE if scrolling else _TAP_MAX_AGE
        # Revalidate before input after expensive parsing/persistence. Never redate old pixels.
        for _ in range(2):
            if time.monotonic() - view.obs.at < max_age:
                break
            fresh = self.capture()
            _check(_same_view(view, fresh), "page_changed")
            view = fresh
            _ledger_clear(self.ledger)
        obs = view.obs
        _check(time.monotonic() - obs.at < max_age, "timeout")
        if scrolling:
            _check(view.page == "list", "wrong_page")
            layout = layout_of_frame(obs.frame)
            start = layout.point_to_canvas((1050, 360), "center", v_anchor="center")
            # Use a short stroke for incomplete or single-column views.
            distance = min(800, 710+extra_height(obs.frame)) if paired else 310
            if action == "rewind":
                distance = 680
            end = layout.point_to_canvas((1050-distance, 360), "center", v_anchor="center")
            if action == "rewind":
                start, end = end, start
            self.check()
            ok = self.port.swipe(*start, *end, 390 if paired else 320)
        else:
            point = view.point
            if view.page == "filter" and action in ("toggle", "apply"):
                roi = controls.CHECKBOX_ROI if action == "toggle" else controls.DONE_BUTTON_ROI
                x, y = _center(roi, view.offset)
                point = (x, y+control_delta(obs.frame, action))
            else:
                _check((view.page, action) in {("list", "filter"), ("home", "garage"), ("exit", "home")},
                       "unsafe_action")
            size = (36, 26) if action == "garage" else None
            _check(point and not button_risk(obs, point, compact_icon=True, size=size), "unsafe_control")
            self.check()
            ok = self.port.tap(*point)
        _check(ok is True, "input_unconfirmed")
        self.epoch = getattr(self.port, "action_epoch", None)
        self.wait(.045 if action == "scroll" else .28)

    def enter(self):
        _, view = self.pair()
        for _ in range(4):
            if view.page != "exit":
                break
            self.act(view, "home")
            _, view = self.pair()
        if view.page == "home":
            self.hint = view.hint
            if self.hint:
                self.memo.observe_garage_total_cars(self.hint)
            self.act(view, "garage")
            _, view = self.pair("list")
        _check(view.page in ("list", "filter"), "garage_unverified")
        return view

    def filtered(self, view, target, *, catalog=None):
        if view.page == "list":
            self.act(view, "filter")
            _, view = self.pair("filter")
        if view.owned != target:
            self.changed = True
            self.act(view, "toggle")
            _, view = self.pair("filter")
            _check(view.owned == target, "toggle_unconfirmed")
        self.act(view, "apply")
        pair = self.pair("list")
        # A checkmark before Apply cannot prove the list was actually filtered.
        self.act(pair[1], "filter")
        _, check = self.pair("filter")
        _check(check.owned == target, "filter_unconfirmed")
        self.act(check, "apply")
        if catalog is not None and target == "on":
            # Parse the first pair only after persistence was proven. Do that work
            # during the transition, before the next action frame starts ageing.
            self.collect(pair, catalog)
        return self.pair("list")

    def report(self):
        if self.progress:
            self.progress(len(self.seen), self.hint, self.complete)

    def collect(self, pair, catalog):
        a, b = [v.obs for v in pair]
        before = (self.last_proofs[1] if self.last_proofs and self.last_proofs[0] == a.seq
                  else _proofs(a, catalog, self.session))
        self.check()
        after = _proofs(b, catalog, self.session)
        self.last_proofs = b.seq, after
        for vid, (car, box) in after.items():
            if vid in self.seen or vid not in before or before[vid][0] != car:
                continue
            # Independent exact IDs, class, rank and stars must agree. A horizontal
            # shift can change x only, never the row or the card dimensions.
            old = before[vid][1]
            dx = old[0] - box[0]
            if (not -6 <= dx <= a.frame.shape[1] / 2 or abs(old[2]-box[2]-dx) > 6
                    or max(abs(old[i]-box[i]) for i in (1, 3)) > 6):
                continue
            self.check()
            frames = [f"{self.session}:{obs.seq}" for obs in (a, b)]
            self.memo.scan_update(self.session, len(self.seen)+1, self.hint, car=car, frames=frames)
            self.seen.add(vid)
            self.report()

    def _closing(self):
        return self.changed and self.until - time.monotonic() < self.reserve

    def survey(self, view, catalog):
        started = time.monotonic()
        pair = self.filtered(view, "on", catalog=catalog)
        self.filter_cost = time.monotonic() - started
        # Budget a symmetric toggle/reopen/close using actual device latency.
        self.reserve = max(_RESTORE_RESERVE, min(36., self.filter_cost * 1.25))
        for _ in range(12):
            if self._closing():
                return pair[1], False
            if all(v.origin for v in pair):
                break
            previous = pair[1]
            self.act(previous, "rewind")
            pair = self.pair("list")
            if all(stationary(previous.obs.frame, v.obs.frame) for v in pair):
                break  # Motionless is a reason to stop rewinding, not proof of origin.
        origin = all(v.origin for v in pair)
        end = _End()
        for step in range(200):
            terminal = end.update(pair, step > 0)
            self.collect(pair, catalog)
            self.check()
            if terminal or self._closing():
                break
            # Advance two columns only after independent agreement. Use a
            # smaller step if any readable card still lacks confirmation.
            pending = self.last_proofs[1].keys() - self.seen
            if pending and not pair[0].obs.complete and time.monotonic() - pair[1].obs.at < _SCROLL_MAX_AGE:
                # A crop can miss a character at a name boundary. Give a
                # full-frame-only ID one fresh chance before it scrolls away.
                # Stale action frames already force a full reread in act().
                fresh = self.capture()
                _check(_same_view(pair[1], fresh), "page_changed")
                pair = pair[1], fresh
                self.collect(pair, catalog)
                if self._closing():
                    break
                pending = self.last_proofs[1].keys() - self.seen
            paired = bool(self.last_proofs[1]) and not pending
            self.act(pair[1], "scroll", paired=(paired or not step) and not end.single_column)
            pair = self.scroll_pair()
        else:
            raise _Stop("page_limit")
        return pair[1], origin

    def restore(self, view=None):
        self.until += max(_RESTORE_GRACE, self.filter_cost * 1.25)
        self.check()
        if view is None:
            # pair() forces two fresh full-frame OCR reads, never the scroll crop or stale coordinates.
            _, view = self.pair("list", "filter")
        self.filtered(view, "off")
        self.changed = False

    def run(self):
        self.check()
        _ledger_clear(self.ledger)
        catalog = processing.effective_catalog(self.root)[0]["vehicles"]
        view = self.enter()
        self.memo.scan_update(self.session, 0, self.hint)
        try:
            view, origin = self.survey(view, catalog)
        except _Stop as exc:
            if self.changed and str(exc) in ("timeout", "page_limit", "unverified_page", "page_changed"):
                self.restore()
            raise
        if self.changed:
            self.restore(view)
        self.check()
        if origin and self.hint == len(self.seen) and self.hint:
            meta = self.memo.scan_update(self.session, len(self.seen), self.hint, complete=True)
            self.complete = meta["whole_inventory_complete"]
        self.report()
        return "complete" if self.complete else "partial"


def run_android_garage_scan(host_or_ctx, *, channel_package="", max_seconds=110.0,
                            on_progress=None, should_stop=None):
    """Return this pass's positive inventory count. No absence ever implies a locked vehicle."""
    if not _SCAN.acquire(blocking=False):
        return dict(status="busy", scanned_count=0, garage_total_hint=0, whole_inventory_complete=False)
    try:
        if not math.isfinite(max_seconds):
            raise ValueError("invalid scan deadline")
        scan = _Scan(host_or_ctx, channel_package, max_seconds, on_progress, should_stop)
        try:
            status = scan.run()
        except _Stop as exc:
            status = str(exc)
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            status = f"scan_error:{type(exc).__name__}"
        return dict(status=status, scanned_count=len(scan.seen), garage_total_hint=scan.hint,
                    whole_inventory_complete=scan.complete, filter_restore_pending=scan.changed)
    finally:
        _SCAN.release()
