"""Account-local MP evidence. The optional engine store is resolved at use time."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from copy import copy
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import logging
import os

from .priority_selector import LEAGUES, exact_vehicle, vehicle_info, PriorityRule
from .types import CarCandidate

FAST_LOG = "[记忆加速] 当前段位今日已确认无90%主力车，直入低车库极速选车"


def _epoch():
    now = datetime.now(timezone(timedelta(hours=8)))
    return (now - timedelta(hours=8)).date(), (now - timedelta(days=3, hours=15, minutes=30)).isocalendar()[:2]


class MemoryStore:
    def __init__(self):
        self.leagues = {}
        self.owned_vehicles = {}
        self.pass_profile = {}

    def get_mp_league_has_90pct(self, league):
        flag, epoch = self.leagues.get(LEAGUES.get(league, league), (None, None))
        return flag if epoch == _epoch() else None

    def record_mp_league_sweep(self, league, swept, owned_above_90pct):
        if swept or owned_above_90pct:
            self.leagues[LEAGUES.get(league, league)] = (owned_above_90pct > 0, _epoch())

    def record_owned_vehicle(self, vehicle_id="", title="", car_class="", stars=None, rank=None, max_fuel_seen=None):
        row = self.owned_vehicles.setdefault(vehicle_id or title, {})
        row.update(vehicle_id=vehicle_id, title=title, car_class=car_class)
        for key, value in (("stars", stars), ("rank", rank), ("max_fuel_seen", max_fuel_seen)):
            if value:
                row[key] = max(value, row.get(key, 0))

    def mark_pass_active(self, evidence="pass_free_refill"):
        self.pass_profile = dict(status="active", evidence=evidence)

    def mark_pass_inactive_today(self, evidence="buy_pass_gate"):
        self.pass_profile = dict(status="inactive_today", evidence=evidence, epoch=_epoch())


@lru_cache(maxsize=8)
def _local(directory):
    return MemoryStore()


def memo_store():
    try:
        from ma9_agent.engine.account_memo import get_account_memo_store
    except ModuleNotFoundError as exc:
        if exc.name != "ma9_agent.engine.account_memo":
            raise
        return _local(os.getenv("MA9_DATA_DIR"))
    return get_account_memo_store()


def _call(method, *args, **kwargs):
    active = current_pick.get()
    if active and method != "get_mp_league_has_90pct":
        active.changes[method] = (args, kwargs)
        return
    try:
        return getattr(memo_store(), method)(*args, **kwargs)
    except (OSError, ValueError):
        logging.getLogger(__name__).warning("本轮车库记忆读写失败，保留现场选车校验", exc_info=True)


def pass_evidence(active, evidence="pass_free_refill"):
    _call("mark_pass_active" if active else "mark_pass_inactive_today", evidence)


def trial_pass_exit(policy, candidate, seen):
    if (candidate.regulated and seen.complete and seen.read
            and not seen.obs.ocr_reused and seen.obs.reused_from is None and not seen.read.provisional):
        exit_key = policy.pass_exit(seen.page, seen.obs.text, seen.read.controls)
        if exit_key and "通行证" in seen.obs.text:
            pass_evidence(False, "buy_pass_gate")
        return exit_key


def record_owned(card, root=None):
    if (card.uncertain or card.regulated or not (card.title or card.vehicle_id)
            or card.reason not in ("ready", "no_fuel", "") or type(card.fuel) is not int
            or not (card.playable and card.fuel > 0 or card.fuel == 0 and card.reason == "no_fuel")):
        return
    model = exact_vehicle(card.vehicle_id, root) or exact_vehicle(card.title, root)
    if not model:
        return
    capacity = card.capacity
    if type(capacity) is not int or not 0 <= card.fuel <= capacity <= 15:
        capacity = None
    if active := current_pick.get():
        active.add(model, card, capacity)
        return
    if capacity and capacity >= 7:
        pass_evidence(True, "fuel_ge_7")
    _call("record_owned_vehicle", vehicle_id=model.get("id") or card.vehicle_id or "",
          title=model.get("title") or card.title or "", car_class=model.get("class", ""),
          stars=card.stars or None, rank=card.score, max_fuel_seen=capacity)


class LeagueMemo:
    """Accumulate positive evidence monotonically. Only a verified full pool can prove zero."""
    def __init__(self, league, root=None):
        self.league, self.root = LEAGUES.get(league, league), root
        self.has_90pct = _call("get_mp_league_has_90pct", self.league)
        self.strong = set()
        self.epoch = _epoch()

    def observe(self, cards, *, swept=False):
        before = len(self.strong)
        for c in cards:
            if c.uncertain or c.regulated or c.reason not in ("ready", "no_fuel"):
                continue
            record_owned(c, self.root)
            if c.score and c.max_score and 9 * c.max_score < 10 * c.score <= 10 * c.max_score:
                self.strong.add(c.vehicle_id or c.title)
        if len(self.strong) > before or (swept and self.has_90pct is None and self.epoch == _epoch()):
            self.has_90pct = bool(self.strong)
            _call("record_mp_league_sweep", self.league, swept=True, owned_above_90pct=len(self.strong))

    def selected(self, selection):
        raw = selection.facts.get("raw") or {}
        card, perf = raw.get("card") or {}, raw.get("performance") or {}
        if card.get("is_event_free_try") or not perf.get("model") or not selection.car:
            return
        self.observe([CarCandidate(card.get("vehicle_id"), perf["model"], perf.get("rating"), perf.get("max_rank"),
                                   selection.car.fuel, selection.car.tank, card.get("stars_lit"), None,
                                   (0, 0), (0, 0, 0, 0), True, False, "ready")])


def _classic_cards(host, nav, tier, scan, *, offset=None):
    """Bind observations to the owned filter, the active league and a complete card body."""
    from ...mp_card_screen import recheck_gold_card_rating
    from ...mp_event_selection import card_warning
    from ...mp_slot_screen import FIRST, PITCH, league_markers, scan_classic_viewport, _gutter
    from ...screen_evidence import Evidence
    from ...mp_detail_match import performance_gate

    evidence = Evidence.for_frame(nav.rows, nav.frame)

    view = scan_classic_viewport(nav.frame, ocr_words=nav.rows)
    markers = league_markers(nav.frame, nav.rows)
    left = max((x for t, x in markers if t == tier), default=0)
    right = min([x for t, x in markers if t > tier] +
                [x for x in view["dividers"] if x >= max(360, left+90) and _gutter(nav.frame, x)], default=nav.frame.shape[1])
    observations = {}
    if active := current_pick.get():
        from .mp_fastnav import observe_legacy
        observe_legacy(nav.frame, view["cards"], tier, scan, active.session_skip_set, track=False, rows=nav.rows)
    for card in view["cards"]:
        x, y, w, h = card.box
        if not card.fully_visible or x < left or x+w > right:
            continue
        slot = None
        if offset is not None:
            distance = x + offset - FIRST
            col = round(distance / PITCH)
            if col < 0 or abs(distance - col * PITCH) > 7:
                continue
            slot = 2 * col + card.row + 1
        if card.is_event_free_try or card_warning(nav.frame, x, y):
            continue
        card = recheck_gold_card_rating(nav.frame, card, scan.catalog,
                                         lambda frame, roi, model: host.read_line(frame, roi, model=model))
        info = scan.performance(card)
        if info["reason"] == "unknown_max_rank":
            row = exact_vehicle(card.vehicle_title, host.root)
            if row:
                info = performance_gate(scan.catalog, row["title"], card.rating)
        if (info.get("list_glyph_hint") or info["reason"] not in (None, "below_rank_floor") or not scan.plausible(info)
                or card.fuel_status not in ("HAS_OIL", "NO_OIL")):
            continue
        model = info["model"]
        ready = card.fuel_status == "HAS_OIL"
        # A coloured pill alone is binary evidence. A verified fraction also supplies capacity.
        locked, fuel, tank = classic_tile_evidence(evidence, card)
        if locked or bool(fuel) != ready:
            continue
        candidate = CarCandidate(vehicle_info(model, host.root).get("id"), model, card.rating, info["max_rank"],
                                 fuel, tank, card.stars_lit or None, card.stars_total or None,
                                 card.safe_target, card.box, ready, False, "ready" if ready else "no_fuel",
                                 slot=slot, tier=tier.label)
        observations[candidate] = card
    if active := current_pick.get():
        active.classic(tier.label, observations)
    return observations


def league_pages(host, nav, tier, scan):
    """Yield measured, overlapping columns. A limit, lost tab or missing cell is never an end proof."""
    from ...models import League
    from ...mp_slot_screen import FIRST, PITCH, last_column, measured_columns
    from ...mp_slot_search import SlotBlocked

    if active := current_pick.get():
        from .mp_fastnav import probe_classic
        for page in probe_classic(active, host, nav, tier, scan):
            yield page, False
    offset = FIRST - nav.anchor(tier)
    covered = set()
    columns = None
    stalled = 0
    for step in range(nav.page_limit * 2 + 1):
        columns = columns or measured_columns(nav.frame, nav.rows, tier, offset)
        page = _classic_cards(host, nav, tier, scan, offset=offset)
        covered.update(c.slot for c in page)
        if tier == League.LEGEND and stalled >= 2 and covered:
            columns = (max(covered) + 1) // 2
            # Require a visible empty right margin. Repeated failed drags alone prove nothing.
            margin = nav.frame.shape[1] - (FIRST + columns * PITCH - offset)
            if not 25 <= margin <= 220 or any(c.box[0] > FIRST + columns * PITCH - offset - 20
                                              for c in nav.view["cards"]):
                columns = None
        end = columns and last_column(nav.frame, nav.view, offset, columns)
        complete = bool(end and covered == set(range(1, end + 1)))
        yield page, complete
        if complete:
            return
        if end or stalled >= 2 or step == nav.page_limit * 2:
            break
        delta, tab = nav.drag(False, False, tier)
        if tab != tier:
            break
        stalled = 0 if delta else stalled + 1
        offset += delta or 0
    raise SlotBlocked("mp_sweep_incomplete")


current_pick = ContextVar("mp_pick", default=None)


class MpPick:
    def __init__(self, data_root, league="", rule=None):
        from .column_memory import MpColumnMemory
        self.columns = MpColumnMemory(data_root or os.getenv("MA9_DATA_DIR"))
        self.league, self.rule = league, rule if rule is not None else PriorityRule()
        self.owned, self.changes = {}, {}
        self.session_skip_set, self.locked = set(), set()
        self.jumped = set()

    def add(self, model, card, tank):
        vid = model["id"]
        row = self.owned.setdefault(vid, dict(vehicle_id=vid, title=model["title"], car_class=model["class"]))
        for key, value in (("stars", card.stars), ("rank", card.score), ("max_fuel_seen", tank)):
            if type(value) is int and value > row.get(key, 0):
                row[key] = value
        if tank and tank >= 7:
            pass_evidence(True, "fuel_ge_7")

    def classic(self, league, page, shift=None):
        from dataclasses import replace
        from .mp_fastnav import car_key
        self.columns.observe("classic:" + league, page, shift=shift)
        for c, raw in list(page.items()):
            key = car_key(c)
            if key in self.locked:
                del page[c]
                continue
            if c.reason == "no_fuel":
                self.session_skip_set.add(key)
            elif key in self.session_skip_set:
                del page[c]
                page[replace(c, playable=False, fuel=0, reason="no_fuel")] = raw
            record_owned(c, self.rule.root)


def record_owned_vehicles_batch(vehicles, *, store=None, changes=None):
    '''Merge the round in a single account transaction, including league and pass evidence.'''
    changes = changes or {}
    rows = {r["vehicle_id"]: r for r in vehicles if r.get("vehicle_id")}
    if not rows and not changes:
        return
    store = store if store is not None else memo_store()
    transaction = getattr(type(store), "_transaction", None)
    # Reuse the engine's validation, enrichment and period stamps without nested file writes.
    with (store._transaction(None) if transaction else nullcontext()) as snapshot:
        dest = store
        if transaction:
            dest = copy(store)
            dest._transaction = lambda now: nullcontext(snapshot)
        for row in rows.values():
            dest.record_owned_vehicle(**row)
        for method, (args, kwargs) in changes.items():
            getattr(dest, method)(*args, **kwargs)


@contextmanager
def pick_session(data_root=None, league="", rule=None):
    if active := current_pick.get():
        yield active
        return
    active = MpPick(data_root, league, rule)
    token = current_pick.set(active)
    try:
        yield active
    finally:
        current_pick.reset(token)
        try:
            record_owned_vehicles_batch(active.owned.values(), changes=active.changes)
            active.columns.flush()
        except (OSError, ValueError):
            logging.getLogger(__name__).warning("选车记忆暂未保存", exc_info=True)


def classic_session(select):
    '''Direct legacy clients have the same write boundary as a chart-driven selection.'''
    from functools import wraps

    @wraps(select)
    def wrapped(context, player_league, **kwargs):
        source = getattr(kwargs.get("capture_fn"), "__self__", context)
        with pick_session(getattr(source, "data_root", None), player_league.label):
            return select(context, player_league, **kwargs)
    return wrapped


def trial_session(select):
    from functools import wraps
    from .policy import TrialCarPolicy

    @wraps(select)
    def wrapped(picker, run=None, *, arrival=None):
        if not isinstance(picker.policy, TrialCarPolicy) or current_pick.get():
            return select(picker, run, arrival=arrival)
        source = getattr(picker.tap_fn, "__self__", None)
        with pick_session(getattr(source, "data_root", None), picker.policy.player_league, picker.policy.rule):
            return select(picker, run, arrival=arrival)
    return wrapped


def classic_tile_evidence(evidence, card):
    from ...vehicle_screen import card_region, fuel_fraction
    from .card_reader import _blueprints, _BLOCKED
    box = card.box
    labels = "".join(w.text for w in evidence.region(card_region(box, 0, 0, 454, 227), .85))
    labels = labels.upper().replace("已解锁", "").replace("UNLOCKED", "")
    locked = bool(_BLOCKED.search(labels) or _blueprints(evidence, box)
                  or any(s in labels for s in ("LOCKED", "UNLOCK", "BLUEPRINT")))
    fractions = {pair for word in evidence.region(card_region(box, 6, 177, 97, 224), .90)
                 if (pair := fuel_fraction(word.text))}
    ready = card.fuel_status == "HAS_OIL"
    fuel, tank = fractions.pop() if len(fractions) == 1 else (int(ready), None)
    return locked, fuel, tank
