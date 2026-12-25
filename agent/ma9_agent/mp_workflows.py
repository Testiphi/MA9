"""Player-facing MP settings and safe transitions between long-running batches."""
from __future__ import annotations

from dataclasses import dataclass
import time

from .cycle_policy import IDLE_DELAYS, classify_selection_outcome
from .device_port import session_roots
from .mp_control import stopping
from .mp_car_policy import FULL_AND_LEAGUE, FULL_SCORE_RULES, combined_goal
from .mp_event_pool import Event
from .mp_hub import read_hub
from .mp_event_screen import CLASSIC_LIMIT
from .task_options import action_object, attachment


BATCH_SIZE = 20
EMPTY_CLASSIC = "selection_failed:no_playable_car_found"
EMPTY_EVENT = "event_no_available_car"
RUN_LENGTHS = {"preview": 1, "single": 1, "three": 3, "milestone": BATCH_SIZE, "continuous": BATCH_SIZE,
               "idle": BATCH_SIZE, "idle_limit": BATCH_SIZE}


def retryable_empty(status, row):
    """Share the exact confirmed-no-fuel vs no-suitable-car vs recognition-uncertain classifier."""
    event = "classic" if status == EMPTY_CLASSIC else (
        "weekend" if isinstance(row, dict) and row.get("mode") == "mp_weekend" else "trial"
    )
    verdict = classify_selection_outcome(event, status, row)
    return bool(verdict and verdict.wait_eligible)


@dataclass(frozen=True)
class RunDisplay:
    """Describe the player's goal independently of the bounded journal size."""
    event: str
    target: int
    offset: int | None
    score_limit: int | None
    condition: str

    @classmethod
    def from_options(cls, series, target, offset, rule, milestone, target_league=None):
        if series:
            name, limit = series.event.value, series.limit
        else:
            name = "多人上"
            limit = (CLASSIC_LIMIT if rule in FULL_SCORE_RULES
                     else milestone if rule == "target_milestone" else None)
        condition = f"系列赛 {limit} 分" if limit else ""
        if not series:
            if rule == "series_full_or_legend":
                condition += "或升入传奇"
            elif rule == FULL_AND_LEAGUE and target_league is not None:
                condition = combined_goal(target_league)
            elif rule == "target_league" and target_league is not None:
                condition = f"达到{target_league.label}或以上"
            elif rule and rule != "none" and not condition:
                condition = "自定义目标"
        return cls(name, target, offset, limit, condition)

    @property
    def goal(self):
        if self.offset is None:
            return f"最多 {self.target} 局" + (f"，{self.condition}即停" if self.condition else "")
        return f"{self.condition}即停" if self.condition else "持续运行"

    def count(self, n):
        return f"{n}/{self.target}" if self.offset is None else str(self.offset+n)

    def snapshot(self, completed):
        return dict(event_name=self.event, run_goal=self.goal, series_limit=self.score_limit,
                    workflow_completed=(self.offset or 0)+completed)


@dataclass(frozen=True)
class SeriesSettings:
    event: Event
    mode: str
    allow_weak: bool

    def __post_init__(self):
        if (not isinstance(self.event, Event) or not isinstance(self.mode, str)
                or self.mode not in RUN_LENGTHS or type(self.allow_weak) is not bool):
            raise ValueError("invalid event choices")

    @property
    def repeat(self):
        return self.mode in {"milestone", "continuous", "idle", "idle_limit"}

    @property
    def live(self):
        return self.mode != "preview"

    @property
    def limit(self):
        return self.mode not in {"preview", "continuous", "idle"}


def resolve_series(context, argv):
    """Only the named task can opt into live play. Missing choices default to preview."""
    params = action_object(argv.custom_action_param)
    if set(params) != {"event"}:
        raise ValueError("invalid event task")
    event = Event(params["event"])
    if argv.node_name != f"多人_{event.value}入口":
        raise ValueError("event entry mismatch")

    def option(suffix, key, default):
        data = attachment(context, f"{event.value}_配置_{suffix}", required=True, keys=(key,))
        return data.get(key, default)

    mode = option("运行", "mode", "preview")
    weak = option("选车", "allow_weak", False)
    return SeriesSettings(event, mode, weak)


