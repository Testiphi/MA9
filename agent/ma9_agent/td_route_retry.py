"""Optional TouchDrive route retry, limited to an unambiguous binary choice.

Call once per observed tick after the ordinary controller, before applying its
command. Acknowledge an ordinary swipe only AFTER successful application. Clear
state on a lost HUD / stopped race. The caller owns the original command.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import isfinite
from typing import NamedTuple

SWIPES = ('swipe_left', 'swipe_right')
CONFIG_NODE = '通用_配置_路线补划'


def route_retry_enabled(context, override: bool | None = None) -> bool:
    """Default on for missing settings. Explicit False wins over the task default."""
    if override is not None:
        return override is True
    get_node = getattr(context, 'get_node_data', None)
    if get_node is None:
        return True
    try:
        data = get_node(CONFIG_NODE)
    except Exception:
        # A failed read could mask an explicit opt-out.
        return False
    if data is None:
        return True
    attach = data.get('attach', {}) if isinstance(data, dict) else None
    return isinstance(attach, dict) and attach.get('enable_route_retry', True) is True


class Menu(NamedTuple):
    slot: int
    features: tuple


def _get(item, field):
    return item.get(field) if isinstance(item, dict) else getattr(item, field, None)


def read_pair(icons, selected) -> Menu | None:
    """None = not a trusted binary menu. A two-of-three detection is not binary."""
    if (type(selected) is not int or selected not in (0, 1) or not icons or len(icons) != 2 or
            tuple(_get(ic, 'cx') for ic in icons) != (601, 678)):
        return None
    features = []
    for i, ic in enumerate(icons):
        yes = i == selected
        blue = _get(ic, 'blue_score')
        ring = _get(ic, 'ring_score')
        if (_get(ic, 'cy') != 127 or _get(ic, 'selected') != yes or
                _get(ic, 'slot_idx') != i or type(blue) not in (float, int) or
                type(ring) not in (float, int) or not 0 <= blue <= 1 or not 0 <= ring <= 1):
            return None
        if (yes and (blue < .55 or ring < .24)) or (not yes and (blue > .15 or ring < .80)):
            return None
        s = _get(ic, 'glyph_stats')
        if not isinstance(s, dict):
            return None
        shape = tuple(s.get(k) for k in ('w', 'h', 'diag_corr', 'center_fill', 'n_px'))
        if not all(type(a) in (float, int) and isfinite(a) for a in shape) or min(shape[:2]) < 6 or shape[-1] < 65:
            return None
        features.append(shape)
    return Menu(selected, tuple(features))


def same_menu(a: Menu | None, b: Menu | None) -> bool:
    # Compare glyphs only at the same selection scale. Raw "unknown" classes
    # are not an identity and class labels can change while an icon grows.
    if not a or not b or a.slot != b.slot:
        return False
    for x, y in zip(a.features, b.features):
        if (abs(x[0] - y[0]) > 3 or abs(x[1] - y[1]) > 3 or
                abs(x[2] - y[2]) > .13 or abs(x[3] - y[3]) > .12 or
                abs(x[4] - y[4]) > max(x[4], y[4]) * .22):
            return False
    return True


@dataclass(frozen=True, slots=True)
class Frame:
    tick: int
    now: int                 # monotonic milliseconds, just before applying command
    p: int | None
    fresh: bool              # accepted on this tick, HUD alive, no takeover/stall
    idle: bool               # brake and nitro are free, including pending sequences
    count: int
    pair: Menu | None
    route: str = 'none'
    aid: str | None = None   # single ordinary strategy action, otherwise None
    captured: int | None = None  # start of this frame, on the same monotonic clock


@dataclass(frozen=True, slots=True)
class Proposal:
    aid: str
    direction: str
    cause: str
    age_ms: int
    first_seen_ms: int
    frames: int


@dataclass(slots=True)
class Pending:
    first: Frame
    end: int
    branch: str
    reference: Menu | None
    acknowledged: bool = False
    seen: int | None = None
    n: int = 0
    first_capture: int | None = None


class RetryGuard:
    """One ordinary single-step swipe may receive at most one correction.

    Call before_apply and applied in order. No event number, vehicle, result,
    post-run label, or external model enters a decision.
    """
    @classmethod
    def for_controller(cls, controller, manual_replay=None) -> RetryGuard | None:
        if controller.doc is None or manual_replay is not None or controller.wait_for_icons:
            return None
        guard = cls(controller.actions, reserved=controller._targets)
        return guard if guard.ordinary else None

    def __init__(self, actions, *, reserved=(), wait_for_icons=False):
        self.actions = tuple(actions)
        ids = [a.get('id') for a in self.actions]
        self.ordinary = {
            a['id']: a for i, a in enumerate(self.actions)
            if not wait_for_icons and i not in reserved and a.get('id')
            and a['id'] not in ('target_left_fork', 'industrial_second_ramp')
            and ids.count(a['id']) == 1 and a.get('action') in SWIPES and a.get('once', True)
        }
        self.reset()

    def reset(self) -> None:
        self.prev: Frame | None = None
        self.blank_since: int | None = None
        self.changed_at: int | None = None
        self.pending: Pending | None = None
        self.reason = 'reset'

    def _stop(self, reason: str) -> None:
        self.pending = None
        self.reason = reason

    def applied(self, tick: int, ok: bool) -> None:
        """Commit only an actually submitted, successful, ordinary first swipe."""
        pending = self.pending
        if pending and pending.first.tick == tick and not pending.acknowledged:
            if not ok:
                self._stop('not_submitted')
            else:
                pending.acknowledged = True

    def before_apply(self, f: Frame) -> Proposal | None:
        prev = self.prev
        sample = f.now if f.captured is None else f.captured
        if not 0 <= f.now-sample <= 110 or (prev and prev.captured is not None and sample <= prev.captured):
            self.reset()
            self.reason = 'stale'
            return
        self.reason = ''
        if not f.fresh or type(f.p) is not int or not 0 < f.p < 100:
            self.reset()
            self.reason = 'invalid'
            return
        if prev and (f.tick != prev.tick+1 or not 0 < f.now-prev.now <= (250 if prev.route in SWIPES else 145)
                     or not 0 <= f.p-prev.p <= 1):
            self.reset()
            prev = None
            self.reason = 'gap'
        if not prev or prev.p != f.p:
            self.changed_at = f.now
        self.prev = f
        if f.count == 0:
            if self.blank_since is None:
                self.blank_since = f.now
        else:
            self.blank_since = None
        if f.route != 'none':
            self._stop('existing_route')
            a = self.ordinary.get(f.aid)
            if (not a or a['action'] != f.route or not f.idle or not prev or
                    prev.route != 'none' or not prev.idle):
                return
            start = a['progress_gte']
            end = min(start+1, a.get('not_after', start+10))
            if not start <= f.p <= end:
                return
            if f.pair and f.count == 2 and f.pair.slot != SWIPES.index(f.route) and same_menu(prev.pair, f.pair):
                self.pending = Pending(f, end, 'unchanged', f.pair)
            elif self.blank_since is not None and f.now-self.blank_since >= 350:
                self.pending = Pending(f, end, 'late_menu', None)
            else:
                self.reason = 'insufficient_origin'
                return
            self.reason = 'armed_' + self.pending.branch
            return

        q = self.pending
        if not q:
            return
        age = f.now - q.first.now
        # A previously visible menu gets a short reacquisition window. A
        # menu absent before the swipe is allowed longer to appear. Both
        # get at most 220 ms more to confirm a stable opposite selection.
        latest = 520 if q.branch == 'unchanged' else 850
        if not q.acknowledged or f.p > q.end or age > latest + 220 or not f.idle:
            return self._stop('window_or_busy')
        if not f.count:
            if q.seen is not None or age >= latest:
                self._stop('disappeared')
            return
        if f.count != 2 or not f.pair:
            return self._stop('ambiguous_menu')
        if f.pair.slot == SWIPES.index(q.first.route):
            return self._stop('already_selected')
        if q.seen is None:
            # The first appearance is interval-censored. A single normal tick
            # straddling the onset deadline can finish the observation. Never
            # extend the total deadline or bridge a long capture or stale frame.
            bracket = (q.branch == 'late_menu' and prev is not None
                       and prev.count == 0 and prev.now - q.first.now < latest
                       and 0 < f.now - prev.now <= 75)
            if (age > latest and not bracket) or (q.branch == 'late_menu' and age < 300):
                return self._stop('onset_not_supported')
            q.seen = age
            q.first_capture = sample
            if q.reference is None:
                q.reference = f.pair
        if not same_menu(q.reference, f.pair):
            return self._stop('different_menu')
        q.n += 1
        # Use the start of capture for both minimum delays. CPU latency
        # must never make the evidence older than it was when observed.
        # The upper time limits still apply to the actual decision clock.
        if q.n < 3 or sample-q.first_capture < 90 or sample-q.first.now < 480:
            return
        # The schedule is known before the race. Do not borrow a future tick.
        for action in self.actions:
            start = action['progress_gte']
            if action.get('id') == q.first.aid or start < q.first.p:
                continue
            if start <= f.p or (start == f.p + 1 and
                    (action['action'] in (*SWIPES, 'tap', 'hold_drift') or f.now-self.changed_at > 200)):
                return self._stop('near_scheduled_action')
        self._stop('retry')
        return Proposal(q.first.aid, q.first.route, q.branch, age, q.seen, q.n)


def frame_for(controller, cmd, *, tick, now, age_ms, progress, fresh, hud, icons, held, blocked=False) -> Frame:
    """Use current MA9 state after step and before actuator.apply. Clock units are ms."""
    route = cmd.route_cmd
    aid = None
    if route in SWIPES:
        ids = [s.rsplit(':', 1)[0] for s in cmd.reasons if s.endswith(':'+route)]
        if len(ids) == 1:
            aid = ids[0]
    n = hud.icon_count
    idx = hud.selected_icon_idx
    fork = controller._left_fork
    special = (controller._verify_route is not None or controller.wait_for_icons or
               (fork is not None and progress is not None and fork.start <= progress <= fork.end) or
               (controller._industrial_ramp is not None and progress is not None and 64 <= progress <= 66))
    valid = bool(fresh and not blocked and 0 <= age_ms <= 110 and hud.hud_alive and
                 not cmd.interrupt and not controller.smart_drive_takeover_active and
                 cmd.source == 'strategy_v2' and not special and
                 n == len(icons) and (n != 0 or idx == -1))
    idle = bool(not held and cmd.drift_cmd == 'release' and cmd.nitro_cmd == 'none' and
                not controller.drift_active and not controller._pending_nitro and
                controller._serial_drift is None and controller._exit_only is None and
                controller._blue_expire_t < 0 and not cmd.route_target)
    pair = read_pair(icons, idx) if valid and n == 2 else None
    return Frame(tick, now, progress, valid, idle, n, pair, route, aid, round(now-age_ms))


def with_retry(cmd, proposal: Proposal | None):
    """Overlay a route-only correction. Preserve the scheduler's object and counts."""
    if proposal is None:
        return cmd
    if (cmd.route_cmd != 'none' or cmd.route_target is not None or cmd.nitro_cmd != 'none'
            or cmd.drift_cmd != 'release' or cmd.interrupt or cmd.source != 'strategy_v2'):
        raise ValueError('Route retry cannot replace an action')
    # Put the cause first so the 24-character control-event tag is useful too.
    reason = f'route_retry:{proposal.cause}:{proposal.aid}'
    return replace(cmd, route_cmd=proposal.direction, reasons=[reason, *cmd.reasons])
