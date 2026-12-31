"""Same-event car-picker column memory with adjacent-column check and full-scan fallback."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import time
from tempfile import NamedTemporaryFile
from typing import Sequence

from .policy import candidate_keys
from .types import CarCandidate, PolicyAction, ScanSummary


def _usable_count(fuel, tank):
    """A displayed overflow proves one use, never a projected reserve."""
    return 1 if fuel and tank and fuel > tank else fuel


@dataclass(frozen=True)
class ColumnBookmark:
    """Remembered garage landing spot for one car within a single event."""

    event_key: str
    car_keys: frozenset[str]
    swipes_from_origin: int
    col_x: int
    row_y: int
    col_width: int = 240
    survey_complete: bool = False
    candidate: CarCandidate | None = None


_MINUTES = dict(D=5, C=15, B=30, A=60, S=120)
_TANKS = dict(D=6, C=5, B=4, A=3, S=3)


class EventColumnMemory:
    """Store only hints. Project a fresh ranking on each visit, never a tap."""

    def __init__(self, path=None, *, data_root=None):
        if isinstance(data_root, (str, os.PathLike)):
            path = Path(data_root) / "config" / "column_bookmarks.json"
        self.path = Path(path) if path else None
        self.width, self.height = 1280, 720
        self.catalog, self.events = {}, {}
        self.last_event_key = None
        self.refresh()

    def refresh(self):
        if not self.path:
            return
        try:
            doc = json.loads(self.path.read_text("utf8"))
            if type(doc["version"]) is not int or doc["version"] != 1 or not isinstance(doc["events"], dict):
                raise ValueError
            events = dict(list(doc["events"].items())[-64:])
            migrated = False
            for key, rows in events.items():
                if key.startswith("classic:"):
                    if (not isinstance(rows["model"], str) or rows["league"] != key[8:]
                            or any(type(rows[k]) is not int for k in ("page", "rating"))):
                        raise ValueError
                    continue
                if not isinstance(rows, list):
                    raise ValueError
                for row in rows:
                    if "updated_at" not in row:
                        row["updated_at"] = time.time()
                        migrated = True
                    self._decode(key, row)
            self.events = events
            if migrated:
                self._persist()
        except FileNotFoundError:
            self.events = {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            self.path = None

    def _save(self, key, rows):
        self.events.pop(key, None)
        if rows:
            self.events[key] = rows
        while len(self.events) > 64:
            self.events.pop(next(iter(self.events)))
        self._persist()

    def _persist(self):
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = None
            try:
                with NamedTemporaryFile("w", dir=self.path.parent, suffix=".tmp", delete=False, encoding="utf8") as f:
                    tmp = Path(f.name)
                    json.dump(dict(version=1, events=self.events), f, ensure_ascii=False)
                os.replace(tmp, self.path)
            finally:
                if tmp:
                    tmp.unlink(missing_ok=True)
        except (OSError, ValueError, TypeError):
            self.path = None

    def viewport(self, frame, reader):
        self.height, self.width = frame.shape[:2]
        self.catalog = reader.catalog if isinstance(getattr(reader, "catalog", None), dict) else {}

    @staticmethod
    def _fuel(row):
        elapsed = max(0, time.time() - row["updated_at"])
        units = int(elapsed // (60 * _MINUTES.get(row["grade"], 120)))
        return min(row["fuel_capacity"], row["fuel_remaining"] + units)

    def next_ready_at(self, event_key, now=None) -> int | None:
        """Earliest projected fuel in this pool, never authority to select or refill."""
        from math import ceil
        now = time.time() if now is None else now
        rows = self.events.get(event_key)
        if not isinstance(rows, list):
            return None
        return min((int(now) if row["fuel_remaining"] else
                    max(int(now), ceil(row["updated_at"] + 60 * _MINUTES.get(row["grade"], 120)))
                    for row in rows if row["fuel_capacity"] > 0), default=None)

    def _decode(self, key, row):
        x, y, w = (row[k] for k in ("col_x_norm", "row_y_norm", "col_w_norm"))
        if (not (0 <= x <= 1 and 0 <= y <= 1 and 0 < w <= 1)
                or type(row["swipes_from_origin"]) is not int or row["swipes_from_origin"] < 0
                or type(row["survey_complete"]) is not bool or type(row["regulated"]) is not bool
                or any(row[k] is not None and not isinstance(row[k], str) for k in ("grade", "tier", "title", "vehicle_id"))
                or type(row["updated_at"]) not in (float, int) or not 0 <= row["updated_at"] < float("inf")
                or any(type(row[k]) is not int for k in ("fuel_capacity", "fuel_remaining"))
                or not 0 <= row["fuel_remaining"] <= row["fuel_capacity"]
                or any(row[k] is not None and type(row[k]) is not int
                       for k in ("score", "max_score", "stars", "max_stars"))):
            raise ValueError
        point, width = (round(x*self.width), round(y*self.height)), round(w*self.width)
        fuel = self._fuel(row)
        car = CarCandidate(row["vehicle_id"], row["title"], row["score"], row["max_score"], fuel,
                           row["fuel_capacity"], row["stars"], row["max_stars"], point, (0, 0, width, 0),
                           fuel > 0, False, tier=row["tier"], regulated=row["regulated"])
        keys = candidate_keys(car)
        if not keys or sorted(keys) != row["car_keys"]:
            raise ValueError
        return ColumnBookmark(key, keys, row["swipes_from_origin"], *point, width, row["survey_complete"], car)

    def _encode(self, key, car, offset, complete):
        grade = car.tier if car.tier in _MINUTES else self.catalog.get(car.vehicle_id, {}).get("class")
        fuel = _usable_count(car.fuel, car.capacity)
        updated = time.time()
        if car.fuel == 0:
            # Repeated empty scans must not postpone a predicted refill indefinitely.
            updated = next((r["updated_at"] for r in self.events.get(key, ())
                            if not self._fuel(r) and candidate_keys(car).intersection(r["car_keys"])), updated)
        return dict(car_keys=sorted(candidate_keys(car)), vehicle_id=car.vehicle_id, title=car.title,
                    score=car.score, max_score=car.max_score, stars=car.stars, max_stars=car.max_stars,
                    tier=car.tier, grade=grade, regulated=car.regulated, swipes_from_origin=max(0, int(offset)),
                    survey_complete=complete, col_x_norm=car.point[0]/self.width, row_y_norm=car.point[1]/self.height,
                    col_w_norm=car.box[2]/self.width, fuel_remaining=fuel, updated_at=updated,
                    fuel_capacity=max(fuel, car.capacity or _TANKS.get(grade, 3)))

    def offset(self, event_key, snap):
        if snap.at_left_edge:
            return 0
        hints = (self._decode(event_key, r) for r in self.events.get(event_key, ()))
        offsets = {b.swipes_from_origin for b in hints if any(
            b.car_keys & candidate_keys(c) and abs(c.point[0]-b.col_x) <= 14 and abs(c.point[1]-b.row_y) <= 14
            for c in snap.candidates_seen)}
        return offsets.pop() if len(offsets) == 1 else None

    def get(self, event_key):
        rows = self.events.get(event_key, ())
        row = next((r for r in rows if self._fuel(r)), rows[0] if rows else None)
        return self._decode(event_key, row) if row else None

    def tracked_keys(self, key, ledger=None):
        """A dated observation supersedes the host's permanent drained flag."""
        self.last_event_key = key
        self.reconcile_trial(ledger)
        return {k for row in self.events.get(key, ()) for k in row["car_keys"]}

    def target(self, event_key, policy, skipped):
        self.last_event_key = event_key
        excluded = set(getattr(policy, "drained_ids", ())) | skipped
        rows = [self._decode(event_key, r) for r in self.events.get(event_key, ())]
        pool = [b.candidate for b in rows if not excluded.intersection(b.car_keys) and policy.is_eligible(b.candidate)]
        if pool:
            action, best, _ = policy.decide(pool, ScanSummary(0, True, True, True, 0, candidates_seen=tuple(pool)))
            if action is PolicyAction.PICK:
                return next((b for b in rows if b.candidate is best), None)
        return None

    def save_survey(self, event_key, policy, selected, offset, summary, positions):
        self.last_event_key = event_key
        complete = summary.swept_to_end and not summary.uncertain_count
        selected_keys = candidate_keys(selected) if selected else frozenset()
        pool = [c for c in summary.candidates_seen if candidate_keys(c) in positions
                and not candidate_keys(c) & selected_keys
                and (policy.is_eligible(c) or c.fuel == 0 and c.reason in ("empty", "no_fuel"))]
        rows = [self._encode(event_key, selected, offset, complete)] if selected_keys else []
        while pool:
            _, best, _ = policy.decide(pool, ScanSummary(0, True, True, True, 0, candidates_seen=tuple(pool)))
            car = best or pool[0]
            rows.append(self._encode(event_key, car, positions[candidate_keys(car)], complete))
            pool.remove(car)
        if not complete:
            known = {k for r in rows for k in r["car_keys"]}
            rows.extend(r for r in self.events.get(event_key, ()) if not known.intersection(r["car_keys"]))
        self._save(event_key, rows)

    def remember(self, event_key, candidate, swipes_from_origin, *, survey_complete=False):
        if not event_key or not candidate or not (keys := candidate_keys(candidate)):
            return
        row = self._encode(event_key, candidate, swipes_from_origin, survey_complete)
        rows = self.events.get(event_key, [])
        for i, prior in enumerate(rows):
            if keys.intersection(prior["car_keys"]):
                rows[i] = row
                break
        else:
            rows.insert(0, row)
        self._save(event_key, rows)

    def cooling(self, key):
        return tuple(k for row in self.events.get(key, ()) if not self._fuel(row) for k in row["car_keys"])

    def observe(self, key, cars):
        self.last_event_key = key
        changed = False
        for car in cars:
            if car.uncertain or type(car.fuel) is not int or car.reason == "locked_or_upgrade":
                continue
            keys = candidate_keys(car)
            fuel = _usable_count(car.fuel, car.capacity)
            for row in self.events.get(key, ()):
                if (not keys.isdisjoint(row["car_keys"]) and
                        (self._fuel(row) != fuel or car.capacity and car.capacity != row["fuel_capacity"])):
                    row.update(fuel_remaining=fuel, fuel_capacity=car.capacity or max(fuel, row["fuel_capacity"]),
                               updated_at=time.time())
                    changed = True
        if changed:
            self._save(key, self.events[key])
        return changed

    def consume(self, keys, fuel, tank=None, at=None):
        if type(fuel) is not int or fuel < 1:
            return
        self.refresh()
        changed = None
        for key, rows in self.events.items():
            if key.startswith("classic:"):
                continue
            for r in rows:
                if keys.intersection(r["car_keys"]) and (not at or r["updated_at"] <= at):
                    count = _usable_count(fuel, tank)
                    r.update(fuel_remaining=count-1, fuel_capacity=tank or max(count, r["fuel_capacity"]),
                             updated_at=at or time.time())
                    changed = key
                    break
        if changed:
            self._save(changed, self.events[changed])

    def invalidate(self, scope_key):
        """Drop exactly one scope, preserving updates made by other event hosts."""
        self.refresh()
        if scope_key in self.events:
            self._save(scope_key, [])

    def invalidate_car(self, car_keys, *, event_key=None):
        for key in [event_key] if event_key else list(self.events):
            if not key.startswith("classic:"):
                self._save(key, [r for r in self.events.get(key, ()) if set(car_keys).isdisjoint(r["car_keys"])])

    def trial_pending(self, key, ledger, session, car, candidate):
        rows = self.events.get(key)
        if rows and isinstance(ledger.entries, dict) and isinstance(session, str):
            rows[0]["pending"] = [max(ledger.entries, default=0)+1, session, car, sorted(candidate_keys(candidate))]
            self._save(key, rows)

    def reconcile_trial(self, ledger):
        from ..ledger import BOOKED
        self.refresh()
        if not ledger:
            return
        for key, rows in list(self.events.items()):
            if not key.startswith("series.trial:") or not rows:
                continue
            pending = rows[0].get("pending")
            if not isinstance(pending, list) or len(pending) != 4 or type(pending[0]) is not int:
                continue
            number, session, car, keys = pending
            if not any(r["car_keys"] == keys for r in rows):
                continue
            entry = ledger.entries.get(number)
            if (entry and entry.phase == BOOKED and entry.job == "series.trial"
                    and entry.facts.get("session") == session and isinstance(car, (tuple, list)) and len(car) == 4
                    and json.dumps(entry.facts.get("car")) == json.dumps(car)):
                del rows[0]["pending"]
                self._save(key, rows)
                self.consume(set(keys), car[3], car[2], getattr(entry, "opened", None))

    def classic(self, league, selected=None):
        key = "classic:" + league
        if selected is None:
            return self.events.get(key)
        perf, page = selected.get("performance") or {}, selected.get("page")
        if (selected.get("status") == "selected_ready" and selected.get("owned_anchor")
                and selected["league"] == league and type(page) is int and page > 0
                and perf.get("model") and type(perf.get("rating")) is int
                and not selected["card"].get("is_event_free_try") and (selected["detail"].get("fuel_cur") or 0) > 0):
            self.refresh()
            self._save(key, dict(league=league, page=page, model=perf["model"], rating=perf["rating"]))
        return selected