def complete_batch(report, expected, *, idle_recovery=False):
    """A successful status alone does not grant permission for more starts."""
    stats, rows = report.get("stats"), report.get("rounds")
    if (report.get("status") != "completed" or report.get("stop_reason") or report.get("diagnostics")
            or not isinstance(stats, dict) or not isinstance(rows, list) or len(rows) < expected or len(rows) > expected + (len(IDLE_DELAYS) if idle_recovery else 0)):
        return False
    counts = (report.get("max_rounds"), report.get("completed_rounds"),
              stats.get("matches_completed"), stats.get("start_operations"))
    if any(type(n) is not int or n != expected for n in counts):
        return False
    confirmed = 0
    for index, row in enumerate(rows, 1):
        if (idle_recovery and isinstance(row, dict) and row.get("round") == index
                and retryable_empty(row.get("status"), row)
                and row.get("list_rechecked") is True and index < len(rows)
                and all(row.get(k) is False for k in ("start_attempted", "start_sent", "entered",
                                                      "race_finished", "result_confirmed", "settled", "returned"))
                and not any(k in row for k in ("purchase_guard", "popup_outcome", "stop_reason"))):
            continue
        confirmed += 1
        if (not isinstance(row, dict) or row.get("round") != index
                or row.get("status") != "completed" or row.get("stop_reason")
                or not all(row.get(k) is True for k in (
                    "start_sent", "entered", "race_finished", "result_confirmed", "settled", "returned"))):
            return False
        evidence = row.get("result_evidence")
        if not isinstance(evidence, list) or not ("result_screen" in evidence or "settlement_ocr" in evidence):
            return False
    return confirmed == expected


def run_batches(context, root, catalog, *, repeat=False, coin_run=None, **kwargs):
    """Keep only one bounded batch in memory. Each batch writes an independent journal."""
    from .mp_runtime import _emit_mp_gui_log, run_mp_repeatable_loop

    if repeat and (kwargs.get("allow_start_race") is not True or kwargs.get("continuation")
                   or kwargs.get("daily_binding") or kwargs.get("max_rounds") != BATCH_SIZE):
        raise ValueError("invalid continuous workflow")
    from .mp_stats import CoinRun
    coin_run = coin_run or CoinRun()
    _, data_root = session_roots(context, root)
    count = 0
    while not stopping(context):
        # Keep the starting total immutable from the reporting batch's perspective.
        result = run_mp_repeatable_loop(context, root, catalog, workflow_offset=count if repeat else None,
                                        coin_run=CoinRun(coin_run.started, coin_run.earned), **kwargs)
        earned = result.get("stats", {}).get("coins_earned")
        if type(earned) is int and earned >= 0:
            coin_run.earned += earned
        done_now = result.get("completed_rounds")
        if type(done_now) is int and done_now > 0:
            try:
                from .webhook_notifier import RoutineSessionSnapshot, notify_periodic_if_due

                series_obj = kwargs.get("series")
                ev = getattr(series_obj, "event", None)
                field_name = (
                    "mp_trial"
                    if ev == Event.TRIAL
                    else ("mp_weekend" if ev == Event.WEEKEND else "mp_classic")
                )
                task_name = ev.value if ev is not None else "多人上"
                snap = RoutineSessionSnapshot.load(data_root)
                snap.bump(task=task_name, **{field_name: done_now})
                snap.save(data_root)
                notify_periodic_if_due(data_root, current_task=task_name, context=context)
            except Exception:
                pass
        if not repeat:
            return result
        done = result.get("completed_rounds")
        if type(done) is int and 0 <= done <= BATCH_SIZE:
            count += done
        result["workflow_completed"] = count
        if stopping(context) or result.get("status") != "completed":
            return result
        if not complete_batch(result, BATCH_SIZE, idle_recovery=kwargs.get("idle_recovery") is True):
            result["status"] = "batch_unverified"
            _emit_mp_gui_log(context, "[出现异常] [多人] 无法核对上一批结算 · 请检查游戏状态")
            return result
        if kwargs.get("workflow_blue") is not None:
            latest = result["stats"].get("blue_tokens_latest")
            if type(latest) is not int or latest < kwargs["workflow_blue"]:
                result["status"] = "event_balance_unverified"
                return result
            kwargs["workflow_blue"] = latest
        _emit_mp_gui_log(context, f"本次已完成 {count} 局，继续前将重新核对赛事和停止条件")
    return None


