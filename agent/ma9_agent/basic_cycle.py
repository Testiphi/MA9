"""Short-lived three-task rotations. No input, device SDK or persistent permissions."""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from .account_conflict import ACCOUNT_CONFLICT_POLICIES
from .models import League
from .mp_event_pool import Event
from .mp_event_screen import CLASSIC_LIMIT, LIMITS
from .mp_stats import atomic_json
from .mp_event_screen import TRIAL_TIERS


def selection_evidence(event, row, stats, *, expected_milestone=None, final=False, unranked_preview=False,
                       placement=False):
    """Bind lobby, selection, actual detail, oil and wallet, without inferring a missing field."""
    if event not in ("classic", "trial"):
        raise ValueError("不支持此多人项目")
    lobby = row.get("lobby") or {}
    selection = row.get("selection") or {}
    card = selection.get("card") or {}
    profile = selection.get("performance") or {}
    detail = row.get("final_detail" if final else "detail_check") or {}
    tiers = [t.label for t in League] if event == "classic" else TRIAL_TIERS
    rating, score, league = lobby.get("rating"), lobby.get("milestone_score"), lobby.get("league")
    model, performance = profile.get("model"), profile.get("rating")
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
        _require(not lobby.get("unranked") and type(rating) is int and rating > 0
                 and type(score) is int and score >= 0 and league in tiers
                 and (expected_milestone is None or score == expected_milestone)
                 and league == row.get("player_league"), "未核实段位、分数、车辆详情、燃油或余额")
    if (lobby.get("on_intro_screen") is not True
            or selection.get("status") != "selected_ready" or selection.get("league") != league
            or not model or not card.get("vehicle_title")
            or type(performance) is not int or performance <= 0 or performance != detail.get("rating")
            or profile.get("rank_fallback") or row.get("weak_fallback") or row.get("lower_league_fallback")
            or detail.get("blocked_reason") or row.get("start_blocker") or row.get("purchase_guard")
            or not all(detail.get(k) is True for k in ("playable", "title_match", "touchdrive_on"))
            or type(fuel) is not int or type(capacity) is not int or not 0 < fuel <= capacity
            or type(blue) is not int or type(coins) is not int or min(blue, coins) < 0):
        raise RuntimeError("未核实段位、分数、车辆详情、燃油或余额")
    if event == "trial":
        # Regulated cars carry a catalog id, not classic's free-text name evidence.
        if (not lobby.get("title") or not card.get("vehicle_id") or detail.get("vehicle_id") != card["vehicle_id"]
                or model != card["vehicle_title"] or performance != card.get("rating")
                or not detail.get("access") or detail["access"] != card.get("access")):
            raise RuntimeError("多人中车池与详情不一致")
    else:
        measured = detail.get("performance") or {}
        if (not detail.get("model_and_rating_match") or measured.get("rank_fallback")
                or (measured.get("model"), measured.get("rating")) != (model, performance)):
            raise RuntimeError("多人上车辆名称或性能分不一致")
    return dict(title=lobby.get("title"), league=league, rating=rating, milestone=score,
                model=model, performance=performance, fuel=fuel, capacity=capacity, blue=blue, coins=coins)


_NAMES = {"classic": "多人上", "trial": "多人中", "daily_loot": "车辆战利品"}
_ORDER = tuple(_NAMES)
_HORIZONS = {"preview": 0, "check": 0, "once": 0, "regular": 7200, "test": 7200, "night": 28800}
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


def rating_guard(event, before, after):
    """Evaluate each race independently. A gain does not buy a later loss."""
    old, new = _standing(event, before or {}), _standing(event, after or {})
    if old is None or new is None:
        return "评级未确认"
    if event == "trial" and (not old["title"] or new["title"] != old["title"]):
        return "系列赛已变化"
    tiers = [t.label for t in League] if event == "classic" else TRIAL_TIERS
    if tiers.index(new["league"]) < tiers.index(old["league"]):
        return "降段保护"
    if new["rating"] < old["rating"]:
        return "掉分保护"
    return None