def fuel_ready_at(memory, mode_key, data_root):
    """Use the last pool actually inspected, not other leagues or daily rotations."""
    if not isinstance(memory, EventColumnMemory):
        memory = EventColumnMemory(data_root=data_root)
    key = memory.last_event_key or mode_key
    now = int(time.time())
    ready = memory.next_ready_at(key, now)
    return ready if ready is not None else now + 300


def probe_classic_detail(frame, rows, detail, rating, *, capture, read, sleep, stopping):
    """Confirm a fuelled, non-purchasable detail with a missing Start on three samples."""
    from ...common_popups import classify_common_popup, is_modal_top_bar_dimmed
    from ...mp_card_screen import is_blueprint_modal_open
    from ...mp_classic_screen import read_mp_detail_status, selected_league
    from ...mp_detail_match import detail_identity
    from ...popup_recognition import PopupObservation
    from ...screen_evidence import back_arrow_point, merged
    from ...screen_risk import risk_words, vehicle_risk_rows
    from ..classic_detail_reader import is_play_button_pulsing

    fuel = detail.fuel_cur
    for attempt in range(3):
        if attempt:
            sleep(.28)
            if stopping():
                return False, frame, rows, detail
            frame = capture()
            rows = read(frame)
            detail = read_mp_detail_status(frame, rows, require_verified_fuel=True)
        if (stopping() or detail.playable or detail.play_button_lit or detail.touchdrive_on is None
                or type(fuel) is not int or fuel <= 0 or detail.fuel_cur != fuel
                or detail.blocked_reason not in (None, "car_unavailable_in_league", "forbidden_button:段位不可用")
                or (detail.blocked_by_star_up_or_unlock and not detail.blocked_reason)
                or detail.play_button_text not in (None, "", "段位不可用")
                or selected_league(frame) is not None or is_modal_top_bar_dimmed(frame)
                or is_blueprint_modal_open(frame) or is_play_button_pulsing(frame, detail)
                or not back_arrow_point(frame) or classify_common_popup(rows, frame=frame, allow_settlement=True)):
            return False, frame, rows, detail
        panel = PopupObservation(frame, rows)
        text = merged(rows)
        if (panel.purchase_visual or panel.close_evidence.candidate or risk_words(vehicle_risk_rows(rows, frame))
                or any(token in text for token in ("购买", "解锁", "升星", "缺少图纸", "缺少钥匙", "补油", "充值",
                                                  "UNLOCK", "BUY", "REFILL", "STARUP", "¥", "$"))
                or (detail.blocked_reason == "car_unavailable_in_league" and "段位不可用" not in text)
                or detail_identity(rows, frame=frame)[1] not in (None, rating)):
            return False, frame, rows, detail
    return True, frame, rows, detail