def _series_catalog(context, root):
    from .runtime_config import RuntimeConfig

    bundle_root, data_root = session_roots(context, root)
    if bundle_root == data_root:
        return RuntimeConfig.load(root).load_race_strategies("all_261")
    # The mobile bundle deliberately contains no desktop player profile.
    from .race_strategy_schema import load_race_strategies
    return load_race_strategies(bundle_root / "data/generated/all_261_strategies_v2.json")


def run_series(context, root, settings, *, workflow_blue=None, previous=None, rotate=False, coin_run=None, after_race=None):
    from .mp_event_runtime import EventSession
    from .mp_runtime import load_mp_car_selection_strategy
    if stopping(context):
        return None
    bundle_root, data_root = session_roots(context, root)
    if data_root != bundle_root and (settings.allow_weak or settings.mode not in ("preview", "single") or rotate):
        raise ValueError("安卓多人仅允许优先车预演或单局")
    # The mobile preview mirrors the one-round policy, including full milestones.
    local_pilot = data_root != bundle_root or getattr(context, "basic_cycle", None) is not None
    series = EventSession(settings.event, bundle_root, stop_at_limit=settings.limit or local_pilot,
                          allow_weak=settings.allow_weak)
    series.slot_root = data_root
    series.idle_recovery = rotate or settings.mode in ("idle", "idle_limit")
    if previous:
        series.title, series.last_score = previous["title"], previous["score"]
    catalog = _series_catalog(context, root)
    # Single-device pilots never retry a failed launch or trade safety for a weaker car.
    pilot = {"max_consecutive_errors": 0, "allow_lower_league_fallback": False,
             "allow_rank_fallback": False, "auto_enable_td": settings.live} if local_pilot else {}
    return run_batches(context, root, catalog, series=series, after_race=after_race, repeat=settings.repeat, workflow_blue=workflow_blue,
                       coin_run=coin_run,
                       idle_recovery=series.idle_recovery, rotate_on_empty=rotate,
                       allow_start_race=settings.live, max_rounds=RUN_LENGTHS[settings.mode],
                       selection_strategy=load_mp_car_selection_strategy(), upload_race_tape_enabled=False, **pilot)


def milestone_events(words, *, frame=None):
    """Distinguish an absent weekend card from a failed read on a four-card hub."""
    from .mp_event_screen import locate_entry
    from .screen_evidence import Evidence
    from .viewport import layout_of_frame

    from .mp_closed import closed_cards
    layout = read_hub(words, frame=frame)
    if not layout:
        return None
    if Event.TRIAL not in layout.centers:
        return ()  # A verified World + Duel pair, without any rotating series.
    ended = closed_cards(words, frame=frame)
    trial = locate_entry(words, Event.TRIAL, frame=frame)
    if not trial and Event.TRIAL not in ended:
        return None
    active = () if Event.TRIAL in ended else (Event.TRIAL,)
    if locate_entry(words, Event.WEEKEND, frame=frame):
        return None if Event.WEEKEND in ended else (Event.WEEKEND, *active)
    trial_x = ended[Event.TRIAL].x if Event.TRIAL in ended else trial.point[0]
    if Event.WEEKEND in ended:
        vp = layout_of_frame(frame)
        rows = Evidence.for_frame(words, frame)
        wk_bounds = vp.bounds_ltrb_to_canvas((690, 430, 876, 475), "center", v_anchor="center")
        trial_ref = vp.x_to_canvas(497, "center")
        if (abs(trial_x - trial_ref) > 40 or Event.WEEKEND not in layout.centers
                or rows.unique(wk_bounds, {"周末系列赛"}, 0)):
            return None
        return active
    rows = Evidence.for_frame(words, frame)
    left, right = layout.left, layout.arena
    vp = layout_of_frame(frame)
    strip = vp.bounds_ltrb_to_canvas((0, 140, 1280, 515), "center", v_anchor="center")
    if Event.WEEKEND in layout.centers or any("周末" in w.text for w in rows.region(strip, 0)):
        return None
    # A missing fourth title must not turn the second column into the middle.
    if abs(2 * trial_x - left.x - right.x) <= 60:
        return active
    return None


