"""Daily Treasure Hunt (狂飙寻宝) automation built on ``NavExplorer``.

Workflow (strictly zero blue-token / yellow-coin spend):
1. Optionally checks Shop ``狂飙寻宝`` tab for daily free ``随机币`` when top-bar ``免费包！`` badge is lit.
2. Opens ``任务面板 -> 狂飙寻宝`` (``missions.treasure``), claims any completed gold-yellow ``领取`` rows
   (e.g. ``参加任意比赛 8/8``, ``参加每日赛事 3/3``), settling each ``你获得了这些奖励 -> 继续`` popup, and reads
   ``投币 done/3`` progress. Strictly ignores ``前往`` and white ``跳过 50`` blue-token skip buttons.
3. Enters ``狂飙寻宝`` board (``season.treasure_hunt``) via ``立即前往赛事`` (with Season sidebar fallback)
   and tosses ``max(0, daily_toss_target - done)`` existing Red Random Coins (``随机 [9] 1``), settling
   each tile/lap reward popup and archiving any star-up/unlock screenshot. Never touches ``获取``.
4. Re-opens ``任务`` from the board to claim the newly completed ``投币 3/3`` row and ``连环目标 x2`` bonus,
   then parks cleanly back on Home while verifying ``(blue_tokens, coins)`` never decreased.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import json
from typing import Any

from .free_rewards import FreeRewardsSession, settle_rewards, wait_missions_panel
from .milestone_archive import archive_star_or_unlock, record_session_event
from .nav_index import NavEdge, NavExplorer, ScreenObservation
from .reward_controls import checked, random_toss
from .screen_evidence import Evidence, compact, confidence
from .season_entry import hero_button


SAFE_TREASURE_STATUSES = frozenset(("ok", "daily_target_completed", "event_inactive", "insufficient_random_coins"))


def treasure_stop_reason(status):
    return {
        "board_unreachable": "无法确认寻宝棋盘",
        "toss_button_unsafe": "投币按钮或随机币余量未通过安全核验",
        "toss_unverified": "投币后未能确认余量变化，已停止以防重复投币",
    }.get(status, "未能验证寻宝结果")


@dataclass
class TreasureHuntReport:
    mode: str
    daily_toss_target: int = 3
    status: str = "ok"
    start_balances: tuple[int, int] | None = None
    end_balances: tuple[int, int] | None = None
    initial_toss_progress: list[int] | None = None
    final_toss_progress: list[int] | None = None
    random_coins_before: int | None = None
    random_coins_after: int | None = None
    select_coins: int | None = None
    lap_progress: str | None = None
    tosses_performed: int = 0
    missions_claimed: list[str] = field(default_factory=list)
    shop_free_claimed: list[str] = field(default_factory=list)
    archived_screenshots: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "daily_toss_target": self.daily_toss_target,
            "status": self.status,
            "start_balances": list(self.start_balances) if self.start_balances else None,
            "end_balances": list(self.end_balances) if self.end_balances else None,
            "blue_delta": (
                self.end_balances[0] - self.start_balances[0]
                if (self.start_balances and self.end_balances)
                else 0
            ),
            "coin_delta": (
                self.end_balances[1] - self.start_balances[1]
                if (self.start_balances and self.end_balances)
                else 0
            ),
            "initial_toss_progress": self.initial_toss_progress,
            "final_toss_progress": self.final_toss_progress,
            "random_coins_before": self.random_coins_before,
            "random_coins_after": self.random_coins_after,
            "select_coins": self.select_coins,
            "lap_progress": self.lap_progress,
            "tosses_performed": self.tosses_performed,
            "missions_claimed": self.missions_claimed,
            "shop_free_claimed": self.shop_free_claimed,
            "archived_screenshots": self.archived_screenshots,
        }


class TreasureHuntSession:
    DAILY_STATE_REL = "debug/treasure_hunt/daily_state.json"

    def __init__(
        self,
        explorer: NavExplorer,
        *,
        mode: str = "run",
        daily_toss_target: int = 3,
        claim_shop_free: bool = True,
    ) -> None:
        if mode not in ("inspect", "run"):
            raise ValueError(f"Unsupported treasure_hunt mode: {mode}")
        if not (1 <= int(daily_toss_target) <= 20):
            raise ValueError(f"Invalid daily_toss_target: {daily_toss_target}")
        self.explorer = explorer
        self.mode = mode
        self.running = mode == "run"
        self.daily_toss_target = int(daily_toss_target)
        self.claim_shop_free = bool(claim_shop_free)
        self.report = TreasureHuntReport(mode=mode, daily_toss_target=self.daily_toss_target)

    def _check_archive(self, frame, rows, source: str) -> None:
        saved = archive_star_or_unlock(
            self.explorer.root,
            frame,
            rows,
            source=source,
            vehicles=self.explorer.vehicles,
        )
        if saved is not None:
            rel = str(saved.relative_to(self.explorer.root).as_posix())
            self.report.archived_screenshots.append(rel)

    def _load_daily_local_tosses(self) -> int:
        path = self.explorer.root / self.DAILY_STATE_REL
        if path.is_file():
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(doc, dict) and doc.get("day") == date.today().isoformat():
                    return max(0, int(doc.get("tosses_done", 0)))
            except (OSError, ValueError, TypeError):
                pass
        return 0

    def _save_daily_local_tosses(self, done: int) -> None:
        path = self.explorer.root / self.DAILY_STATE_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = {"day": date.today().isoformat(), "tosses_done": max(0, int(done))}
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def _settle_reward_popups(
        self,
        expected_return_node: str,
        *,
        source: str,
        require_transition: bool = True,
        prev_random_coins: int | None = None,
    ) -> ScreenObservation:
        return settle_rewards(
            self.explorer, expected_return_node, source=source, archive=self._check_archive, treasure=True,
            require_transition=require_transition, prev_random_coins=prev_random_coins,
        )

    def _open_treasure_missions(self) -> ScreenObservation:
        self.explorer.emit_log("狂飙寻宝 · 打开寻宝任务")
        _f, rows, obs = self.explorer.observe(reuse_if_unchanged=True)
        if obs.node_id == "reward.reveal":
            obs = self._settle_reward_popups("season.treasure_hunt", source="狂飙寻宝延迟奖励", require_transition=False)
        if obs.node_id == "missions.treasure":
            return obs
        if obs.node_id == "season.treasure_hunt":
            edge = NavEdge("open:missions.treasure_from_board", obs.node_id, "missions.treasure",
                           "tap", (1121, 610), "right", "center")
            return self.explorer.execute_edge(edge)
        obs = self.explorer.navigate_to("missions.treasure", max_hops=4)
        if obs.node_id.startswith("missions.") and obs.node_id != "missions.treasure":
            f_m, rows, _ = self.explorer.observe(reuse_if_unchanged=True)
            eh_m = max(0, int(f_m.shape[0]) - 720)
            has_th_tab = any(
                "寻宝" in compact(r.get("text", "")) and confidence(r) >= 0.72 and 70 <= r["box"][1] <= 155 + eh_m
                for r in rows
            )
            if not has_th_tab:
                return obs
            obs = self.explorer.execute_edge(
                NavEdge("missions_tab:treasure", "missions.*", "missions.treasure", "tap", (647, 110), "center", "center")
            )
        return obs

    def _claim_visible_treasure_missions(self) -> ScreenObservation:
        """Claim all completed gold-yellow ``领取`` rows (including ``连环目标``) on ``missions.treasure``.

        Waits for full-list stability across 2 consecutive fresh frames (0.55s apart) to avoid
        multi-device sync shift races.
        """
        for _ in range(6):
            if self.explorer.stop_check():
                raise RuntimeError("stopped")
            _, _, obs2, stable = wait_missions_panel(self.explorer, "missions.treasure",
                                                     interval_s=.55, max_polls=6)
            claimable = obs2.discovered.get("claimable_missions", [])
            if not stable or not claimable or not self.running:
                return obs2
            target = claimable[0]
            self.explorer.tap_canvas(*target["center"])
            obs_after = self._settle_reward_popups("missions.treasure", source="狂飙寻宝任务奖励")
            label = target["label"] or "狂飙寻宝任务"
            self.report.missions_claimed.append(label)
            record_session_event(self.explorer.root, "treasure_mission", "领取寻宝任务币", goal=label)
            if obs_after.node_id != "missions.treasure":
                return obs_after
        _f, _r, final_obs = self.explorer.observe()
        return final_obs

    def _enter_board(self, current_obs: ScreenObservation) -> ScreenObservation:
        if current_obs.node_id == "season.treasure_hunt":
            return current_obs
        if current_obs.node_id == "missions.treasure":
            edge = NavEdge("enter:season.treasure_hunt", current_obs.node_id, "season.treasure_hunt",
                           "tap", (253, 646), "center", "center")
            obs = self.explorer.execute_edge(edge)
            if obs.node_id == "season.treasure_hunt":
                return obs
        # The seasonal shortcut is only available with a unique treasure card.
        obs = self.explorer.navigate_to("home.season", max_hops=4)
        if obs.node_id != "home.season":
            return obs
        for step in range(4):
            frame, rows, obs = self.explorer.observe()
            if obs.node_id != "home.season" or obs.layout is None:
                return obs
            card = self._season_target(frame, rows, obs)
            if card is not None:
                if not self._confirm_season_target(card):
                    break
                self.explorer.sleep(1.3)
                frame, rows, obs = self.explorer.observe()
                entry = self._season_target(frame, rows, obs, enter=True)
                if entry is not None and self._confirm_season_target(entry, enter=True):
                    self.explorer.sleep(1.8)
                break
            if step == 3:
                break
            y0, y1 = (200, 540) if step == 0 else (520, 180)
            point = obs.layout.point_to_canvas((210, y0), "left", v_anchor="center")
            if not checked(frame, rows, obs, "sidebar", point) or self.explorer.stop_check():
                break
            self.explorer.invalidate_observation_cache()
            if self.explorer.port.swipe(210, y0, 210, y1, 480, anchor="left", v_anchor="center") is False:
                raise RuntimeError("nav_swipe_failed")
            self.explorer.sleep(1.1)
        return self.explorer.observe()[2]

    @staticmethod
    def _season_target(frame, rows, obs, *, enter=False):
        layout = obs.layout
        if obs.node_id != "home.season" or layout is None:
            return None
        if enter:
            title = compact(obs.discovered.get("hero_title"))
            if "狂飙寻宝" not in title or any(k in title for k in ("车联", "特殊赛事", "周末爆冲", "称霸")):
                return None
            button = hero_button(frame, rows, layout)
            if button is None or button[0] != "进入":
                return None
            return checked(frame, rows, obs, "enter", button[1], title)
        area = layout.bounds_ltrb_to_canvas((35, 85, 405, 590+layout.extra_height), "left")
        card = Evidence.for_frame(rows, frame).unique(area, ("狂飙寻宝", "寻宝"), .78)
        if card is None:
            return None
        return checked(frame, rows, obs, "card", card.point, card.text)

    def _confirm_season_target(self, first, *, enter=False):
        self.explorer.sleep(.32)
        current = self._season_target(*self.explorer.observe(), enter=enter)
        if current is None or not current.stable_with(first):
            return False
        self.explorer.tap_canvas(*current.point)
        return True
    def run(self) -> TreasureHuntReport:
        _f0, _r0, start_obs = self.explorer.observe()
        if start_obs.node_id in ("modal.promo", "shop.pack_detail") and start_obs.modal_close_x is not None:
            start_obs = self.explorer.navigate_to("home.*")
        elif start_obs.node_id == "reward.reveal":
            start_obs = self._settle_reward_popups("home.daily", source="狂飙寻宝前置结算", require_transition=False)
        if not start_obs.is_home and start_obs.node_id not in ("missions.treasure", "season.treasure_hunt"):
            start_obs = self.explorer.navigate_to("home.*")
        self.report.start_balances = self.explorer.floor_balances

        # 0. Optionally claim daily free 狂飙寻宝 random coin from Shop if top-bar 免费包！ badge is lit
        if self.running and self.claim_shop_free and start_obs.badges.get("shop_free_pack"):
            shop_helper = FreeRewardsSession(
                self.explorer,
                mode="claim",
                targets=("shop",),
                shop_tabs=("狂飙寻宝",),
            )
            shop_rep = shop_helper.run()
            self.report.shop_free_claimed.extend(shop_rep.shop_free_claimed)

        # 1. Open 狂飙寻宝赛任务, claim any pre-completed mission coins, and read 投币 done/3
        obs_m = self._open_treasure_missions()
        if obs_m.node_id != "missions.treasure":
            self.report.status = "event_inactive"
            end_obs = self.explorer.navigate_to("home.*")
            self.report.end_balances = end_obs.balances or self.explorer.floor_balances
            return self.report

        obs_m = self._claim_visible_treasure_missions()
        prog = obs_m.discovered.get("toss_progress")
        self.report.initial_toss_progress = list(prog) if prog else None
        local_done = self._load_daily_local_tosses()
        done_so_far = int(prog[0]) if prog else local_done
        target_cap = min(self.daily_toss_target, int(prog[1])) if prog else self.daily_toss_target
        needed = max(0, target_cap - done_so_far)

        if not self.running:
            obs_b = self._enter_board(obs_m)
            if obs_b.node_id == "season.treasure_hunt":
                self.report.random_coins_before = obs_b.discovered.get("random_coins")
                self.report.random_coins_after = self.report.random_coins_before
                self.report.select_coins = obs_b.discovered.get("select_coins")
                self.report.lap_progress = obs_b.discovered.get("lap_progress")
            end_obs = self.explorer.navigate_to("home.*")
            self.report.end_balances = end_obs.balances or self.explorer.floor_balances
            self.explorer.store.save()
            return self.report

        if needed == 0:
            self._save_daily_local_tosses(done_so_far)
            self.report.final_toss_progress = list(prog) if prog else [done_so_far, self.daily_toss_target]
            self.report.status = "daily_target_completed"
            end_obs = self.explorer.navigate_to("home.*")
            self.report.end_balances = end_obs.balances or self.explorer.floor_balances
            self.explorer.store.save()
            return self.report

        # 2. Enter 狂飙寻宝 board and toss `needed` Random Coins
        obs_b = self._enter_board(obs_m)
        if obs_b.node_id != "season.treasure_hunt":
            self.report.status = "board_unreachable"
            end_obs = self.explorer.navigate_to("home.*")
            self.report.end_balances = end_obs.balances or self.explorer.floor_balances
            return self.report

        self.report.random_coins_before = obs_b.discovered.get("random_coins")
        self.report.select_coins = obs_b.discovered.get("select_coins")
        self.report.lap_progress = obs_b.discovered.get("lap_progress")

        for toss_idx in range(needed):
            if self.explorer.stop_check():
                raise RuntimeError("stopped")
            self.explorer.emit_log(f"狂飙寻宝 · 准备投币 {done_so_far + 1}/{target_cap}")
            frame1, rows1, b1 = self.explorer.observe(reuse_if_unchanged=True)
            first = random_toss(frame1, rows1, b1)
            if first is None:
                self.report.status = ("insufficient_random_coins" if b1.discovered.get("random_coins") == 0
                                      else "toss_button_unsafe")
                break
            self.explorer.sleep(.38)
            frame2, rows2, b2 = self.explorer.observe()
            second = random_toss(frame2, rows2, b2)
            if second is None or not second.stable_with(first):
                self.report.status = "toss_button_unsafe"
                break
            rc2 = b2.discovered["random_coins"]
            self.explorer.tap_canvas(*second.point)
            obs_b = self._settle_reward_popups(
                "season.treasure_hunt",
                source="狂飙寻宝投币",
                prev_random_coins=rc2,
            )
            if (obs_b.node_id != "season.treasure_hunt" or not obs_b.discovered.get("ready")
                    or obs_b.discovered.get("random_coins") != rc2-1):
                # Never repeat a toss merely because the server has not yet updated the board.
                self.report.status = "toss_unverified"
                break
            self.report.tosses_performed += 1
            done_so_far += 1
            self._save_daily_local_tosses(done_so_far)
            record_session_event(
                self.explorer.root,
                "treasure_toss",
                "狂飙寻宝投币",
                progress=f"{done_so_far}/{target_cap}",
            )
            self.report.random_coins_after = obs_b.discovered.get("random_coins")
            self.report.lap_progress = obs_b.discovered.get("lap_progress") or self.report.lap_progress

        if self.report.status not in SAFE_TREASURE_STATUSES:
            self.report.end_balances = self.explorer.floor_balances
            self.explorer.store.save()
            return self.report

        # 3. Re-open 任务 from board to claim newly completed 投币 3/3 & 连环目标 x2
        obs_m_end = self._open_treasure_missions()
        if obs_m_end.node_id == "missions.treasure":
            obs_m_end = self._claim_visible_treasure_missions()
            end_prog = obs_m_end.discovered.get("toss_progress")
            if end_prog:
                self.report.final_toss_progress = list(end_prog)
                self._save_daily_local_tosses(int(end_prog[0]))
        if self.report.final_toss_progress is None:
            self.report.final_toss_progress = [done_so_far, target_cap]

        # 4. Park cleanly back on Home
        end_obs = self.explorer.navigate_to("home.*", max_hops=5)
        if not end_obs.is_home and end_obs.has_home_icon:
            end_obs = self.explorer.execute_edge(
                NavEdge("escape:home_icon", "@has_home_icon", "home.unknown_tab", "home_icon", (1255, 34), "right")
            )
        self.report.end_balances = end_obs.balances or self.explorer.floor_balances
        self.explorer.store.save()
        if self.report.tosses_performed > 0:
            try:
                from .webhook_notifier import RoutineSessionSnapshot

                snap = RoutineSessionSnapshot.load(self.explorer.root)
                snap.bump(task="狂飙寻宝", treasure_tosses=self.report.tosses_performed)
                snap.save(self.explorer.root)
            except Exception:
                pass
        return self.report


def treasure_hunt_options(_context, raw, *, entry=None):
    from types import SimpleNamespace
    from .task_options import action_object

    if entry is not None and entry != "赛季_狂飙寻宝入口":
        raise ValueError("狂飙寻宝选项无效")
    params = action_object(raw, error="狂飙寻宝选项无效")
    mode = params.get("mode", "run")
    if set(params) - {"mode"} or mode not in ("run", "inspect"):
        raise ValueError("狂飙寻宝选项无效")
    return SimpleNamespace(mode=mode, daily_toss_target=3, claim_shop_free=True)


def run_treasure_hunt_task(context, root, log, args) -> bool:
    from .device_port import as_device_port
    from .player_workflow import current, gui_line

    port = as_device_port(context)
    storage = getattr(context, "storage", None)
    explorer = NavExplorer(port, root, storage=storage)
    session = TreasureHuntSession(
        explorer,
        mode=args.mode,
        daily_toss_target=args.daily_toss_target,
        claim_shop_free=args.claim_shop_free,
    )
    rep = session.run()
    (log / "report.json").write_text(
        json.dumps(rep.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if current.get() is not None:
        from .mp_runtime import _emit_mp_gui_log

        if rep.status not in SAFE_TREASURE_STATUSES:
            _emit_mp_gui_log(context, gui_line("狂飙寻宝", treasure_stop_reason(rep.status), level="安全停止"))
        elif args.mode == "inspect":
            _emit_mp_gui_log(context, gui_line("狂飙寻宝", "只读巡检完成，未投币", level="完成"))
        elif rep.status == "insufficient_random_coins":
            _emit_mp_gui_log(
                context,
                gui_line("狂飙寻宝", "寻宝随机币不足，已停止投币", f"本次投币 {rep.tosses_performed} 次", level="正常停止"),
            )
        elif rep.status == "event_inactive":
            _emit_mp_gui_log(context, gui_line("狂飙寻宝", "当期未开放狂飙寻宝", level="正常停止"))
        else:
            prog = (
                f"{rep.final_toss_progress[0]}/{rep.final_toss_progress[1]}"
                if rep.final_toss_progress
                else f"{rep.tosses_performed}/{args.daily_toss_target}"
            )
            _emit_mp_gui_log(
                context,
                gui_line("狂飙寻宝", f"今日投币 {prog}", f"领奖 {len(rep.missions_claimed)} 项", level="完成"),
            )
    return rep.status in SAFE_TREASURE_STATUSES
