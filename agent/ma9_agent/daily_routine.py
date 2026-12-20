"""End-to-end Daily Routine head/tail orchestrator and cross-mode safe handoff coordinator.

Stitches individual zero-spend welfare & event runners into a seamless daily hangup loop:
1. **Head stage** (``run_routine_head``): After wake-up, claims allowlisted free Shop packs
   (starting cooldown timers & picking up the free daily Treasure Hunt random coin) and parks
   cleanly on Home before Multiplayer / Daily Cup / Condition races begin.
2. **Safe cross-mode handoff** (``ensure_home_handoff``): Uses ``NavExplorer`` to settle any
   lingering reward reveal or sub-page and return to ``home.*`` with non-decreasing balance checks
   so back-to-back MFA queue tasks never stall on a previous mode's detail screen.
3. **Tail stage** (``run_routine_tail``): Runs after active Multiplayer / Daily races (and right
   before infinite ``车辆战利品`` coin farming) to:
   - Claim newly completed Treasure Hunt race missions (e.g. 8/8 races, 3/3 daily races), toss
     remaining existing random coins up to ``3/3``, and re-claim ``投币 3/3`` rewards;
   - Sweep newly completed ``每日目标``, ``我的俱乐部`` milestones, ``传奇通行证`` free tiers, and
     any refreshed allowlisted Shop free packs;
   - Emit a cumulative hangup digest via ``webhook_notifier`` when local Webhook push is enabled.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .device_port import as_device_port
from .free_rewards import FreeRewardsSession
from .milestone_archive import record_session_event
from .nav_index import NavExplorer
from .task_options import action_object, attachment
from .treasure_hunt import TreasureHuntSession
from .webhook_notifier import (
    RoutineSessionSnapshot,
    WebhookConfig,
    format_hangup_digest,
    send_hangup_notification,
)

DAILY_TOSS_TARGET = 3


@dataclass(frozen=True, slots=True)
class RoutineOptions:
    stage: str = "tail"  # "head" | "tail" | "full_welfare" | "push_test"
    run_treasure: bool = True
    run_free_rewards: bool = True
    send_digest: bool = True


def routine_options(context: Any, raw_param: Any) -> RoutineOptions:
    params = action_object(raw_param)
    stage = str(params.get("stage", "tail")).strip().lower()
    if stage not in ("head", "tail", "full_welfare", "push_test"):
        raise ValueError(f"unsupported routine stage: {stage}")
    cfg = attachment(context, "日常_配置_串联", required=False, keys=("run_treasure", "run_free_rewards", "send_digest"))
    return RoutineOptions(
        stage=stage,
        run_treasure=bool(cfg.get("run_treasure", params.get("run_treasure", True))),
        run_free_rewards=bool(cfg.get("run_free_rewards", params.get("run_free_rewards", True))),
        send_digest=bool(cfg.get("send_digest", params.get("send_digest", True))),
    )


def ensure_home_handoff(
    context_or_port: Any,
    root: str | Path,
    *,
    max_hops: int = 6,
    ocr_fn=None,
) -> bool:
    """Safely return from any sub-page / free reveal screen to ``home.*`` before switching modes."""
    port = as_device_port(context_or_port)
    explorer = NavExplorer(port, Path(root), ocr_fn=ocr_fn)
    obs = explorer.observe()[2]
    if obs.node_id == "reward.reveal":
        port.tap(640, 660, anchor="center", v_anchor="bottom")
        port.sleep(1.4)
        obs = explorer.observe()[2]
    if obs.is_home:
        return True
    final_obs = explorer.navigate_to("home.*", max_hops=max_hops)
    return bool(final_obs.is_home)


def run_routine_head(
    context_or_port: Any,
    root: str | Path,
    *,
    reset_session: bool = False,
    ocr_fn=None,
) -> dict[str, Any]:
    """Pre-race routine head: start/resume hangup ledger, sweep allowlisted free items, park on Home."""
    root_path = Path(root)
    snap = (
        RoutineSessionSnapshot()
        if reset_session
        else RoutineSessionSnapshot.load(root_path, stale_reset_minutes=90)
    )
    snap.bump(task="日常开局巡检")
    snap.save(root_path)

    port = as_device_port(context_or_port)
    explorer = NavExplorer(port, root_path, ocr_fn=ocr_fn)
    ensure_home_handoff(port, root_path, ocr_fn=ocr_fn)
    free_sess = FreeRewardsSession(
        explorer,
        mode="claim",
        targets=("shop", "daily_goals", "club", "pass"),
        shop_tabs=FreeRewardsSession.DEFAULT_SHOP_TABS,
    )
    rep = free_sess.run()
    ensure_home_handoff(port, root_path, ocr_fn=ocr_fn)
    return {"stage": "head", "free_rewards": rep.to_dict()}


def run_routine_tail(
    context_or_port: Any,
    root: str | Path,
    *,
    context: Any = None,
    run_treasure: bool = True,
    run_free_rewards: bool = True,
    send_digest: bool = True,
    ocr_fn=None,
    opener_fn=None,
) -> dict[str, Any]:
    """Post-race routine tail: complete daily 3-coin Treasure Hunt + sweep newly earned free rewards."""
    root_path = Path(root)
    port = as_device_port(context_or_port)
    explorer = NavExplorer(port, root_path, ocr_fn=ocr_fn)
    snap = RoutineSessionSnapshot.load(root_path, stale_reset_minutes=1440)
    snap.bump(task="日常收尾领奖")
    snap.save(root_path)

    ensure_home_handoff(port, root_path, ocr_fn=ocr_fn)

    treasure_report: dict[str, Any] | None = None
    if run_treasure and not port.stopping():
        th_sess = TreasureHuntSession(
            explorer,
            mode="run",
            daily_toss_target=DAILY_TOSS_TARGET,
            claim_shop_free=True,
        )
        treasure_report = th_sess.run().to_dict()

    free_report: dict[str, Any] | None = None
    if run_free_rewards and not port.stopping():
        ensure_home_handoff(port, root_path, ocr_fn=ocr_fn)
        free_sess = FreeRewardsSession(
            explorer,
            mode="claim",
            targets=("shop", "daily_goals", "club", "pass"),
            shop_tabs=FreeRewardsSession.DEFAULT_SHOP_TABS,
        )
        free_report = free_sess.run().to_dict()

    parked = ensure_home_handoff(port, root_path, ocr_fn=ocr_fn)
    push_result = (False, "skipped")
    if send_digest:
        body = format_hangup_digest(
            root_path,
            headline="日常赛事与福利收尾已完成",
            current_task="日常收尾领奖",
        )
        push_result = send_hangup_notification(
            root_path,
            "MA9 日常收尾简报",
            body,
            event_kind="routine_done",
            context=context,
            dedup_key="routine_tail_done",
            opener_fn=opener_fn,
        )

    return {
        "stage": "tail",
        "parked_home": parked,
        "treasure_hunt": treasure_report,
        "free_rewards": free_report,
        "webhook": {"sent": push_result[0], "reason": push_result[1]},
    }


def run_daily_routine_ticket_task(context: Any, root: Path, log: Path, opts: RoutineOptions) -> bool:
    """Ticket-workflow runner for ``通用_日常收尾入口`` writing structured evidence under ``log``."""
    import json
    from .mp_runtime import _emit_mp_gui_log
    from .player_workflow import current, gui_line, stage

    stage("赛后寻宝与免费福利收尾")
    rep = run_routine_tail(
        context,
        root,
        context=context,
        run_treasure=opts.run_treasure,
        run_free_rewards=opts.run_free_rewards,
        send_digest=opts.send_digest,
    )
    (log / "report.json").write_text(
        json.dumps(rep, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if current.get() is not None:
        th_tossed = int(((rep.get("treasure_hunt") or {}).get("tosses_performed")) or 0)
        fr = rep.get("free_rewards") or {}
        fr_claimed = (
            len(fr.get("shop_free_claimed") or ())
            + len(fr.get("daily_goals_claimed") or ())
            + int(fr.get("club_milestones_claimed") or 0)
            + int(bool(fr.get("legend_pass_claimed")))
        )
        _emit_mp_gui_log(
            context,
            gui_line("日常收尾", f"寻宝投币 {th_tossed} 次 · 免费领取 {fr_claimed} 项", level="完成"),
        )
    return True


def run_daily_routine_task(context: Any, root: Path, raw_param: Any) -> bool:
    """MFA custom action entrypoint for ``日常头尾串联`` & ``挂机推送测试``."""
    from .mp_runtime import _emit_mp_gui_log
    from .player_workflow import current, failure, gui_line, preflight, stage

    opts = routine_options(context, raw_param)
    task_title = "推送测试" if opts.stage == "push_test" else "日常收尾"
    state = dict(task=task_title, stage="启动检查")
    token = current.set(state)
    try:
        if opts.stage == "push_test":
            cfg = WebhookConfig.load(root, context=context)
            body = format_hangup_digest(root, headline="手动触发挂机推送连通性测试", current_task="推送测试")
            ok, reason = send_hangup_notification(
                root,
                "MA9 推送测试",
                body,
                event_kind="test",
                context=context,
                config=cfg,
                force=True,
            )
            if not ok:
                raise RuntimeError(f"webhook_send_failed:{reason}")
            record_session_event(root, "webhook_test", "发送推送测试成功")
            _emit_mp_gui_log(context, gui_line(task_title, "测试消息已发送", level="完成"))
            return True

        preflight(context, root, task_title)
        if opts.stage == "head":
            stage("开局领取免费福利")
            rep = run_routine_head(context, root)
            fr = rep.get("free_rewards") or {}
            claimed = (
                len(fr.get("shop_free_claimed") or ())
                + len(fr.get("daily_goals_claimed") or ())
                + int(fr.get("club_milestones_claimed") or 0)
                + int(bool(fr.get("legend_pass_claimed")))
            )
            _emit_mp_gui_log(context, gui_line("免费福利", f"开局巡检完成 · 领取 {claimed} 项", level="完成"))
            return True

        stage("赛后寻宝与免费福利收尾")
        rep = run_routine_tail(
            context,
            root,
            context=context,
            run_treasure=opts.run_treasure,
            run_free_rewards=opts.run_free_rewards,
            send_digest=opts.send_digest,
        )
        th_tossed = int(((rep.get("treasure_hunt") or {}).get("tosses_performed")) or 0)
        fr = rep.get("free_rewards") or {}
        fr_claimed = (
            len(fr.get("shop_free_claimed") or ())
            + len(fr.get("daily_goals_claimed") or ())
            + int(fr.get("club_milestones_claimed") or 0)
            + int(bool(fr.get("legend_pass_claimed")))
        )
        _emit_mp_gui_log(
            context,
            gui_line(task_title, f"寻宝投币 {th_tossed} 次 · 免费领取 {fr_claimed} 项", level="完成"),
        )
        return True
    except Exception as exc:
        failure(context, root, state, exc)
        return False
    finally:
        current.reset(token)