class MilestoneNavigation:
    def __init__(self, context, root, *, checkpoint=None):
        from .gauntlet_guard import DailyGuard
        from .mp_runtime import frame_of, ocr_roi
        self.root = root
        self.guard = DailyGuard(context, frame_of, ocr_roi, time.sleep, None, checkpoint=checkpoint)
        self.wallet = None
        self.closed = None
        self.hub_identity = None

    def hub(self, *, identify=False):
        from .gauntlet_guard import Halt, require_clear
        from .mp_event_screen import locate_entry
        from .mp_closed import closed_cards
        previous = None
        for attempt in range(5):
            if attempt:
                self.guard.wait(.3)
            sample = self.guard.read("milestone_hub")
            require_clear(sample)
            events = milestone_events(sample.words, frame=sample.frame)
            wallet = sample.blue, sample.coins
            closed = set(closed_cards(sample.words, frame=sample.frame))
            identity = None
            if identify and events is not None:
                layout = read_hub(sample.words, frame=sample.frame)
                identity = (layout.left.text, tuple(locate_entry(sample.words, e, frame=sample.frame).title for e in events))
            observed = (events, wallet, closed, identity)
            if events is not None and None not in wallet and previous == observed:
                if identify and self.hub_identity not in (None, identity):
                    raise Halt("event_cycle_changed")
                self.hub_identity = identity
                if self.closed is not None and self.closed != closed:
                    raise Halt("event_cycle_changed")
                self.closed = closed
                if self.wallet and wallet != self.wallet:
                    raise Halt("event_balance_changed")
                self.wallet = wallet
                return events
            previous = observed
        raise Halt("milestone_hub_unverified")

    def leave(self, event, item):
        from .gauntlet_guard import Halt, require_clear
        from .mp_event_runtime import EventSession, verify_anchors
        from .mp_event_screen import _back_arrow, _same_view, read_event_lobby, _intro_button
        from .mp_runtime import selected_league, read_mp_lobby_status, mp_navigation_blocked

        session = EventSession(event, self.root) if event else None
        wallet = None
        if session:
            session.guard = self.guard
            if not item["full"]:
                session.back_from_empty_list(expected_blue=item["blue"])
        for listing in ([True, False] if not event and not item["full"] else [False]):
            previous = identity = None
            for attempt in range(5):
                if attempt:
                    self.guard.wait(.3)
                sample = self.guard.read("milestone_return")
                require_clear(sample)
                pair = sample.blue, sample.coins
                if sample.blue != item["blue"] or sample.coins is None or (wallet and wallet != pair):
                    raise Halt("event_balance_changed")
                wallet = pair
                frame, words = sample.frame, sample.words
                if session:
                    session._balances(sample)
                    lobby = read_event_lobby(words, frame, event)
                    current = (lobby if lobby and lobby.title == item["title"]
                               and lobby.milestone_score == item["score"] and _intro_button(frame) else None)
                elif mp_navigation_blocked(frame, words):
                    raise Halt("race_in_progress")
                elif listing:
                    current = selected_league(frame)
                else:
                    lobby = read_mp_lobby_status(words, frame=frame, bundle_root=self.root)
                    current = ((lobby.league, lobby.rating, lobby.milestone_score)
                               if lobby.on_intro_screen and lobby.league is not None
                               and lobby.milestone_score == item["score"] else None)
                if (current is not None and current == identity and _back_arrow(previous) and _back_arrow(frame)
                        and (not listing or _same_view(previous, frame))):
                    break
                previous, identity = frame, current
            else:
                raise Halt("milestone_return_unverified")
            fresh = self.guard.capture("milestone_pre_back")
            if not _back_arrow(fresh) or (not session and mp_navigation_blocked(fresh)):
                raise Halt("milestone_return_unverified")
            verify_anchors(fresh, frame, [(0, 0, 58, 52), (70, 94, 188, 63)])
            self.guard.tap((40, 30), "milestone_back")
            self.guard.wait(2.1)
        self.wallet = wallet


