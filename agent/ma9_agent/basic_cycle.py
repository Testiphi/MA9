"""Short-lived three-task rotations. No input, device SDK or persistent permissions."""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from .account_conflict import ACCOUNT_CONFLICT_POLICIES
from .cycle_policy import (
    AVAIL_CONFIRMED_NO_FUEL,
    AVAIL_NO_SUITABLE_CAR,
    AVAIL_RECOGNITION_UNCERTAIN,
    EMPTY_EVENT_STATUSES,
    CYCLE_FUEL_WAIT_S,
    MAX_CYCLE_FUEL_WAITS,
    RACE_STATE_IDLE,
    RACE_STATE_RESERVED,
    RACE_STATE_RETURNED,
    RACE_STATE_START_SENT,
    RACE_STATE_SUSPECTED_START,
    ReceiptLedger,
    STOP_CATEGORY_LABELS,
    STOP_EMERGENCY,
    STOP_GRACEFUL_FINISH,
    STOP_TARGET_REACHED,
)
from .models import League
from .mp_event_pool import Event
from .mp_event_screen import CLASSIC_LIMIT, LIMITS, TRIAL_TIERS
from .mp_stats import atomic_json
from .task_options import action_object, attachment


def selection_evidence(event, row, stats, *, expected_milestone=None, final=False, unranked_preview=False,
                       placement=False):
    """Require positive fuel and a playable matching vehicle. Compare available readings only."""
    if event not in ("classic", "trial"):
        raise ValueError("不支持此多人项目")
    lobby = row.get("lobby") or {}
    selection = row.get("selection") or {}
    card = selection.get("card") or {}
    profile = selection.get("performance") or {}
    detail = row.get("final_detail" if final else "detail_check") or {}
    tiers = [t.label for t in League] if event == "classic" else TRIAL_TIERS
    rating, score, league = lobby.get("rating"), lobby.get("milestone_score"), lobby.get("league")
    model, performance = profile.get("model") or card.get("vehicle_title"), profile.get("rating")
    measured = detail.get("performance") or {}
    scores = (performance, detail.get("rating"), card.get("rating") if event == "trial" else measured.get("rating"))
    known = [n for n in scores if n is not None]
    fuel, capacity = detail.get("fuel_cur"), detail.get("fuel_max")
    blue, coins = stats.get("blue_tokens_start"), stats.get("coins_start")
    if unranked_preview or placement:
        _require(event == "trial" and not (unranked_preview and (final or placement)) and expected_milestone is None
                 and lobby.get("unranked") is True and rating is None and league == TRIAL_TIERS[0]
                 and lobby.get("title") == Event.TRIAL.value and type(score) is int and score == 0
                 and row.get("player_league") == "未排名" and not row.get("start_attempted")
                 and stats.get("start_operations") == 0, "未排名车辆或发车记录异常")
        league = "未排名"
    else:
        _require(not lobby.get("unranked") and league in tiers
                 and (expected_milestone is None or score == expected_milestone)
                 and league == row.get("player_league"), "未核实段位、分数、车辆详情、燃油或余额")
    if (lobby.get("on_intro_screen") is not True
            or selection.get("status") != "selected_ready" or selection.get("league") != league
            or not model or not card.get("vehicle_title")
            or any(type(n) is not int or n <= 0 or n != known[0] for n in known)
            or detail.get("blocked_reason") or row.get("start_blocker") or row.get("purchase_guard")
            or not all(detail.get(k) is True for k in ("playable", "title_match", "touchdrive_on"))
            or type(fuel) is not int or fuel <= 0 or capacity is not None and (type(capacity) is not int or fuel > capacity)):
        raise RuntimeError("未核实段位、车辆详情或燃油")
    if event == "trial":
        # Regulated cars carry a catalog id, not classic's free-text name evidence.
        if (not lobby.get("title") or not card.get("vehicle_id") or detail.get("vehicle_id") != card["vehicle_id"]
                or model != card["vehicle_title"]
                or not detail.get("access") or detail["access"] != card.get("access")):
            raise RuntimeError("多人中车池与详情不一致")
    elif measured.get("model") not in (None, model) or all(n is not None for n in scores) and not detail.get("model_and_rating_match"):
        raise RuntimeError("多人上车辆名称或性能分不一致")
    return dict(title=lobby.get("title"), league=league, rating=rating, milestone=score,
                model=model, performance=known[0] if known else None, fuel=fuel, capacity=capacity, blue=blue, coins=coins)


_NAMES = {"classic": "多人上", "trial": "多人中", "daily_loot": "车辆战利品"}
_ORDER = tuple(_NAMES)
_HORIZONS = {"preview": 0, "check": 0, "once": 0, "regular": 7200, "test": 7200, "night": 28800}
_ORDINARY_KINDS = ("check", "once", "regular", "night")
_SCORE_PREVIEW = "preview"
_LIMITS = {"classic": CLASSIC_LIMIT, "trial": LIMITS[Event.TRIAL]}


def _require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def _int(value):
    return type(value) is int and value >= 0


def _wallet(blue, coins):
    _require(_int(blue) and _int(coins), "余额缺失，停止轮转")
    return blue, coins


def _standing(event, raw):
    tiers = [t.label for t in League] if event == "classic" else TRIAL_TIERS
    league, rating = raw.get("league"), raw.get("rating")
    if league not in tiers or not _int(rating) or rating == 0:
        return None
    return {"league": league, "rating": rating, "title": raw.get("title")}


FULL_SKIP_REASON = "里程碑已满"
MANUAL_SKIP_REASON = "本轮指定跳过"
_SCOPE_EXCLUSIONS = {
    "all": (),
    "skip_classic": ("classic",),
    "skip_trial": ("trial",),
    "loot_only": ("classic", "trial"),
}


def scope_for_exclusions(excluded):
    """Map the CLI's repeated --skip-mp to the same scheduler as the two UIs."""
    keys = set(excluded)
    for scope, skipped in _SCOPE_EXCLUSIONS.items():
        if keys == set(skipped):
            return scope
    raise ValueError("轮转范围无效，未启动")


def _checked_scope(scope, kind):
    if (not isinstance(scope, str) or scope not in _SCOPE_EXCLUSIONS
            or (scope != "all" and kind not in _ORDINARY_KINDS)):
        raise ValueError("轮转范围无效，未启动")
    return scope


def confirmed_full_skip(key, report):
    """An observed full score can only suppress repeat visits within this timer."""
    stats = report.get("stats") or {}
    limit = _LIMITS.get(key)
    session = report.get("session")
    return (limit is not None and report.get("event") == key and report.get("mode") == "race"
            and report.get("phase") == "stopped_target_reached"
            and isinstance(session, str) and bool(session.strip()) and session == stats.get("session_id")
            and report.get("start_attempted") is False and report.get("start_sent") is False
            and all(type(stats.get(k)) is int and stats[k] == 0 for k in ("matches_completed", "start_operations"))
            and all(type(n) is int and n == limit for n in (report.get("milestone"),
                    stats.get("milestone_score_start"), stats.get("milestone_score_latest"))))


