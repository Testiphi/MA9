"""Android entry point for ranked Gauntlet and unsubmitted qualification runs."""
from __future__ import annotations

from datetime import datetime
import json
import time

from .engine.ledger import LedgerError, StartBlocked
from .gauntlet_daily_fsm import GauntletDailyPolicy, GauntletScreenState, observe_gauntlet_screen
from .gauntlet_guard import DailyGuard, Halt
from .gauntlet_mobile_garage import bounded_lineup, garage_page, read_current_garage
from .gauntlet_mobile_ledger import MobileGauntletLedger, PriorGauntletStart
from .gauntlet_mobile_ranked import MobileRankedRun
from .gauntlet_runtime_hooks import AttackLineupHookState, TDRaceHookState, add_td_reserves
from .gauntlet_runtime_hooks import make_attack_lineup_hook, make_td_race_runner_hook
from .selection_runtime import frame_of, ocr_roi


_LIMIT = {"one": 1, "five": 5, "available": 5, **{str(n): n for n in range(1, 6)}}
_FORBIDDEN = frozenset({
    "refill", "refresh", "allow_coin_refresh", "refresh_per_attack", "allow_ticket_fill", "allow_submit_qualification",
    "daily_blue_tickets", "allow_auto_select_fallback", "prefer_revenge", "defense_only", "hold_for_sunday",
    "snipe_submit_now", "submit_improved_defense", "finish_at_three", "allow_purchase",
})
_TERMINAL_MENU = {
    "stop_event_ended": "赛事已结束",
    "stop_unranked": "尚未取得擂台排名",
    "stop_no_tickets": "现有对决券已用完",
    "stop_daily_done": "已完成本轮安排",
    "stop_saved_tickets": "当前没有可核验的对手，保留剩余对决券",
}


def options(opts):
    event = opts.get("event", "ranked")
    mode = opts.get("mode", "preview")
    rounds = opts.get("rounds", 1)
    raw_limit = opts.get("run_limit", str(rounds))
    limit = _LIMIT.get(raw_limit) if isinstance(raw_limit, str) else None
    if (event not in ("ranked", "qualifier") or mode not in ("preview", "race")
            or (event == "qualifier" and (mode != "race" or limit != 1))
            or type(rounds) is not int or not 1 <= rounds <= 5 or limit is None
            or ("rounds" in opts and rounds != limit) or any(opts.get(key) for key in _FORBIDDEN)):
        raise ValueError("请核对擂台模式与对决券张数。资格赛只能代跑至结果页。")
    return event, mode, limit


def _route(host, bundle, target):
    from .navigation import recover_navigation

    if not recover_navigation(host.context, bundle, target, startup="stop", menu_only=True):
        label = "车库" if target == "garage" else "擂台"
        raise Halt(f"未确认{label}入口，已保留当前画面")


def _position_index(host, catalog, log):
    from .duel_position import load_position_index

    bundle, root = host.storage.bundle_root, host.storage.data_root
    profile = root / "config/garage.json"
    if profile.is_file():
        position = load_position_index(bundle, catalog, garage_path=profile, stopping=host._stop_fn)
        if len(position.cars) >= 5:
            return position, "profile"
    io = DailyGuard(host.context, frame_of, ocr_roi, time.sleep, log / "guards")
    visible = io.read("mobile_garage_route_check")
    if not garage_page(visible.frame, visible.words):
        obs = observe_gauntlet_screen(visible.words, frame=visible.frame)
        if obs.screen not in (GauntletScreenState.UNKNOWN, GauntletScreenState.HOME_DUEL_CARD,
                              GauntletScreenState.RANKED_LOBBY, GauntletScreenState.CHALLENGE_OPPONENTS):
            raise Halt("当前擂台仍有比赛进度，请先在游戏内核对")
        _route(host, bundle, "garage")
    position = read_current_garage(io, catalog)
    return position, "visible"