def seek_bookmark(memory, scroller, seen, bm, probe, limit):
    """Probe one saved offset and at most one adjacent viewport before a full survey."""
    from .scroll_driver import GarageScrollDriver
    from .types import SwipeOpenedDetail

    match, zone, snap, bm = probe(seen, bm, 0)
    landed_swipes = bm.swipes_from_origin if match and not snap.at_left_edge else 0
    offset = memory.offset(bm.event_key, snap)
    if not match and bm.swipes_from_origin <= limit:
        initial = seen
        if offset is None:
            origin = scroller.ensure_origin(arrival=seen)
            if isinstance(origin, SwipeOpenedDetail):
                return origin
            seen, _ = origin
            offset = 0
        landed_swipes, delta = offset, bm.swipes_from_origin - offset
        if delta:
            direction = "next" if delta > 0 else "prev"
            if abs(delta) > 1 and isinstance(scroller, GarageScrollDriver):
                planner = scroller.swipe_planner
                try:
                    scroller.swipe_planner = jump_plan(abs(delta), planner)
                    step = scroller.step(direction, before=seen)
                finally:
                    scroller.swipe_planner = planner
            else:
                step = scroller.step(direction, before=seen)
            if isinstance(step, SwipeOpenedDetail):
                return step
            seen = scroller.last_settled or scroller.wait_settled_garage()
            if step[0]:
                landed_swipes += delta
        if seen is not initial:
            match, zone, snap, bm = probe(seen, bm, landed_swipes)
        if not match and not any(bm.car_keys & candidate_keys(c) for c in snap.candidates_seen):
            direction = "next" if bm.col_x >= seen.obs.frame.shape[1] // 2 else "prev"
            if (direction == "prev" and landed_swipes or direction == "next" and landed_swipes < limit):
                step = scroller.step(direction, before=seen)
                if isinstance(step, SwipeOpenedDetail):
                    return step
                if step[0]:
                    seen = scroller.last_settled or scroller.wait_settled_garage()
                    landed_swipes += 1 if direction == "next" else -1
                    match, zone, snap, bm = probe(seen, bm, landed_swipes, allow_adjacent_viewport=True)
    return seen, match, zone, snap, bm, landed_swipes