def rotation_policy(kind, scope):
    """Only regular trial + daily runs prioritize the trial milestone."""
    return "trial_milestone" if kind == "regular" and scope == "skip_classic" else "round_robin"


def confirmed_trial_selection_skip(report):
    """Require a no-start receipt, with an explicit and consistent reason for switching."""
    stats, verdict = report.get("stats"), report.get("availability")
    if not isinstance(stats, dict) or not isinstance(verdict, dict):
        return False
    counts = verdict.get("counts")
    session = report.get("session")
    phase = report.get("phase")
    if (phase not in EMPTY_EVENT_STATUSES or report.get("event") != "trial"
            or not isinstance(session, str) or not session.strip() or stats.get("session_id") != session
            or any(report.get(k) is not False for k in ("start_sent", "start_attempted"))
            or any(type(stats.get(k)) is not int or stats[k] != 0 for k in ("matches_completed", "start_operations"))
            or verdict.get("stop_for_review") is not False or verdict.get("switch_item_eligible") is not True
            or not isinstance(counts, dict) or not all(_int(counts.get(k)) for k in (
                "pages", "cards", "eligible_cards", "confirmed_zero_fuel", "ineligible", "outside_slots", "uncertain"))
            or counts["uncertain"] or not 1 <= counts["pages"] <= counts["cards"]):
        return False
    eligible, empty = counts["eligible_cards"], counts["confirmed_zero_fuel"]
    if not 1 <= eligible + empty + counts["ineligible"] + counts["outside_slots"] <= counts["cards"]:
        return False
    if phase == "event_no_recommended_car":
        return eligible > 0 and verdict.get("kind") == AVAIL_NO_SUITABLE_CAR and verdict.get("wait_eligible") is False
    return (eligible == 0 and verdict.get("wait_eligible") is bool(empty)
            and verdict.get("kind") == (AVAIL_CONFIRMED_NO_FUEL if empty else AVAIL_NO_SUITABLE_CAR))


def rating_guard(event, before, after):
    from .engine.mp_flow import rating_loss
    return rating_loss(event, before or {}, after or {})


def resolve_basic_cycle_options(context, raw):
    """Decode formal MFA three-task rotation options without inheriting historical exemptions."""
    params = action_object(raw, error="三项轮转参数无效")
    if params != {"entry": "basic_cycle"}:
        raise ValueError("三项轮转入口参数无效")
    mode_cfg = attachment(context, "三项轮转_配置_模式", required=True, keys=("kind", "target_races"),
                          error="三项轮转模式配置无效")
    kind = mode_cfg.get("kind", "check")
    target_races = mode_cfg.get("target_races", None)
    if kind not in _ORDINARY_KINDS:
        raise ValueError("正式入口仅支持普通预演与常规轮转，禁止历史特批模式")
    if target_races is not None:
        if type(target_races) is not int or not 1 <= target_races <= 100 or kind == "check":
            raise ValueError("三项轮转目标局数配置无效")
    conflict_cfg = attachment(context, "三项轮转_配置_顶号", required=True, keys=("policy",),
                              error="三项轮转顶号策略无效")
    policy = conflict_cfg.get("policy", "30m")
    if policy not in ("stop", "30m", "60m"):
        raise ValueError("三项轮转顶号策略仅允许不顶、等 30 分钟或等 60 分钟")
    scope_cfg = attachment(context, "三项轮转_配置_范围", required=True, keys=("scope",),
                           error="轮转范围配置无效")
    from .mp_reward_options import interface_choices
    return SimpleNamespace(kind=kind, target_races=target_races, policy=policy,
                           scope=_checked_scope(scope_cfg.get("scope"), kind),
                           reward_choices=interface_choices(context) if kind != "check" else {})