# Only repeat pre-start observations. Never classify a guard by substring.
READ_FAILURES = frozenset({
    "event_intro_unverified", "event_head_unverified", "event_list_stalled",
    "event_list_gap", "event_detail_unverified", "league_unknown", "stop_metric_unknown",
    "vehicle_unverified", "rating_unverified", "unknown_max_rank",
    "intro_probe_failed", "selection_failed:not_on_car_list",
})


def recoverable_wallet(result, wallet):
    """Return the wallet to independently confirm at the hub, or veto recovery."""
    rows, stats = result.get("rounds"), result.get("stats", {})
    if (result.get("status") not in READ_FAILURES or not rows or result.get("diagnostics")
            or rows[-1].get("status") != result["status"] or rows[-1].get("start_attempted") is not False):
        return None
    for row in rows:
        if (any(k in row for k in ("purchase_guard", "popup_outcome", "recovery_guard",
                                   "conversion_wait", "network_target", "error_type", "huawei_recovery"))
                or row.get("start_attempted") is not row.get("start_sent")
                or row.get("start_sent") not in (True, False)
                or (row.get("entered") and not row.get("start_sent"))):
            return None
        if row["start_sent"] and not all(row.get(k) is True for k in
                ("entered", "race_finished", "result_confirmed", "settled", "returned")):
            return None
    starts = sum(r["start_sent"] for r in rows)
    if not (stats.get("start_operations") == stats.get("matches_completed")
            == result.get("completed_rounds") == starts):
        return None
    blue, coins = stats.get("blue_tokens_latest"), stats.get("coins_latest")
    if not result.get("workflow_completed", starts):
        return wallet if blue in (None, wallet[0]) and coins in (None, wallet[1]) else None
    if type(blue) is int and type(coins) is int and blue >= wallet[0] and coins >= wallet[1]:
        return blue, coins
    return None