def _ranked(host, policy, strategy, catalog, log, ledger, races, record):
    from .gauntlet_daily_fsm import run_gauntlet_daily_loop
    from .mea_strategy import MEAStrategyPlanner

    bundle, data = host.storage.bundle_root, host.storage.data_root
    attack = runner = mobile = None
    owned = None
    if ledger is not None:
        vehicles = json.loads((bundle / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
        position, source = _position_index(host, vehicles, log)
        owned = len(position.cars)
        record.update(garage_source=source, confirmed_cars=owned)
        if owned < 5:
            raise Halt("当前车库可确认的有油车辆不足五辆，未扣券")
        planner = MEAStrategyPlanner(strategy, respect_garage_stars=True)
        add_td_reserves(planner, bundle, vehicles, position.cars)
        lineup = AttackLineupHookState()
        attack = make_attack_lineup_hook(planner=planner, vehicle_catalog=vehicles, owned_ids=position.cars,
                                        strategy_catalog=catalog, state=lineup, position_index=position,
                                        fallback_plan=bounded_lineup if source == "visible" else None,
                                        mobile_viewport=True)
        runner = _runner(bundle, catalog, log, races, attack_state=lineup)
        mobile = MobileRankedRun(ledger)
    _route(host, bundle, "gauntlet")
    return run_gauntlet_daily_loop(
        host.context, policy, strategy_data=strategy, strategy_catalog=catalog, owned_count=owned,
        attack_lineup_hook=attack, race_runner_hook=runner, budget_root=data / "config",
        evidence_dir=log / "guards", mobile_ranked=mobile,
    )


def _runner(bundle, catalog, log, state, *, attack_state=None):
    return make_td_race_runner_hook(root=bundle, strategy_catalog=catalog,
                                    allowed_strategy_statuses=("verified_live", "scouted"),
                                    state=state, attack_state=attack_state, start_timeout_s=210.0,
                                    max_duration_s=480.0, evidence_dir=log / "guards")


def _report_ledger(record, ledger, races):
    if ledger is None:
        return
    record.update(pending_challenge=ledger.permit is not None,
                  completed_challenges=len(ledger.settled) if ledger.kind == "ranked" else 0,
                  ticket_debits=list(ledger.debits), challenges=list(ledger.settled))
    if ledger.initial_wallet is not None:
        record["coins_before"] = ledger.initial_wallet[1]
    if ledger.permit is None and ledger.last_wallet is not None:
        record["coins_after"] = ledger.last_wallet[1]
        if ledger.kind == "qualification":
            record["blue_before"], record["blue_after"] = ledger.initial_wallet[0], ledger.last_wallet[0]
    if len(ledger.debits) == 1:
        record["ticket_debit"] = ledger.debits[0]
    challenge = 0
    for race in races.summaries:
        if race.get("race_slot") == 1:
            challenge += 1
        race["challenge"] = challenge


def _ranked_outcome(record, summary):
    phase, count = summary.status, record["completed_challenges"]
    if record["pending_challenge"]:
        return False, "safety_stopped", "本轮擂台尚未核验结算，请在游戏中核对当前进度。"
    if phase in _TERMINAL_MENU:
        if count:
            return True, "completed", f"已完成 {count} 轮擂台挑战，消耗 {count} 张已有对决券。"
        return True, "skipped", _TERMINAL_MENU[phase] + "，未扣券。"
    if (record["mode"] == "preview" and summary.last_screen == "challenge_opponents"
            and summary.stop_reason == "opponent_challenge_blocked_by_policy"):
        return True, "completed", "预演完成，已停在挑战前，未扣券。"
    return False, "safety_stopped", "未能核验擂台当前画面，已安全停止。"


def run_android_gauntlet(host, opts, started):
    from .account_conflict import AccountConflictInterruption
    from .android_host import AndroidTaskResult
    from .mp_workflows import _series_catalog

    event, mode, limit = options(opts)
    qualifier = event == "qualifier"
    live = mode == "race"
    label = "擂台资格赛" if qualifier else "擂台日常"
    if host._stop_fn():
        raise RuntimeError("stop")
    if host._probe_live_account_conflict():
        raise AccountConflictInterruption("concurrent_login_detected")
    bundle, data = host.storage.bundle_root, host.storage.data_root
    log = host.storage.debug_dir / "gauntlet" / datetime.now().strftime("android-%Y%m%d-%H%M%S-%f")
    log.mkdir(parents=True)
    host._emit_log(f"[{label}] " + ("代跑五场，保留结果页" if qualifier else
                   f"最多使用 {limit} 张已有对决券" if live else "预演，停在挑战前"))
    races, history = TDRaceHookState(), []
    record = dict(mode=mode, event=event, session=log.name, refreshes=0, races=races.summaries,
                  screen=None, hold_screen=qualifier, submitted=False,
                  completed_challenges=0, pending_challenge=False, ticket_debits=[],
                  blue_before=None, blue_after=None)
    ledger = None
    try:
        catalog = _series_catalog(host.context, bundle)
        strategy = json.loads((bundle / "data/generated/duel_mea_strategy.json").read_bytes())
        if live:
            ledger = MobileGauntletLedger(data / "config", log, limit,
                                          kind="qualification" if qualifier else "ranked")
        if qualifier:
            from .gauntlet_mobile_qualifier import run_qualification

            times = run_qualification(host.context, strategy, _runner(bundle, catalog, log, races), ledger,
                                      log / "guards")
            record.update(phase="stop_hold_qualified", screen="qualification_results", reason="qualification_held",
                          qualification_times_ms=times)
            ok, status, text = True, "completed", "五场资格赛成绩已保留在结果页，请自行决定何时进组。"
        else:
            policy = GauntletDailyPolicy(mode="sandbag_daily", confirmed_only=True, ranked_attack_only=True,
                                          inspect_only=not live, allow_start_race=live, max_steps=32*limit,
                                          daily_coin_refresh_limit=0, max_coin_refresh_cost=0,
                                          claim_daily_chests=False,
                                          allow_strategy_statuses=("verified_live", "scouted"))
            summary = _ranked(host, policy, strategy, catalog, log, ledger, races, record)
            history = summary.history
            record.update(phase=summary.status, reason=summary.stop_reason, screen=summary.last_screen,
                          blue_before=summary.blue_tokens_baseline, blue_after=summary.blue_tokens_latest,
                          refreshes=summary.coin_refreshes_used)
            _report_ledger(record, ledger, races)
            ok, status, text = _ranked_outcome(record, summary)
    except Halt as exc:
        record.update(phase=exc.status, reason=exc.reason)
        if isinstance(exc, PriorGauntletStart):
            record["pending_challenge"] = True
        text = exc.reason if any("一" <= char <= "龥" for char in exc.reason) else "未能核验擂台当前画面，已安全停止。"
        ok, status = False, "safety_stopped"
    except (LedgerError, StartBlocked, OSError) as exc:
        record.update(phase="stop_safety_blocked", reason=type(exc).__name__)
        ok, status, text = False, "safety_stopped", "无法核对或保存擂台记录，已安全停止。"

    _report_ledger(record, ledger, races)
    with (log / "events.jsonl").open("x", encoding="utf-8") as out:
        for step in history:
            out.write(json.dumps(step, ensure_ascii=False, default=str) + "\n")
        out.write(json.dumps(dict(record, event="summary"), ensure_ascii=False, default=str) + "\n")
    if host._stop_fn() or record["phase"] == "stopped":
        return AndroidTaskResult(True, "gauntlet", "stopped", "已停止擂台，保留当前进度。",
                                 "stopped", time.monotonic()-started, report=record)
    if ok and record["completed_challenges"]:
        from .webhook_notifier import RoutineSessionSnapshot

        snapshot = RoutineSessionSnapshot.load(data)
        snapshot.bump(task=label, gauntlet_matches=record["completed_challenges"])
        snapshot.save(data)
    host._emit_log(f"[{label}] {text}")
    return AndroidTaskResult(ok, "gauntlet", status, text, None if ok else record["reason"],
                             time.monotonic()-started, report=record)