class BasicCycle:
    """One worker owns one in-memory schedule. Nothing loads a resumable live queue."""

    def __init__(
        self,
        data_root,
        kind,
        policy,
        *,
        from_overlay=False,
        target_races=None,
        reward_choices=None,
        scope="all",
        clock=time.monotonic,
        now=time.time,
    ):
        _require(kind in _HORIZONS and policy in ACCOUNT_CONFLICT_POLICIES, "轮转参数无效")
        if target_races is not None:
            _require(
                kind in ("once", "regular", "night")
                and type(target_races) is int
                and 1 <= target_races <= 100,
                "轮转目标局数无效",
            )
        self.kind, self.policy = kind, policy
        self.scope = _checked_scope(scope, kind)
        self.rotation_policy = rotation_policy(kind, self.scope)
        self.last_trial_score = None
        from .mp_reward_options import checked_choices
        self.reward_choices = checked_choices(reward_choices)
        self.target_races = target_races
        self._from_overlay = from_overlay
        self.clock, self.now = clock, now
        self.started, self.wall = clock(), now()
        self.duration = _HORIZONS[kind]
        self.base = Path(data_root) / "debug" / "basic_cycle"
        self.base.mkdir(parents=True, exist_ok=True)
        self.log = self.base / (datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:8])
        self.log.mkdir()
        self.preview = kind in (_SCORE_PREVIEW, "check")
        self.score_preview = kind == _SCORE_PREVIEW
        self.protected = kind == "test"
        self.closed = False
        self.sending = self.delivered = False
        self.desktop_dispatch = False
        self.pending = self.active_start = self.wallet = self._blue_retry = None
        self.pending_rounds = 1
        self.initial, self.latest, self.blocked = {}, {}, {}
        self.plan_items = {}
        self.laps = self.full_laps = self.position = self.lap_races = self.coins = 0
        self.income = dict(coins=0, blue_tokens=0, race_coins=0, extra_coins=0, unclassified_coins=0)
        self.counts = dict.fromkeys(_ORDER, 0)
        self.lap_counts = dict.fromkeys(_ORDER, 0)
        self.checks = {}
        self.placement = self.unranked_check = None
        self.sessions = set()
        self.receipt_ledger = ReceiptLedger()
        self.reservations = 0
        self.loot_gain = 0
        self.wait_until = 0.0
        self.fuel_waits = 0
        self.lap_fuel_wait_eligible = False
        self.reconnect_used = False
        self.refresh_request = None
        self.refresh_day = None
        self.verified_loot_day = None
        self.offline_seconds = 0.0
        self.segment_start = None
        self.prior_net = (0, 0)
        self.done = False
        self.finish_fn = None
        self.finish_requested = False
        self.finish_reason = None
        self.emergency_reason = None
        self.drained_in_flight = False
        self.suspected_start = False
        self.lifecycle = {"state": RACE_STATE_IDLE}
        self.stop_category = None
        self.stop_reason = None
        self.guard_detail = None
        self.proof_path = self.base / "checked.json"
        if kind == "night":
            _require((self.base / "two_hours_ok.json").is_file(), "先完成两小时轮转验证")
        if self.protected:
            _require(from_overlay and policy == "60m", "本次满分验证须从悬浮窗启动并选择顶号等60分钟")
            _require(self.proof_path.is_file(), "请先完整预演三项")
            proof = json.loads(self.proof_path.read_bytes())
            _require(0 <= self.wall - proof["checked"] <= 7200 and proof.get("loot") is True,
                     "请重新预演三项")
            for key in ("classic", "trial"):
                entry = proof["entries"][key]
                _require(entry.get("milestone") == _LIMITS[key] and _standing(key, entry), "两项满分预演凭据不完整")
                self.initial[key] = self.latest[key] = _standing(key, entry)
                self.check_wallet(entry.get("blue"), entry.get("coins"))
            loot = proof["entries"].get("daily_loot") or {}
            _require(loot.get("car") and loot.get("tickets") == 0 and _int(loot.get("fuel"))
                     and loot["fuel"] > 0, "战利品预演凭据不完整")
            self.check_wallet(loot.get("blue"), loot.get("coins"))
            # A durable refusal only. It contains no start capability. An aborted
            # worker, process death or another tap cannot renew this test.
            try:
                with (self.base / "score_test_used.json").open("x", encoding="utf-8") as f:
                    json.dump({"worker": self.log.name, "started": self.wall}, f)
            except FileExistsError as exc:
                raise RuntimeError("本次满分两小时测试已使用，已恢复满分跳过") from exc
        if self.score_preview and self.proof_path.exists():
            atomic_json(self.proof_path, {"checked": 0, "loot": False})
        self.record(
            "begin",
            duration=self.duration,
            policy=self.policy,
            scope=self.scope,
            rotation_policy=self.rotation_policy,
            initial=self.initial,
            target_races=self.target_races,
        )
        # Apply before the first dispatch, including ordinary previews. The
        # existing manual-stop reason also excludes these runs from night proof.
        for key in _SCOPE_EXCLUSIONS[self.scope]:
            self.stop_event(key, MANUAL_SKIP_REASON)
        self.save("running")

    def elapsed(self):
        return max(0.0, self.clock() - self.started, self.now() - self.wall)

    def remaining(self):
        return max(0.0, self.duration - self.elapsed()) if self.duration else None

    def total_settled(self):
        return sum(self.counts.values())

    def remaining_target(self):
        if self.target_races is None:
            return None
        return max(0, self.target_races - self.total_settled())

    def target_reached(self):
        return self.target_races is not None and self.total_settled() >= self.target_races

    def expired(self):
        return (
            self.closed
            or self.done
            or self.emergency_reason is not None
            or self.poll_finish()
            or self.remaining() == 0
            or self.target_reached()
        )

    def record(self, event, **fields):
        item = dict(event=event, elapsed=round(self.elapsed(), 3), lap=self.laps + 1, **fields)
        with (self.log / "events.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(item, ensure_ascii=False) + "\n")

    def save(self, state):
        info = dict(
            session=self.log.name,
            kind=self.kind,
            scope=self.scope,
            rotation_policy=self.rotation_policy,
            state=state,
            seconds=round(self.elapsed(), 2),
            started=self.wall,
            duration=self.duration,
            target_races=self.target_races,
            total_settled=self.total_settled(),
            rotations=self.laps,
            full_rotations=self.full_laps,
            races=self.counts,
            current=self.lap_counts,
            initial=self.initial,
            latest=self.latest,
            stopped=self.blocked,
            plan=self.plan_items,
            wallet=self.wallet,
            online_wallet=self.online_wallet(),
            coins=self.coins,
            income=self.income,
            reconnect=self.reconnect_used,
            daily_refresh=self.refresh_day,
            pending=self.pending,
            active_start=self.active_start,
            lifecycle=self.lifecycle,
            suspected_start=self.suspected_start,
            stop_category=self.stop_category,
            stop_category_label=STOP_CATEGORY_LABELS.get(self.stop_category) if self.stop_category else None,
            stop_reason=self.stop_reason,
            receipt_keys=self.receipt_ledger.keys(),
        )
        if self.guard_detail:
            info["guard_detail"] = self.guard_detail
        atomic_json(self.log / "summary.json", info)

    def online_wallet(self):
        if self.wallet is None:
            return None
        net = [prior + end - start for prior, end, start in
               zip(self.prior_net, self.wallet, self.segment_start)]
        seconds = max(0., self.elapsed() - self.offline_seconds)
        return dict(baseline=self.segment_start, net=net, seconds=round(seconds, 3),
                    per_hour=[round(n * 3600 / seconds, 2) for n in net] if seconds >= 1 else None)

    def resume_wallet(self, wallet, offline_seconds):
        """Only called after the host has confirmed a fresh two-frame login."""
        _require(self.pending and not self.closed and not self.active_start and not self.sending
                 and not self.suspected_start and not self.reconnect_used and self.policy != "stop"
                 and not self.protected and not self.score_preview and not self.placement,
                 "当前轮转禁止切换余额基线")
        _require(self.refresh_request is None, "游戏刷新尚未核对")
        self._rebase(wallet, offline_seconds, conflict=True)

    def begin_daily_refresh(self, day, cards, wallet):
        """Bind one empty-gallery proof before dispatch. It grants no race or login retry."""
        from .daily_refresh import BEIJING, GRACE, MIN_CARDS
        from .daily_loot import game_date
        midnight = datetime.combine(day, datetime.min.time(), BEIJING).timestamp()
        _require(self.kind == "regular" and self.pending == "daily_loot" and not self.expired()
                 and not self.active_start and not self.sending and not self.suspected_start
                 and not self.reservations and not self.placement and not self.refresh_day
                 and self.lifecycle.get("state") in (RACE_STATE_IDLE, RACE_STATE_RETURNED)
                 and game_date() == day == datetime.fromtimestamp(self.now(), BEIJING).date()
                 and self.wall < midnight + GRACE <= self.now() and _int(cards) and cards >= MIN_CARDS
                 and self.wallet in (None, _wallet(*wallet)), "跨日刷新缺少空闲与缺卡凭据")
        self.refresh_day = day.isoformat()
        self.refresh_request = self.clock()
        self.record("daily_refresh", key=self.pending, day=self.refresh_day, cards=cards, wallet=wallet)
        self.save("running")

    def finish_daily_refresh(self, wallet):
        """After verified home, count only online changes. Keep the conflict budget intact."""
        _require(self.kind == "regular" and self.pending == "daily_loot" and not self.expired()
                 and self.refresh_request is not None and not self.reservations and not self.active_start
                 and not self.suspected_start and not self.sending, "跨日刷新时点不符")
        gap = self.clock() - self.refresh_request
        self._rebase(wallet, gap, conflict=False)
        self.refresh_request = None
        return gap

    def _rebase(self, wallet, offline_seconds, *, conflict):
        pair = _wallet(*wallet)
        _require(0 <= offline_seconds <= self.elapsed() - self.offline_seconds, "重连时长异常")
        if self.wallet is not None:
            self.prior_net = tuple(self.online_wallet()["net"])
        self.offline_seconds += offline_seconds
        self.reconnect_used |= conflict
        self.wallet = self.segment_start = pair
        self._blue_retry = None
        fields = {} if conflict else dict(source="daily_refresh", day=self.refresh_day)
        self.record("wallet_rebase", key=self.pending, wallet=pair, offline_seconds=offline_seconds, **fields)
        self.save("running")

    def check_wallet(self, blue, coins, *references, verify_only=False):
        # Refills settle before a race. A start or a result cannot authorize a debit.
        if self.emergency_reason == "blue_tokens_dropped":
            raise RuntimeError(self.emergency_reason)
        baseline = max((v for v in references if _int(v)), default=0)
        if self.wallet:
            baseline = max(baseline, self.wallet[0])
        if _int(blue) and blue < baseline:
            if len(str(blue)) < len(str(baseline)) and self._blue_retry != blue:
                self._blue_retry = blue
                return False  # A clipped OCR read must not replace the verified balance.
            self.emergency_stop("blue_tokens_dropped")
            raise RuntimeError(self.emergency_reason)
        self._blue_retry = None
        if verify_only:
            return True
        if _int(blue) and _int(coins):
            self.wallet = blue, coins
        if self.segment_start is None:
            self.segment_start = self.wallet
        return True

    def _preview_stop_outcome(self):
        if self.emergency_reason is not None or self.suspected_start:
            return STOP_EMERGENCY, self.emergency_reason or "suspected_start_no_resend"
        if self.finish_requested:
            return STOP_GRACEFUL_FINISH, self.finish_reason or "finish_requested"
        if self.target_reached():
            return STOP_TARGET_REACHED, "races_target_reached"
        if self.drained_in_flight and not self.preview:
            return STOP_GRACEFUL_FINISH, "deadline_in_flight_drained"
        if self.preview:
            return STOP_TARGET_REACHED, "preview_completed"
        if self.duration and self.elapsed() >= self.duration:
            return STOP_TARGET_REACHED, "duration_reached"
        if self.stop_reason:
            return STOP_TARGET_REACHED, self.stop_reason
        return STOP_TARGET_REACHED, "lap_completed"

    def summary(self):
        figures = " · ".join(f"{_NAMES[k]} {n}局" for k, n in self.counts.items())
        stops = " · ".join(f"{_NAMES[k]}{v}" for k, v in self.blocked.items())
        head = f"轮转{self.laps}轮"
        if self.target_races is not None:
            head += f"（已结算 {self.total_settled()}/{self.target_races} 局）"
        cat = self.stop_category
        if cat is None and (self.done or self.finish_requested or self.emergency_reason is not None):
            cat, _ = self._preview_stop_outcome()
        badge = f"[{STOP_CATEGORY_LABELS[cat]}] " if cat in STOP_CATEGORY_LABELS else ""
        income = f"金币 +{self.income['coins']:,} · 蓝币 +{self.income['blue_tokens']:,}"
        online = self.online_wallet()
        if online and not self.preview and self.total_settled() and online["per_hour"]:
            blue, coins = online["net"]
            blue_rate, coin_rate = online["per_hour"]
            income = (f"金币 +{coins:,} · 蓝币 +{blue:,} · 在线每小时金币 {coin_rate:,.0f} "
                      f"· 蓝币 {blue_rate:,.2f}")
        return f"{badge}{head} · {figures} · {income}" + (" · " + stops if stops else "")

    def poll_finish(self):
        # Only the worker changes the journal. UI / MFA merely signal this run.
        if (not self.finish_requested and not self.closed and self.emergency_reason is None
                and self.finish_fn is not None and self.finish_fn()):
            self.request_finish()
        return self.finish_requested

    def request_finish(self, reason="finish_requested"):
        """Stop gracefully after any current in-flight race drains; never reserve another race."""
        if not self.finish_requested:
            self.finish_requested = True
            self.finish_reason = str(reason or "finish_requested")
            self.record(
                "finish_requested",
                reason=self.finish_reason,
                in_flight=bool(self.active_start and self.delivered),
            )
            self.save("running")

    @property
    def input_locked(self):
        return self.closed or self.suspected_start or self.emergency_reason is not None

    def _lock_start(self):
        """An ambiguous handoff remains reserved. No late input or receipt can clear it."""
        self.suspected_start = True
        self.lifecycle = {"key": self.pending, "state": RACE_STATE_SUSPECTED_START}

    def emergency_stop(self, reason="emergency_stop"):
        """Immediate safety or user stop; blocks further taps and marks incomplete in-flight runs aborted."""
        self.emergency_reason = str(reason or "emergency_stop")
        if self.active_start and self.delivered:
            self._lock_start()
        self.record(
            "emergency_stop",
            reason=self.emergency_reason,
            in_flight=bool(self.pending or self.active_start),
            suspected_start=self.suspected_start,
            **({"guard_detail": self.guard_detail} if self.guard_detail else {}),
        )
        self.save("running")

    def take_json(self):
        _require(not self.closed and self.pending is None, "上一项尚未确认")
        _require(not self.suspected_start, "存在疑似发车未核实，禁止继续下发")
        while not self.expired():
            if all(k in self.blocked for k in _ORDER):
                self.done = True
                self.stop_reason = "all_items_protected"
                break
            if self.wait_until > self.elapsed():
                return json.dumps({"wait": min(5.0, self.wait_until - self.elapsed(), self.remaining() or 5.0)})
            key = _ORDER[self.position]
            if key in self.blocked:
                self.advance()
                continue
            loot = key == "daily_loot"
            mode = ("select" if loot else "preview") if self.preview else "race"
            if loot and not self.preview:
                rem = self.remaining_target()
                rounds = min(2, rem) if rem is not None else 2
                _require(rounds >= 1, "已达设定局数，不再预留新局")
            else:
                rounds = 1
            self.pending, self.pending_rounds, self.reservations, self.loot_gain = key, rounds, 0, 0
            params = dict(
                mode=mode,
                rounds=rounds,
                account_conflict_policy="stop" if self.reconnect_used else self.policy,
                max_conflict_reconnects=1,
            )
            if loot:
                params.update(auto_navigate=True, skip_cooldown=True)
            else:
                params.update(event=key)
                if key == "classic" and mode == "race" and self.reward_choices:
                    params["reward_choices"] = self.reward_choices
            task = key if loot else "multiplayer"
            self.record("dispatch", key=key, mode=mode, rounds=rounds)
            self.save("running")
            return json.dumps(dict(task_id=task, params=params, lap=self.laps + 1))
        self.done = True
        cat, reason = self._preview_stop_outcome()
        return json.dumps(
            dict(
                done=True,
                summary=self.summary(),
                stop_category=cat,
                stop_category_label=STOP_CATEGORY_LABELS[cat],
                stop_reason=reason,
                total_settled=self.total_settled(),
                target_races=self.target_races,
                plan=self.plan_items,
            ),
            ensure_ascii=False,
        )

    def advance(self):
        # A new lap means a fresh one-race task with all preflight checks.
        # Skips and protected returns still fall through to daily loot.
        if (self.rotation_policy == "trial_milestone" and _ORDER[self.position] == "trial"
                and self.lap_counts["trial"] == 1 and "trial" not in self.blocked):
            self.position = len(_ORDER)
        else:
            self.position += 1
        if self.position == len(_ORDER):
            self.record("lap", races=self.lap_counts)
            self.laps += 1
            if tuple(self.lap_counts.values()) == (1, 1, 2):
                self.full_laps += 1
            self.done = (
                not self.duration
                or self.target_reached()
                or self.finish_requested
                or self.emergency_reason is not None
                or all(k in self.blocked for k in _ORDER)
            )
            if not self.done and not self.lap_races:
                if self.lap_fuel_wait_eligible:
                    if self.fuel_waits >= MAX_CYCLE_FUEL_WAITS:
                        self.done = True
                        self.stop_reason = "fuel_wait_limit_reached"
                        self.record("fuel_wait_limit", waits=self.fuel_waits)
                    else:
                        self.fuel_waits += 1
                        self.wait_until = self.elapsed() + CYCLE_FUEL_WAIT_S
                        self.record("cooldown", seconds=CYCLE_FUEL_WAIT_S, waits=self.fuel_waits)
                else:
                    self.done = True
                    self.stop_reason = "no_eligible_cars_all_items"
                    self.record("no_eligible_stop", plan=self.plan_items)
            elif self.lap_races > 0:
                self.fuel_waits = 0
            self.position = self.lap_races = 0
            self.lap_fuel_wait_eligible = False
            self.lap_counts = dict.fromkeys(_ORDER, 0)

    def stop_event(self, key, reason):
        self.blocked[key] = reason
        prev = dict(self.plan_items.get(key) or {})
        prev.update(status="protected", reason=reason)
        self.plan_items[key] = prev
        self.record("protected_stop", key=key, reason=reason)
        self.save("running")
        return "cycle_score_stop"

    def allow_trial_placement_once(self, preview):
        """Bind explicit desktop permission to the immediately preceding read-only check."""
        _require(not self._from_overlay and not preview._from_overlay and "daily_loot" in preview.checks
                 and self.kind == "once" and self.laps == 0 and not self.pending and self.placement is None
                 and not self.sessions and preview.kind == "check" and preview.base == self.base
                 and preview.closed and preview.done and preview.laps == 1 and preview.unranked_check
                 and preview.blocked.get("trial") == "首局未排名，缺少赛前评级"
                 and not any(preview.counts.values()) and not preview.active_start
                 and 0 <= self.now() - preview.wall <= 1800, "首次定级需要刚完成的未排名预演")
        self.placement = (preview.log.name, preview.unranked_check.copy(), preview.wall)

    def _reserve_placement(self, row, stats):
        sid, proof, started = self.placement
        _require(self.kind == "once" and not self.laps and not self.counts["trial"]
                 and 0 <= self.now() - started <= 1800, "首次定级授权已失效")
        initial = selection_evidence("trial", row, stats, placement=True)
        final = selection_evidence("trial", row, stats, placement=True, final=True)
        _require(initial == final and all(initial.get(k) == proof.get(k) for k in
                 ("league", "rating", "title", "milestone", "model", "performance", "blue", "fuel", "capacity")),
                 "首次定级与预演不一致")
        _require(self.check_wallet(initial["blue"], initial["coins"]), "蓝币位数变化，需复核")
        with (self.base / "trial_placement_used.json").open("x", encoding="utf8") as stream:
            json.dump(dict(preview=sid, worker=self.log.name, started=self.wall), stream)
        self.placement = None
        return dict(initial, placement_preview=sid)

    def authorize_mp(self, key, row, stats):
        _require(key in _LIMITS and key == self.pending and not self.preview and
                 not self.active_start and self.reservations == 0 and key not in self.blocked
                 and not self.suspected_start,
                 "轮转发车条件不符")
        if self.emergency_reason is not None:
            return "cycle_emergency_stop"
        if self.poll_finish():
            return "cycle_finish_requested"
        if self.target_reached():
            return "cycle_target_reached"
        if self.expired():
            return "cycle_deadline"
        lobby = row.get("lobby") or {}
        placing = key == "trial" and self.placement is not None
        if not placing and self.protected and not _standing(key, lobby):
            return self.stop_event(key, "保护模式下赛前评级未确认")
        expected = _LIMITS[key] if self.protected else None
        if self.protected and lobby.get("milestone_score") != expected:
            return self.stop_event(key, "里程碑已变化")
        if not self.protected and _int(lobby.get("milestone_score")):
            _require(lobby["milestone_score"] < _LIMITS[key], "已达到里程碑上限")
        if placing:
            start = self._reserve_placement(row, stats)
            standing = dict(league="未排名", rating=None, title=start["title"])
        else:
            start = selection_evidence(key, row, stats, expected_milestone=expected)
            finish = selection_evidence(key, row, stats, expected_milestone=expected, final=True)
            _require(start == finish, "发车前后两次车辆核验不一致")
            _require(self.check_wallet(start["blue"], start["coins"]), "蓝币位数变化，需复核")
            standing = _standing(key, start)
        if (self.rotation_policy == "trial_milestone" and key == "trial"
                and self.last_trial_score is not None and start["milestone"] != self.last_trial_score):
            return self.stop_event(key, "系列赛里程碑与上次不符")
        if standing and self.latest.get(key) and self.latest[key] != standing and self.protected:
            return self.stop_event(key, "段位、分数或系列赛与上次不符")
        self.initial.setdefault(key, standing)
        self.latest[key] = standing
        self.active_start = start
        self.delivered = False
        self.reservations = 1
        self.lifecycle = {"key": key, "state": RACE_STATE_RESERVED, "round_index": self.counts[key] + 1}
        self.record("reserve", key=key, before=start)
        self.save("running")
        return None

    def send_start(self, invoke):
        """Keep the one-shot check scoped to the Start call, never to later settlement."""
        _require(self.active_start and not self.sending and not self.preview
                 and not self.input_locked, "没有本次发车凭据")
        _require(not self.delivered and not self.expired(), "发车操作已完成或已到期")
        self.sending = True
        acknowledged = False
        try:
            result = invoke()
            acknowledged = bool(result)
            _require(not acknowledged or self.delivered, "发车回执缺少交付凭据")
            return result
        finally:
            self.sending = False
            # A deadline or pause veto before permit_tap is different from a
            # lost acknowledgement after the backend was allowed to act.
            if self.delivered != acknowledged and not self.closed:
                self._lock_start()
                self.save("running")

    def permit_tap(self):
        # DevicePort may block on Pause AFTER validation. Recheck at the
        # callback which actually enters the Android input backend.
        if self.input_locked:
            return False
        if not self.sending:
            return True
        if self.delivered or self.expired() or not self.active_start:
            return False
        if self.pending == "daily_loot":
            # A cooperative pause can span midnight after the last visual
            # check. The pre-midnight reservation must never be delivered.
            from .daily_loot import game_date
            if self.active_start.get("game_day") != game_date().isoformat():
                return False
        self.delivered = True
        self.lifecycle = {"key": self.pending, "state": RACE_STATE_START_SENT}
        self.save("running")
        return True

    def cancel_expired_start(self):
        _require(self.expired() and self.active_start and not self.delivered
                 and not self.suspected_start, "无到期发车记录")
        self.active_start = None
        self.reservations -= 1
        self.lifecycle = {"state": RACE_STATE_IDLE}
        self.record("deadline", key=self.pending)
        self.save("running")

    def authorize_loot(self, wallet, settled):
        _require(self.refresh_request is None, "跨日刷新后余额未核实")
        _require(self.pending == "daily_loot" and not self.preview and self.active_start is None
                 and not self.suspected_start
                 and 0 <= settled == self.reservations < self.pending_rounds, "战利品发车记录不符")
        if self.expired():
            if settled > 0 and not self.target_reached():
                self.drained_in_flight = True
            return False
        _require(self.check_wallet(*wallet), "蓝币位数变化，需复核")
        from .daily_loot import game_date
        self.active_start = dict(wallet=wallet, index=settled + 1, game_day=game_date().isoformat())
        self.delivered = False
        self.reservations += 1
        self.lifecycle = {"key": "daily_loot", "state": RACE_STATE_RESERVED, "round_index": settled + 1}
        self.record("reserve", key=self.pending, before=self.active_start)
        self.save("running")
        if self.expired():
            self.cancel_expired_start()
            return False
        return True

    def _credit(self, key, session, index, wallet, gain, race_coins, *, reported_start=None):
        """A delivered start has a single receipt. Optional counters are display data."""
        start = self.active_start
        _require(start and self.pending == key and not self.sending and not self.input_locked,
                 "结算缺少本项发车记录")
        daily = key == "daily_loot"
        try:
            _require(self.delivered, "结算缺少发车交付凭据")
            pair = tuple(wallet) if wallet and all(_int(v) for v in wallet) else None
            blue, coins = start["wallet"] if daily else (start["blue"], start["coins"])
            _require(self.check_wallet(*(wallet or (None, None)), blue, reported_start and reported_start[0],
                                       verify_only=True), "蓝币位数变化，需复核")
            gain = gain if _int(gain) else 0
            net = pair[1] - coins if pair and _int(coins) and pair[1] >= coins else gain
            _require(self.receipt_ledger.record_once(key, session, index, gain, source="live"),
                     "战利品重复结算回执" if daily else "多人重复结算回执")
        except (RuntimeError, ValueError):
            self._lock_start()
            self.save("running")
            raise

        if pair:
            self.check_wallet(*pair)
        known = _int(race_coins) and 0 < race_coins <= gain
        income = dict(coins=net, blue_tokens=pair[0]-blue if pair and _int(blue) else 0,
                      race_coins=race_coins if known else 0,
                      extra_coins=max(0, net-(race_coins if known else gain)),
                      unclassified_coins=0 if known else gain)
        for field, value in income.items():
            self.income[field] += value
        self.coins += gain
        self.counts[key] += 1
        self.lap_counts[key] += 1
        self.lap_races += 1
        self.active_start = None
        return income

    def settled_loot(self, wallet, settled, earned, *, session=None, race_coins=None):
        _require(not self.input_locked and not self.sending
                 and self.pending == "daily_loot" and self.active_start
                 and self.active_start["index"] == self.reservations == settled, "战利品结算记录不符")
        self.poll_finish()
        gain = earned - self.loot_gain if _int(earned) else None
        ledger_session = str(session or f"{self.log.name}-lap{self.laps + 1}")
        income = self._credit("daily_loot", ledger_session, settled, wallet, gain, race_coins)
        self.loot_gain = earned
        self.lifecycle = {"key": "daily_loot", "state": RACE_STATE_RETURNED, "round_index": settled}
        self.record("settled", key=self.pending, index=settled, wallet=wallet, gain=gain, income=income)
        self.save("running")

    def accept_mp(self, key, report, skipped):
        _require(not self.input_locked and not self.sending, "多人结算状态不符")
        stats = report.get("stats") or {}
        _require(report.get("event") == key and report.get("mode") == ("preview" if self.preview else "race"),
                 "多人任务身份不符")
        availability = report.get("availability")
        if isinstance(availability, dict) and availability.get("kind") == AVAIL_RECOGNITION_UNCERTAIN:
            raise RuntimeError("识别不明，禁止按缺油跳过")
        if skipped:
            if (self.reservations or self.active_start or report.get("start_attempted")
                    or report.get("start_sent") or stats.get("start_operations", 0) != 0):
                self._lock_start()
                raise RuntimeError("已尝试发车，不可按跳过处理")
            phase = report.get("phase")
            if phase in ("rating_guard", "rating_loss", "guarded") or report.get("terminal") == "guarded":
                _require(not report.get("suspected_start") and not report.get("race_in_flight")
                         and not report.get("starts_sent"), "保分停项存在未核实发车")
                self.stop_event(key, (report.get("facts") or {}).get("guard") or "掉分保护")
                return
            if key == "trial" and phase in EMPTY_EVENT_STATUSES:
                _require(confirmed_trial_selection_skip(report), "缺少未发车和车池凭据，禁止按缺油或无合适车跳过")
            if phase == "unranked_preview":
                entry = report.get("selection_verified") or {}
                _require(self.kind == "check" and key == "trial" and entry.get("league") == "未排名"
                         and entry.get("rating") is None and entry.get("milestone") == 0
                         and entry.get("title") == Event.TRIAL.value and entry.get("model")
                         and _int(entry.get("fuel")) and entry["fuel"] > 0, "未排名预演证据不足")
                self.check_wallet(entry.get("blue"), entry.get("coins"))
                self.unranked_check = entry.copy()
                self.stop_event(key, "首局未排名，缺少赛前评级")
                return
            if phase in ("event_absent", "event_ended"):
                self.stop_event(key, "活动已结束或未开放")
                return
            if self.protected and phase == "stopped_target_reached":
                self.stop_event(key, "本期分数或里程碑已变")
                return
            if self.kind in ("regular", "night") and confirmed_full_skip(key, report):
                self.stop_event(key, FULL_SKIP_REASON)
                return
            if self.rotation_policy == "trial_milestone" and key == "trial":
                _require(phase in EMPTY_EVENT_STATUSES
                         or (phase == "cycle_score_stop" and key in self.blocked)
                         or (phase == "cycle_deadline" and self.expired())
                         or (phase == "cycle_finish_requested" and self.finish_requested)
                         or (phase == "cycle_target_reached" and self.target_reached()),
                         "多人中停项凭据不足，禁止跳到战利品")
            skip_reason = FULL_SKIP_REASON if phase == "stopped_target_reached" else (
                availability.get("detail") if isinstance(availability, dict) and availability.get("detail")
                else {
                    "cycle_deadline": "已到发车时限",
                    "cycle_target_reached": "已达目标局数",
                    "cycle_finish_requested": "已请求在途收尾",
                    "cycle_score_stop": "触发评级保护",
                    "event_no_recommended_car": "无合适可用车",
                }.get(phase, "暂无可用车辆")
            )
            self.plan_items[key] = {
                "status": "skipped",
                "phase": phase,
                "reason": skip_reason,
                "availability": availability,
            }
            if isinstance(availability, dict):
                if availability.get("wait_eligible"):
                    self.lap_fuel_wait_eligible = True
            elif key == "classic" and phase == "selection_failed:no_playable_car_found":
                self.lap_fuel_wait_eligible = True
            return
        if self.preview:
            entry = report.get("selection_verified") or {}
            score = entry.get("milestone")
            _require(not self.reservations and stats.get("start_operations") == 0 and _int(score)
                     and (score == _LIMITS[key] if self.score_preview else score < _LIMITS[key])
                     and _standing(key, entry), "预演凭据不足")
            self.check_wallet(entry.get("blue"), entry.get("coins"))
            self.checks[key] = entry
            self.initial[key] = self.latest[key] = _standing(key, entry)
            self.plan_items[key] = dict(status="will_run", reason="预演通过，可按现有燃油运行",
                                        car=entry.get("model"), fuel=entry.get("fuel"), capacity=entry.get("capacity"),
                                        league=entry.get("league"), rating=entry.get("rating"), milestone=score)
            return
        start = self.active_start
        _require(self.reservations == 1 and start and report.get("start_attempted") is True,
                 "缺少多人结算凭据")
        post = report.get("post_lobby") or {}
        verified = report.get("post_rating_verified") is True
        new = _standing(key, post) if verified else None
        placing = "placement_preview" in start
        if placing:
            reason = None if (new and new["title"] == start["title"] and _int(post.get("milestone_score"))
                              and stats.get("rating_start") is None and stats.get("rating_delta") is None
                              and stats.get("rating_latest") == new["rating"]) else "首次定级未确认"
        else:
            reason = rating_guard(key, start, post if verified else {})
            reason = reason or (report.get("facts") or {}).get("guard") or report.get("rating_guard_reason")
            if not reason and report.get("phase") in ("rating_guard", "rating_loss", "guarded"):
                reason = "掉分保护"
        gain = stats.get("coins_earned")
        session_id = str(report.get("session") or f"{self.log.name}-{key}-{self.laps + 1}")
        wallet = stats.get("blue_tokens_latest"), stats.get("coins_latest")
        before = stats.get("blue_tokens_start"), stats.get("coins_start")
        income = self._credit(key, session_id, 1, wallet, gain, stats.get("coins_earned_settlement"),
                              reported_start=before)
        if new:
            self.latest[key] = new
        if self.rotation_policy == "trial_milestone" and key == "trial" and not reason and _int(post.get("milestone_score")):
            self.last_trial_score = post["milestone_score"]
        self.lifecycle = {"key": key, "state": RACE_STATE_RETURNED, "round_index": self.counts[key]}
        self.plan_items[key] = {
            "status": "protected" if reason else "settled",
            "reason": reason or "已核验结算",
            "standing": new,
            "milestone": post.get("milestone_score"),
        }
        self.record("settled", key=key, before=start, after=new, wallet=self.wallet, gain=gain, income=income,
                    delta=new["rating"] - start["rating"] if new and not placing and _int(start.get("rating")) else None,
                    reason=reason, session=report.get("session"), post_milestone=post.get("milestone_score"))
        if reason:
            self.stop_event(key, reason)

    def accept_loot(self, report, skipped):
        _require(not self.active_start and report.get("mode") == ("select" if self.preview else "race"),
                 "战利品尚未核实")
        n = report.get("rounds_settled")
        _require(_int(n) and self.reservations == n == self.lap_counts["daily_loot"], "战利品局数不符")
        if self.preview:
            check = report.get("loot_selection") or {}
            _require(not skipped and not n and _int(check.get("fuel")) and check["fuel"] > 0 and
                     check.get("car") and check.get("tickets") == 0, "战利品缺少选车凭据")
            self.check_wallet(check.get("blue"), check.get("coins"))
            self.checks["daily_loot"] = check
            self.plan_items["daily_loot"] = {
                "status": "will_run",
                "reason": "预演通过，可按现有燃油 0 票运行",
                "car": check.get("car"),
                "fuel": check.get("fuel"),
                "tickets": 0,
            }
        else:
            _require(report.get("race_in_flight") is False and skipped == (not n), "战利品仍在执行")
            if n:
                self.plan_items["daily_loot"] = {
                    "status": "settled",
                    "reason": f"已核验结算 {n} 局",
                    "rounds_settled": n,
                    "limit_reason": report.get("limit_reason"),
                }
            else:
                if report.get("balance_after") is not None:
                    self.check_wallet(*report["balance_after"])
                self.plan_items["daily_loot"] = {
                    "status": "skipped",
                    "reason": report.get("limit_reason") or "战利品暂无可用燃油",
                }
                self.lap_fuel_wait_eligible = True

    def accept_json(self, raw):
        data = json.loads(raw)
        key = self.pending
        _require(key and not self.closed and not self.done and data.get("ok") is True and
                 data.get("status") in ("completed", "skipped"), "子任务没有完成")
        skipped = data["status"] == "skipped"
        report = data["report"]
        loot = key == "daily_loot"
        _require(data["task_id"] == ("daily_loot" if loot else "multiplayer"), "子任务次序不符")
        if report.get("conflict_detections"):
            self.reconnect_used = True
        session = ((report.get("sessions") or [report.get("log_dir")])[0] if loot else report.get("session"))
        _require((session or skipped) and (not session or session not in self.sessions), "缺少或重复的任务会话")
        if session:
            self.sessions.add(session)
        self.poll_finish()
        if loot:
            self.accept_loot(report, skipped)
        else:
            self.accept_mp(key, report, skipped)
        self.record("accepted", key=key, session=Path(session).name if session else None,
                    skipped=skipped, phase=report.get("phase") or report.get("limit_reason"),
                    milestone=report.get("milestone"), counts=self.counts,
                    availability=report.get("availability"))
        self.pending = None
        self.pending_rounds = 1
        self.advance()
        if self.target_reached():
            self.done = True
        if self.score_preview and self.done:
            _require(set(self.checks) == set(_ORDER), "三项预演未齐，禁止本次满分验证")
            atomic_json(self.proof_path, dict(checked=self.now(), entries=self.checks, loot=True))
        self.save("running")
        return f"{_NAMES[key]}{self.blocked[key]}，本次不再发车" if key in self.blocked else ""

    def close(self, stop_reason=None, emergency=False):
        if self.closed:
            return
        if self.active_start and self.delivered:
            self._lock_start()
        self.closed = True
        self.protected = False
        in_flight = bool(self.pending is not None or self.active_start is not None or self.suspected_start)
        if emergency or self.emergency_reason is not None or in_flight:
            clean = False
            category = STOP_EMERGENCY
            reason = stop_reason or self.emergency_reason or (
                "suspected_start_no_resend" if self.suspected_start else "incomplete_in_flight"
            )
        elif self.finish_requested:
            clean = True
            category = STOP_GRACEFUL_FINISH
            reason = stop_reason or self.finish_reason or "finish_requested"
        elif self.done:
            if self.score_preview and set(self.checks) != set(_ORDER):
                clean = False
                category = STOP_EMERGENCY
                reason = "preview_incomplete"
            else:
                clean = True
                category, default_reason = self._preview_stop_outcome()
                reason = stop_reason or default_reason
        else:
            clean = False
            category = STOP_EMERGENCY
            reason = stop_reason or "aborted_early"

        self.stop_category = category
        self.stop_reason = reason
        self.record(
            "end",
            completed=clean,
            stop_category=category,
            stop_category_label=STOP_CATEGORY_LABELS[category],
            stop_reason=reason,
            total_settled=self.total_settled(),
            target_races=self.target_races,
            counts=self.counts,
            stopped=self.blocked,
            plan=self.plan_items,
        )
        self.save("completed" if clean else "aborted")
        # An explicit exclusion bypasses even the preview for that event. A verified
        # full milestone, in contrast, is a normal result of checking the event.
        if (clean and self.target_races is None and not self.finish_requested
                and self.duration == 7200 and self.elapsed() >= self.duration and self.laps
                and self.counts["daily_loot"] and MANUAL_SKIP_REASON not in self.blocked.values()
                and not any("未确认" in v or "不一致" in v or "不符" in v for v in self.blocked.values())):
            atomic_json(self.base / "two_hours_ok.json", dict(session=self.log.name, checked=self.now()))


def new_cycle(data_root, kind, policy, debug=False, target_races=None, finish_signal=None, reward_choices=None,
              scope="all"):
    """Chaquopy and desktop runners call this directly, never from task JSON."""
    _require(debug is True or kind not in ("test", "preview"), "此验证入口仅限调试版")
    resolved_target = None if target_races in (None, 0) else target_races
    if isinstance(reward_choices, str):
        reward_choices = action_object(reward_choices, error="动态奖励设置无效")
    cycle = BasicCycle(data_root, kind, policy, from_overlay=debug is True, target_races=resolved_target,
                       reward_choices=reward_choices, scope=scope)
    if finish_signal is not None:
        cycle.finish_fn = finish_signal.get
    return cycle


def run_basic_cycle_session(
    host,
    data_root,
    kind,
    policy="30m",
    *,
    target_races=None,
    reward_choices=None,
    scope="all",
    stop_fn=None,
    finish_fn=None,
    log_fn=None,
    sleep_fn=time.sleep,
    clock=time.monotonic,
    now=time.time,
):
    """Shared ordinary foreground runner reused by formal desktop MFA and offline dual-host tests.

    Never inherits debug full-score overrides (`preview` / `test`) or historical placement exemptions.
    """
    _require(kind in _ORDINARY_KINDS, "正式轮转仅支持普通预演或常规模式")
    cycle = BasicCycle(
        data_root,
        kind,
        policy,
        from_overlay=False,
        target_races=target_races,
        reward_choices=reward_choices,
        scope=scope,
        clock=clock,
        now=now,
    )
    emit = log_fn or (lambda _msg: None)
    is_stopping = stop_fn or (lambda: bool(getattr(getattr(host, "port", None), "stopping", lambda: False)()))
    cycle.finish_fn = finish_fn or (cycle.log / "FINISH").is_file
    cycle.desktop_dispatch = getattr(host, "desktop", False) is True
    host.context.basic_cycle = cycle
    close_reason = None
    emergency = False
    try:
        emit(f"[三项轮转] 启动 {kind}" + (f" · 目标 {target_races} 局" if target_races else "") + f" · {cycle.log.name}")
        while True:
            if is_stopping():
                cycle.emergency_stop("user_stop")
                emergency = True
                close_reason = "user_stop"
                emit("[三项轮转] [急停] 收到立即停止信号")
                break
            if cycle.poll_finish():
                emit("[三项轮转] [在途收尾] 已在任务边界停止，不再预留新局")
                break
            job = json.loads(cycle.take_json())
            if job.get("done"):
                emit(f"[三项轮转] {job['summary']}")
                break
            if "wait" in job:
                sleep_fn(min(1.0, float(job["wait"])))
                continue
            params = job["params"]
            emit(
                f"[三项轮转] 第{job['lap']}轮 · {job['task_id']}"
                + (f" · {params['event']}" if params.get("event") else "")
                + f" · {params['mode']} · {params.get('rounds', 1)}局"
            )
            result = host.run_task(job["task_id"], params)
            emit(f"[三项轮转] {result.summary}")
            if is_stopping() or result.status == "stopped":
                cycle.emergency_stop("user_stop")
                emergency = True
                close_reason = "user_stop"
                break
            if not result.ok or result.status not in ("completed", "skipped"):
                reason = str(result.stop_reason or result.status or "safety_stopped")
                cycle.record("safety_stop", status=result.status, reason=reason)
                cycle.emergency_stop(reason)
                emergency = True
                close_reason = reason
                break
            hint = cycle.accept_json(result.to_json())
            if hint:
                emit(f"[三项轮转] {hint}")
            if cycle.poll_finish():
                emit("[三项轮转] [在途收尾] 已完成当前任务，不再预留新局")
                break
    except Exception as exc:
        reason = str(exc) or type(exc).__name__
        cycle.emergency_stop(reason)
        emergency = True
        close_reason = reason
        raise
    finally:
        cycle.close(stop_reason=close_reason, emergency=emergency)
        host.context.basic_cycle = None

    ok = cycle.stop_category in (STOP_TARGET_REACHED, STOP_GRACEFUL_FINISH)
    return {
        "ok": ok,
        "session": cycle.log.name,
        "kind": cycle.kind,
        "target_races": cycle.target_races,
        "total_settled": cycle.total_settled(),
        "races": dict(cycle.counts),
        "coins": cycle.coins,
        "income": dict(cycle.income),
        "online_wallet": cycle.online_wallet(),
        "stopped": dict(cycle.blocked),
        "plan": dict(cycle.plan_items),
        "stop_category": cycle.stop_category,
        "stop_category_label": STOP_CATEGORY_LABELS.get(cycle.stop_category),
        "stop_reason": cycle.stop_reason,
        "summary": cycle.summary(),
        "summary_path": str(cycle.log / "summary.json"),
    }