def run_all_milestones(context, root, *, coin_run=None, daily=False, arena=None, wait_fuel=True, fallback=True, collect_weekend=False):
    from .gauntlet_guard import Halt
    from .mp_event_screen import LIMITS
    from .mp_runtime import _emit_mp_gui_log, load_mp_car_selection_strategy
    from .mp_stats import atomic_json
    from .runtime_config import RuntimeConfig

    from .mp_stats import CoinRun
    coin_run = coin_run or CoinRun()
    nav = MilestoneNavigation(context, root)
    items = []
    report = {"status": "running", "events": items}
    path = root / "debug" / "mp_milestones" / "latest.json"

    def save(status):
        if status != "waiting":
            report.pop("retry_at", None)
            report.pop("pending", None)
        report["status"] = status
        if status in ("completed","fallback_ready") and nav.wallet:
            report["handoff_blue"] = max([nav.wallet[0]] + [
                i["blue"] for i in items if type(i.get("blue")) is int])
        report.update(coin_run.snapshot())
        atomic_json(path, report)
        return report

    try:
        nav.guard.check()
        events = nav.hub()
        from .mp_closed import LABEL, claim_weekend
        report["weekend"] = Event.WEEKEND in events
        report["ended"] = [LABEL[e] for e in LABEL if e in nav.closed]
        if Event.WEEKEND in nav.closed and collect_weekend:
            report["weekend_reward"] = "checking"
            save("claiming")
            claim_weekend(nav, events)
            report["weekend_reward"] = "card_removed"
            _emit_mp_gui_log(context, "[周末对决（多人右）] 奖励卡已收起 · 继续检查其他赛事")
        for e in LABEL:
            if e in nav.closed:
                _emit_mp_gui_log(context, f"[{LABEL[e]}] 赛事已结束 · 跳过并保留奖励")
        from .player_workflow import stage

        def check_arena(blue):
            if arena and arena.check("all"):
                # Rewards may increase coins. Rebind only after stable hub and same blue balance.
                nav.wallet = None
                if nav.hub() != events or nav.wallet[0] != blue:
                    raise Halt("arena_return_unverified")
                stage("恢复多人里程碑", evidence="debug/mp_milestones/latest.json")

        pending = events if None in nav.closed else (*events, None)
        if not pending:
            return save("fallback_ready" if daily else "no_open_events")
        skipped = {}
        latest = {}
        waits = 0
        while pending:
            retry = []
            revisit = False
            for event in pending:
                nav.guard.check()
                name = event.value if event else "多人上"
                stage(name, recovery=report.setdefault("read_failures", []), evidence="debug/mp_milestones/latest.json")
                check_arena(nav.wallet[0])
                previous = latest.get(event)
                cap = LIMITS[event] if event else CLASSIC_LIMIT
                report["current"] = name
                save("running")
                _emit_mp_gui_log(context, f"[{name}] 里程碑刷满 · 目标 {cap} 分")
                recovered_count = 0
                for attempt in range(2):
                    if event:
                        result = run_series(context, root, SeriesSettings(event, "milestone", True),
                                            workflow_blue=nav.wallet[0], previous=previous, rotate=True, coin_run=coin_run, after_race=check_arena if arena else None)
                    else:
                        catalog = RuntimeConfig.load(root).load_race_strategies("all_261")
                        result = run_batches(context, root, catalog, repeat=True, allow_start_race=True, after_race=check_arena if arena else None,
                                             max_rounds=BATCH_SIZE, stop_rule="series_full", workflow_blue=nav.wallet[0],
                                             coin_run=coin_run,
                                             idle_recovery=True, rotate_on_empty=True,
                                             minimum_score=previous["score"] if previous else None,
                                             selection_strategy=load_mp_car_selection_strategy(root),
                                             upload_race_tape_enabled=False)
                    if stopping(context) or result is None:
                        return save("stopped")
                    wallet = recoverable_wallet(result, nav.wallet)
                    if not wallet:
                        break
                    from .navigation import recover_navigation
                    reason = result["status"]
                    message = "返回多人主页复核一次" if not attempt else "暂停此项，检查其余赛事"
                    _emit_mp_gui_log(context, f"[{name}] 读取异常 · {message}（{reason}）")
                    report.setdefault("read_failures", []).append(
                        dict(name=name, reason=reason, attempt=attempt+1, at=time.time()))
                    save("recovering")
                    if not recover_navigation(context, root, "all") or stopping(context):
                        return save("recovery_failed")
                    nav.wallet = wallet
                    if nav.hub() != events:
                        return save("event_cycle_changed")
                    recovered_count += result.get("workflow_completed",result["completed_rounds"])
                    if attempt:
                        now = time.monotonic()
                        skipped[name] = now
                        if previous:
                            previous.update(status=reason, full=False, completed=previous["completed"]+recovered_count)
                        else:
                            items.append(dict(name=name, score=result["stats"].get("milestone_score_latest"),
                                              status=reason, limit=cap, full=False, completed=recovered_count))
                        if daily and fallback and sum(now-t <= 600 for t in skipped.values()) >= 2:
                            _emit_mp_gui_log(context, "[里程碑刷满] 十分钟内两项持续读取失败 · 改刷车辆战利品")
                            return save("fallback_ready")
                if name in skipped:
                    continue
                status, stats = result["status"], result["stats"]
                rows = result["rounds"]
                last = rows[-1] if rows else {}
                score = stats.get("milestone_score_latest")
                full = status == "stopped_target_reached" and type(score) is int and score >= cap
                item = dict(name=name, score=score, limit=cap, status=status, full=full,
                            completed=recovered_count + result.get("workflow_completed", result["completed_rounds"]),
                            title=(last.get("lobby") or {}).get("title"), blue=stats.get("blue_tokens_latest"))
                if item["completed"] and retry:
                    revisit = True
                if previous:
                    if (full or status in (EMPTY_EVENT, EMPTY_CLASSIC, "event_no_recommended_car")) and (
                            type(score) is not int or score < previous["score"]
                            or (event and item["title"] != previous["title"])):
                        return save("milestone_unverified")
                    if item["completed"] and type(score) is int and score > previous["score"]:
                        waits = 0
                    item["completed"] += previous["completed"]
                    previous.update(item)
                else:
                    items.append(item)
                    latest[event] = item
                empty = (status in (EMPTY_EVENT, "event_no_recommended_car") if event else status == EMPTY_CLASSIC)
                if not full and not empty:
                    return save("milestone_unverified" if status == "stopped_target_reached" else status)
                if (result.get("diagnostics") or (empty and (last.get("start_attempted") or last.get("start_sent")))
                        or not rows or type(score) is not int or type(item["blue"]) is not int
                        or item["blue"] < nav.wallet[0]
                        or stats["matches_completed"] != result["completed_rounds"]
                        or sum(bool(r.get("start_sent")) for r in rows) != stats["start_operations"]
                        or stats["start_operations"] != stats["matches_completed"]
                        or any(r.get("purchase_guard") or (r.get("start_sent") and not
                               (r.get("settled") and r.get("returned") and r.get("result_confirmed"))) for r in rows)):
                    return save("milestone_unverified")
                if empty:
                    verdict = classify_selection_outcome(
                        event.name.lower() if event else "classic", status, last
                    )
                    if verdict and verdict.stop_for_review:
                        _emit_mp_gui_log(context, f"[{name}] 识别不明 · {verdict.detail}，停止等待人工复核")
                        return save("selection_recognition_uncertain")
                    if verdict and verdict.kind == "confirmed_no_fuel":
                        _emit_mp_gui_log(context, f"[{name}] 确定缺油（{verdict.detail}）· {score}/{cap}，先检查其他未满项目")
                    else:
                        _emit_mp_gui_log(context, f"[{name}] 暂无合适车辆 · {score}/{cap}，先检查其他未满项目")
                    if wait_fuel and retryable_empty(status, last):
                        retry.append(event)
                if event or (retry and waits < len(IDLE_DELAYS)):
                    save("returning")
                    nav.leave(event, item)
                    if nav.hub() != events:
                        raise Halt("event_cycle_changed")
            if not retry or waits == len(IDLE_DELAYS):
                break
            pending = tuple(retry)
            if revisit:
                # Racing in another mode may already have restored fuel.
                continue
            delay = IDLE_DELAYS[waits]
            waits += 1
            report.update(current="等待自然回油", retry=waits, retry_at=time.time() + delay,
                          pending=[latest[e]["name"] for e in pending])
            save("waiting")
            _emit_mp_gui_log(context, f"[里程碑刷满] 暂无可用车 · {delay // 60} 分钟后复查"
                             f"（{waits}/{len(IDLE_DELAYS)}） · " + "、".join(report["pending"]))
            nav.guard.wait(delay)
            if stopping(context):
                return save("stopped")
            if nav.hub() != events:
                raise Halt("event_cycle_changed")
        if all(i["full"] for i in items):
            return save("completed")
        if daily and (fallback or not skipped):
            _emit_mp_gui_log(context, "[里程碑刷满] 已保留未完成项 · 改刷车辆战利品")
            return save("fallback_ready")
        return save("partial")
    except Halt as exc:
        return save("stopped" if stopping(context) else exc.reason)