def jump_plan(pages, planner):
    """Plan one long flick in the normal garage lane. The driver still validates and settles it."""
    def plan(frame, direction, wide):
        from ...viewport import layout_of_frame
        from ..canvas_gestures import garage_gutter
        layout = layout_of_frame(frame)
        if planner:
            (_, y), _, _ = planner(frame, direction, wide)
        else:
            from ...vehicle_screen import detect_cards
            y = garage_gutter(layout, detect_cards(frame))
        margin = round(layout.active_width * .09)
        left = layout.active_left + layout.safe_inset_left + margin
        right = layout.active_right - layout.safe_inset_right - margin
        a, b = (right, left) if direction == "next" else (left, right)
        return (a, y), (b, y), max(200, round(420 / pages ** .6))
    return plan


def match_in_columns(
    visible: Sequence[CarCandidate],
    bookmark: ColumnBookmark,
    *,
    allow_adjacent_viewport: bool = False,
) -> tuple[CarCandidate | None, str]:
    """Match remembered car in this column first, then adjacent ±1 column (or adjacent viewport).

    Returns ``(candidate, zone)`` where ``zone`` is ``"same_col"``, ``"adjacent_col"``,
    ``"adjacent_viewport"``, or ``""`` when no verified match is present.
    """
    col_tol = round(bookmark.col_width * 0.65)
    adj_tol = round(bookmark.col_width * 1.65)
    matches: list[tuple[int, int, CarCandidate, str]] = []
    for cand in visible:
        if cand.uncertain or not bookmark.car_keys.intersection(candidate_keys(cand)):
            continue
        if bookmark.candidate and bookmark.candidate.tier != cand.tier:
            continue
        dx = abs(int(cand.point[0]) - bookmark.col_x)
        dy = abs(int(cand.point[1]) - bookmark.row_y)
        if dx <= col_tol:
            matches.append((0, dx + dy // 4, cand, "same_col"))
        elif dx <= adj_tol:
            matches.append((1, dx + dy // 4, cand, "adjacent_col"))
        elif allow_adjacent_viewport:
            matches.append((2, dx + dy // 4, cand, "adjacent_viewport"))
    if not matches:
        return None, ""
    matches.sort(key=lambda item: (item[0], item[1]))
    _, _, best, zone = matches[0]
    return best, zone


__all__ = ["ColumnBookmark", "EventColumnMemory", "match_in_columns"]


class MpColumnMemory:
    '''Relative, per-pool columns only. No coordinates or fuel are persisted.'''

    def __init__(self, data_root, total=None):
        directory = Path(data_root) / "state" if isinstance(data_root, (str, os.PathLike)) else None
        self.path = directory / "mp_column_memory.json" if directory else None
        self.pools, self.current, self.dirty = {}, {}, False
        self.total = total
        if not self.path:
            return
        if total is None:
            try:
                profile = json.loads((directory / "account_memo.json").read_text("utf-8-sig"))
                self.total = profile["garage_anchor"]["total_cars"]
            except (OSError, ValueError, TypeError, KeyError):
                pass
        try:
            doc = json.loads(self.path.read_text("utf-8-sig"))
            if doc["version"] != 1 or self.total != doc["total"]:
                self.dirty = True
                return
            self.pools = {pool: {k: r for k, r in rows.items() if type(r["col"]) is int
                                and abs(r["col"]) < 400 and type(r["score"]) is int and type(r["main"]) is bool}
                          for pool, rows in doc["pools"].items()}
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            self.pools = {}

    def observe(self, pool, cards, *, origin=None, shift=None):
        '''Align by measured slot or common identity. Do not join disconnected views by guesswork.'''
        from .priority_selector import vehicle_info
        cards = [c for c in cards if not c.uncertain and (c.vehicle_id or c.title)]
        if not cards:
            self.current.pop(pool, None)
            return
        xs = []
        for x in sorted({c.box[0] for c in cards}):
            if not xs or x-xs[-1] > 16:
                xs.append(x)
        rows = self.pools.setdefault(pool, {})
        local = {}
        for c in cards:
            key = c.vehicle_id or vehicle_info(c.title).get("id") or c.title
            local[key] = (next(i for i, x in enumerate(xs) if abs(x-c.box[0]) <= 16), c)
        bases = {(c.slot-1)//2 - i for i, c in local.values() if c.slot and pool.startswith("classic:")}
        if origin is not None:
            bases.add(origin)
        overlaps = {rows[k]["col"] - i for k, (i, _) in local.items() if k in rows}
        if len(bases) > 1 or len(overlaps) > 1 or bases and overlaps and bases != overlaps:
            rows.clear()
            overlaps.clear()
            self.dirty = True
        if len(bases) > 1:
            self.current.pop(pool, None)
            return
        if bases or overlaps:
            base = next(iter(bases or overlaps))
        elif shift is not None and pool in self.current:
            base = self.current[pool] + shift
        elif not rows:
            base = 0
        else:
            self.current.pop(pool, None)
            return
        self.current[pool] = base
        for key, (i, c) in local.items():
            row = dict(col=base+i, score=c.score or 0,
                       main=bool(c.max_score and c.score and 9*c.max_score < 10*c.score <= 10*c.max_score))
            if row != rows.get(key):
                rows[key] = row
                self.dirty = True

    def distance(self, pool, rule, skipped):
        from .priority_selector import is_blacklisted, match_priority_rank
        if pool not in self.current:
            return None
        targets = []
        for key, row in self.pools.get(pool, {}).items():
            if key in skipped or is_blacklisted(key, rule):
                continue
            rank = match_priority_rank(key, rule)
            if rank is not None or (not rule.ordered and row["main"]):
                targets.append((rank or 0, -row["score"], row["col"]))
        if targets:
            return min(targets)[2] - self.current[pool]

    def flush(self):
        if not self.path or not self.dirty:
            return
        tmp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile("w", dir=self.path.parent, delete=False, encoding="utf8") as f:
                tmp = Path(f.name)
                json.dump(dict(version=1, total=self.total, pools=self.pools), f, ensure_ascii=False)
            os.replace(tmp, self.path)
            self.dirty = False
        except OSError:
            if tmp:
                tmp.unlink(missing_ok=True)