class BasicCycle:
    """One worker owns one in-memory schedule. Nothing loads a resumable live queue."""

    def __init__(self, data_root, kind, policy, *, from_overlay=False, clock=time.monotonic, now=time.time):
        _require(kind in _HORIZONS and policy in ACCOUNT_CONFLICT_POLICIES, "轮转参数无效")
        self.kind, self.policy = kind, policy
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
        self.pending = self.active_start = self.wallet = None
        self.initial, self.latest, self.blocked = {}, {}, {}
        self.laps = self.full_laps = self.position = self.lap_races = self.coins = 0
        self.counts = dict.fromkeys(_ORDER, 0)
        self.lap_counts = dict.fromkeys(_ORDER, 0)
        self.checks = {}
        self.placement = self.unranked_check = None
        self.sessions = set()
        self.reservations = 0
        self.loot_gain = 0
        self.wait_until = 0.
        self.reconnect_used = False
        self.done = False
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
        self.record("begin", duration=self.duration, policy=self.policy, initial=self.initial)
        self.save("running")

    def elapsed(self):
        return max(0., self.clock()-self.started, self.now()-self.wall)

    def remaining(self):
        return max(0., self.duration-self.elapsed()) if self.duration else None

    def expired(self):
        return self.closed or self.done or self.remaining() == 0

    def record(self, event, **fields):
        item = dict(event=event, elapsed=round(self.elapsed(), 3), lap=self.laps+1, **fields)
        with (self.log / "events.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(item, ensure_ascii=False) + "\n")

    def save(self, state):
        info = dict(session=self.log.name, kind=self.kind, state=state, seconds=round(self.elapsed(), 2),
                    started=self.wall, duration=self.duration, rotations=self.laps, full_rotations=self.full_laps,
                    races=self.counts, current=self.lap_counts, initial=self.initial, latest=self.latest,
                    stopped=self.blocked, wallet=self.wallet, coins=self.coins, reconnect=self.reconnect_used,
                    pending=self.pending, active_start=self.active_start)
        atomic_json(self.log / "summary.json", info)

    def check_wallet(self, blue, coins):
        pair = _wallet(blue, coins)
        if self.wallet is not None:
            _require(blue >= self.wallet[0] and coins >= self.wallet[1], "跨任务余额下降")
        self.wallet = pair

    def summary(self):
        figures = " · ".join(f"{_NAMES[k]} {n}局" for k, n in self.counts.items())
        stops = " · ".join(f"{_NAMES[k]}{v}" for k, v in self.blocked.items())
        return f"轮转{self.laps}轮 · {figures} · 金币 +{self.coins}" + (" · " + stops if stops else "")

    def take_json(self):
        _require(not self.closed and self.pending is None, "上一项尚未确认")
        while not self.expired():
            if self.wait_until > self.elapsed():
                return json.dumps({"wait": min(5., self.wait_until-self.elapsed(), self.remaining() or 5.)})
            key = _ORDER[self.position]
            if key in self.blocked:
                self.advance()
                continue
            self.pending, self.reservations, self.loot_gain = key, 0, 0
            loot = key == "daily_loot"
            mode = ("select" if loot else "preview") if self.preview else "race"
            params = dict(mode=mode, rounds=2 if loot and not self.preview else 1,
                          account_conflict_policy="stop" if self.reconnect_used else self.policy,
                          max_conflict_reconnects=1)
            if loot:
                params.update(auto_navigate=True, skip_cooldown=True)
            else:
                params.update(event=key)
            task = key if loot else "multiplayer"
            self.record("dispatch", key=key, mode=mode, rounds=params["rounds"])
            self.save("running")
            return json.dumps(dict(task_id=task, params=params, lap=self.laps+1))
        self.done = True
        return json.dumps(dict(done=True, summary=self.summary()), ensure_ascii=False)

    def advance(self):
        self.position += 1
        if self.position == len(_ORDER):
            self.record("lap", races=self.lap_counts)
            self.laps += 1
            if tuple(self.lap_counts.values()) == (1, 1, 2):
                self.full_laps += 1
            self.done = not self.duration
            if not self.done and not self.lap_races:
                self.wait_until = self.elapsed() + 180
                self.record("cooldown", seconds=180)
            self.position = self.lap_races = 0
            self.lap_counts = dict.fromkeys(_ORDER, 0)


    def stop_event(self, key, reason):
        self.blocked[key] = reason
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
                 and 0 <= self.now()-preview.wall <= 1800, "首次定级需要刚完成的未排名预演")
        self.placement = (preview.log.name, preview.unranked_check.copy(), preview.wall)

    def _reserve_placement(self, row, stats):
        sid, proof, started = self.placement
        _require(self.kind == "once" and not self.laps and not self.counts["trial"]
                 and 0 <= self.now()-started <= 1800, "首次定级授权已失效")
        initial = selection_evidence("trial", row, stats, placement=True)
        final = selection_evidence("trial", row, stats, placement=True, final=True)
        _require(initial == final and all(initial.get(k) == proof.get(k) for k in
                 ("league","rating","title","milestone","model","performance","blue","fuel","capacity")),
                 "首次定级与预演不一致")
        self.check_wallet(initial["blue"], initial["coins"])
        with (self.base / "trial_placement_used.json").open("x", encoding="utf8") as stream:
            json.dump(dict(preview=sid, worker=self.log.name, started=self.wall), stream)
        self.placement = None
        return dict(initial, placement_preview=sid)

    def authorize_mp(self, key, row, stats):
        _require(key in _LIMITS and key == self.pending and not self.preview and
                 not self.active_start and self.reservations == 0 and key not in self.blocked,
                 "轮转发车条件不符")
        if self.expired():
            return "cycle_deadline"
        lobby = row.get("lobby") or {}
        placing = key == "trial" and self.placement is not None
        if not placing and (not _standing(key, lobby) or (key == "trial" and not lobby.get("title"))):
            return self.stop_event(key, "赛前评级未确认")
        expected = _LIMITS[key] if self.protected else None
        if self.protected and lobby.get("milestone_score") != expected:
            return self.stop_event(key, "里程碑已变化")
        if not self.protected:
            _require(_int(lobby.get("milestone_score")) and lobby["milestone_score"] < _LIMITS[key],
                     "满分或里程碑未知，拒绝发车")
        if placing:
            start = self._reserve_placement(row, stats)
            standing = dict(league="未排名", rating=None, title=start["title"])
        else:
            start = selection_evidence(key, row, stats, expected_milestone=expected)
            finish = selection_evidence(key, row, stats, expected_milestone=expected, final=True)
            _require(start == finish, "发车前后两次车辆核验不一致")
            self.check_wallet(start["blue"], start["coins"])
            standing = _standing(key, start)
        if self.latest.get(key, standing) != standing:
            return self.stop_event(key, "段位、分数或系列赛与上次不符")
        self.initial.setdefault(key, standing)
        self.latest[key] = standing
        self.active_start = start
        self.delivered = False
        self.reservations = 1
        self.record("reserve", key=key, before=start)
        self.save("running")
        return None

    def send_start(self, invoke):
        """Keep the one-shot check scoped to the Start call, never to later settlement."""
        _require(self.active_start and not self.sending and not self.preview, "没有本次发车凭据")
        _require(not self.delivered and not self.expired(), "发车操作已完成或已到期")
        self.sending, self.delivered = True, False
        try:
            return invoke()
        finally:
            self.sending = False

    def permit_tap(self):
        # DevicePort may block on Pause AFTER validation. Recheck at the
        # callback which actually enters the Android input backend.
        if not self.sending:
            return True
        if self.delivered or self.expired() or not self.active_start:
            return False
        self.delivered = True
        return True

    def cancel_expired_start(self):
        _require(self.expired() and self.active_start, "无到期发车记录")
        self.active_start = None
        self.reservations -= 1
        self.record("deadline", key=self.pending)
        self.save("running")

    def authorize_loot(self, wallet, settled):
        _require(self.pending == "daily_loot" and not self.preview and self.active_start is None
                 and 0 <= settled == self.reservations < 2, "战利品发车记录不符")
        if self.expired():
            return False
        self.check_wallet(*wallet)
        self.active_start = dict(wallet=wallet, index=settled+1)
        self.delivered = False
        self.reservations += 1
        self.record("reserve", key=self.pending, before=self.active_start)
        self.save("running")
        if self.expired():
            self.cancel_expired_start()
            return False
        return True

    def count(self, key, gain):
        _require(_int(gain), "金币未确认")
        self.coins += gain
        self.counts[key] += 1
        self.lap_counts[key] += 1
        self.lap_races += 1
        self.active_start = None

    def settled_loot(self, wallet, settled, earned):
        _require(self.pending == "daily_loot" and self.active_start and
                 self.active_start["index"] == self.reservations == settled, "战利品结算记录不符")
        self.check_wallet(*wallet)
        gain = earned - self.loot_gain
        _require(_int(gain) and gain <= wallet[1] - self.active_start["wallet"][1], "战利品收益超过实收")
        self.count(self.pending, gain)
        self.loot_gain = earned
        self.record("settled", key=self.pending, index=settled, wallet=wallet, gain=gain)
        self.save("running")

    def accept_mp(self, key, report, skipped):
        stats = report.get("stats") or {}
        _require(report.get("event") == key and report.get("mode") == ("preview" if self.preview else "race"),
                 "多人任务身份不符")
        if skipped:
            _require(not self.reservations and not self.active_start and not report.get("start_attempted")
                     and stats.get("start_operations", 0) == 0, "已尝试发车，不可按跳过处理")
            if report.get("phase") == "unranked_preview":
                entry = report.get("selection_verified") or {}
                _require(self.kind == "check" and key == "trial" and entry.get("league") == "未排名"
                         and entry.get("rating") is None and entry.get("milestone") == 0
                         and entry.get("title") == Event.TRIAL.value and entry.get("model")
                         and _int(entry.get("fuel")) and entry["fuel"] > 0, "未排名预演证据不足")
                self.check_wallet(entry.get("blue"), entry.get("coins"))
                self.unranked_check = entry.copy()
                self.stop_event(key, "首局未排名，缺少赛前评级")
            if report.get("phase") in ("event_absent", "event_ended"):
                self.stop_event(key, "活动已结束或未开放")
            if self.protected and report.get("phase") == "stopped_target_reached":
                self.stop_event(key, "本期分数或里程碑已变")
            elif self.kind in ("regular", "night") and confirmed_full_skip(key, report):
                self.stop_event(key, FULL_SKIP_REASON)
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
            return
        start = self.active_start
        _require(self.reservations == 1 and start and stats.get("start_operations") == 1
                 and stats.get("matches_completed") == 1 and stats.get("balance_confidence") == "sampled"
                 and stats.get("blue_tokens_spent") == 0 and report.get("start_attempted") is True,
                 "缺少多人结算凭据")
        self.check_wallet(stats.get("blue_tokens_latest"), stats.get("coins_latest"))
        _require(_wallet(stats.get("blue_tokens_start"), stats.get("coins_start")) == (start["blue"], start["coins"])
                 and stats.get("coins_earned") == self.wallet[1] - start["coins"], "多人起止余额与收益不符")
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
        if (not placing and not reason and (stats.get("rating_delta") != new["rating"] - start["rating"]
                or stats.get("rating_start") != start["rating"] or stats.get("rating_latest") != new["rating"]
                or not _int(post.get("milestone_score")) or post["milestone_score"] < start["milestone"])):
            reason = "赛后分数不一致"
        if new:
            self.latest[key] = new
        gain = stats.get("coins_earned")
        self.count(key, gain)
        self.record("settled", key=key, before=start, after=new, wallet=self.wallet, gain=gain,
                    delta=new["rating"]-start["rating"] if new and not placing else None, reason=reason, session=report.get("session"))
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
        else:
            _require(report.get("race_in_flight") is False and report.get("rounds_requested") == 2
                     and skipped == (not n) and self.loot_gain == report.get("coins_earned"), "战利品进度不一致")
            if n:
                _require(tuple(report.get("balance_after") or ()) == self.wallet, "战利品结算余额不符")
            elif report.get("balance_after") is not None:
                self.check_wallet(*report["balance_after"])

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
        if loot:
            self.accept_loot(report, skipped)
        else:
            self.accept_mp(key, report, skipped)
        self.record("accepted", key=key, session=Path(session).name if session else None,
                    skipped=skipped, phase=report.get("phase") or report.get("limit_reason"),
                    milestone=report.get("milestone"), counts=self.counts)
        self.pending = None
        self.advance()
        if self.score_preview and self.done:
            _require(set(self.checks) == set(_ORDER), "三项预演未齐，禁止本次满分验证")
            atomic_json(self.proof_path, dict(checked=self.now(), entries=self.checks, loot=True))
        self.save("running")
        return f"{_NAMES[key]}{self.blocked[key]}，本次不再发车" if key in self.blocked else ""

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.protected = False
        clean = self.done and not self.pending and not self.active_start
        if self.score_preview:
            clean = clean and set(self.checks) == set(_ORDER)
        self.record("end", completed=clean, counts=self.counts, stopped=self.blocked)
        self.save("completed" if clean else "aborted")
        if (clean and self.duration == 7200 and self.elapsed() >= self.duration and self.laps
                and self.counts["daily_loot"] and
                not any("未确认" in v or "不一致" in v or "不符" in v for v in self.blocked.values())):
            atomic_json(self.base / "two_hours_ok.json", dict(session=self.log.name, checked=self.now()))


def new_cycle(data_root, kind, policy, debug=False):
    """Chaquopy calls this directly from the foreground worker, never from task JSON."""
    _require(debug is True or kind not in ("test", "preview"), "此验证入口仅限调试版")
    return BasicCycle(data_root, kind, policy, from_overlay=debug is True)
