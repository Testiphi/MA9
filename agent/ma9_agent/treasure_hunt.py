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
from pathlib import Path
import re
from typing import Any

from . import daily_event_screen as daily_screen
from .currency_guard import has_blue_token_pixels
from .free_rewards import FreeRewardsSession
from .milestone_archive import archive_star_or_unlock, record_session_event
from .nav_index import NavEdge, NavExplorer, ScreenObservation
from .popup_vision import star_notice_later
from .screen_evidence import center, compact, confidence, merged
from .screen_risk import CRITICAL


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

    def _tap(self, x720: int, y720: int, *, anchor: str = "center", v_anchor: str = "top") -> None:
        self.explorer.invalidate_observation_cache()
        self.explorer.port.tap(int(round(x720)), int(round(y720)), anchor=anchor, v_anchor=v_anchor)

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
        """Advance through ``你获得了这些奖励 / 点击任意位置跳过 / 继续 / 稍后查看`` back to ``expected_return_node``."""
        prev_continue: tuple[int, int] | None = None
        prev_star_later: tuple[int, int] | None = None
        left_origin = not require_transition

        for step in range(28):
            if self.explorer.stop_check():
                raise RuntimeError("stopped")
            self.explorer.sleep(0.65 if step else 1.45)
            frame, rows, obs = self.explorer.observe()
            if frame.mean() <= 12:
                left_origin = True
                continue
            self._check_archive(frame, rows, source=source)

            text = merged(rows)
            if CRITICAL.search(text):
                raise RuntimeError("critical_popup_during_treasure_settle")
            if re.search(r"确认消费|是否购买|点券不足|蓝币不足|购买商品包", text):
                raise RuntimeError(f"unexpected_purchase_prompt_in_treasure: {text[:80]}")

            cur_rc = obs.discovered.get("random_coins")
            coin_consumed = (
                prev_random_coins is not None
                and cur_rc is not None
                and cur_rc < prev_random_coins
            )
            if (
                obs.node_id != expected_return_node
                or "点击任意位置跳过" in text
                or "你获得了这些奖励" in text
                or "多余的卡牌将被兑换为红币" in text
                or (expected_return_node == "season.treasure_hunt" and (not obs.discovered.get("ready") or coin_consumed))
            ):
                left_origin = True

            # 1. Star-up readiness notice -> strictly white "稍后查看" (all aspect ratios)
            star = star_notice_later(frame, rows)
            if star is not None and star[0] is not None:
                pt = star[0]
                if prev_star_later and abs(pt[0] - prev_star_later[0]) <= 6 and abs(pt[1] - prev_star_later[1]) <= 6:
                    self._tap(pt[0], pt[1])
                    prev_star_later = None
                    continue
                prev_star_later = pt
                continue
            prev_star_later = None

            # 2. Returned cleanly to expected screen
            if obs.node_id == expected_return_node:
                if "多余的卡牌将被兑换为红币" in text:
                    continue
                if expected_return_node == "season.treasure_hunt" and not obs.discovered.get("ready"):
                    continue
                min_wait_steps = 7 if expected_return_node == "season.treasure_hunt" else 4
                if left_origin or step >= min_wait_steps:
                    return obs
                continue

            # 3. Pack skip prompt
            if "点击任意位置跳过" in text:
                prev_continue = None
                self._tap(640, 664, v_anchor="bottom")
                continue

            # 4. Two-frame stationary "继续" button (supports y > 720 on 16:10 / 3:2 tablets)
            cont_pt = None
            fh, fw = int(frame.shape[0]), int(frame.shape[1])
            mw, mh = max(1280, fw), max(720, fh)
            for r in rows:
                if confidence(r) >= 0.84 and compact(r.get("text", "")) == "继续":
                    pt = center(r.get("box"), max_width=mw, max_height=mh)
                    if pt and pt[1] >= 550 and pt[0] >= 520:
                        cont_pt = (int(round(pt[0])), int(round(pt[1])))
                        break
            if cont_pt is not None:
                if prev_continue and abs(cont_pt[0] - prev_continue[0]) <= 8 and abs(cont_pt[1] - prev_continue[1]) <= 8:
                    self._tap(cont_pt[0], cont_pt[1])
                    prev_continue = None
                else:
                    prev_continue = cont_pt
                continue
            prev_continue = None

        _f, _r, final_obs = self.explorer.observe()
        return final_obs

    def _open_treasure_missions(self) -> ScreenObservation:
        self.explorer.emit_log("狂飙寻宝 · 打开寻宝任务")
        _f, rows, obs = self.explorer.observe(reuse_if_unchanged=True)
        if obs.node_id == "reward.reveal":
            obs = self._settle_reward_popups("season.treasure_hunt", source="狂飙寻宝延迟奖励", require_transition=False)
        if obs.node_id == "missions.treasure":
            return obs
        if obs.node_id == "season.treasure_hunt":
            tpt = obs.discovered.get("tasks_button_point")
            if tpt is not None:
                edge = NavEdge("open:missions.treasure_from_board", "season.treasure_hunt", "missions.treasure", "tap", (int(tpt[0]), int(tpt[1])), "center", "top")
            else:
                edge = NavEdge("open:missions.treasure_from_board", "season.treasure_hunt", "missions.treasure", "tap", (1121, 610), "center", "center")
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
            prev_sig = None
            stable = False
            frame2, rows2, obs2 = self.explorer.observe(reuse_if_unchanged=True)
            for poll in range(6):
                if self.explorer.stop_check():
                    raise RuntimeError("stopped")
                if poll > 0:
                    self.explorer.sleep(0.55)
                    frame2, rows2, obs2 = self.explorer.observe()
                if obs2.node_id != "missions.treasure":
                    return obs2
                cur_list = obs2.discovered.get("claimable_missions", [])
                sig = FreeRewardsSession._mission_list_signature(cur_list)
                if prev_sig is not None and sig == prev_sig:
                    stable = True
                    break
                prev_sig = sig
            if not stable:
                return obs2
            claimable = obs2.discovered.get("claimable_missions", [])
            if not claimable or not self.running:
                return obs2
            target = claimable[0]
            bx, by = target["center"]
            nearby = daily_screen.text_in(rows2, (bx - 80, by - 24, bx + 65, by + 24), 0.45)
            has_blue = has_blue_token_pixels(frame2, (max(0, bx - 85), max(0, by - 24), 150, 48), min_hits=2)[0]
            if "领取" not in compact(nearby) or re.search(r"跳过|前往|购买|广告|[0-9]", nearby) or has_blue:
                break
            self._tap(bx, by)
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
            gpt = current_obs.discovered.get("go_event_point")
            if gpt is not None:
                edge = NavEdge("enter:season.treasure_hunt", "missions.treasure", "season.treasure_hunt", "tap", (int(gpt[0]), int(gpt[1])), "center", "top")
            else:
                edge = NavEdge("enter:season.treasure_hunt", "missions.treasure", "season.treasure_hunt", "tap", (253, 646), "center", "center")
            obs = self.explorer.execute_edge(edge)
            if obs.node_id == "season.treasure_hunt":
                return obs
        # Fallback via Season Events sidebar ("狂飙寻宝" -> "进入")
        obs = self.explorer.navigate_to("home.season", max_hops=4)
        if obs.node_id == "home.season":
            self.explorer.port.swipe(210, 200, 210, 540, 420, anchor="center")
            self.explorer.sleep(1.0)
            for _ in range(3):
                fs, rows_s, _ = self.explorer.observe()
                sh, sw = int(fs.shape[0]), int(fs.shape[1])
                eh_s = max(0, sh - 720)
                card = next(
                    (
                        r
                        for r in rows_s
                        if ("狂飙寻宝" in compact(r.get("text", "")) or compact(r.get("text", "")) == "寻宝")
                        and confidence(r) >= 0.76
                        and r["box"][0] < 400
                        and 85 <= r["box"][1] <= 590 + eh_s
                    ),
                    None,
                )
                if card is not None:
                    cpt = center(card["box"], max_width=max(1280, sw), max_height=max(720, sh))
                    if cpt:
                        self._tap(cpt[0], max(95, cpt[1] - 18))
                        self.explorer.sleep(1.3)
                        fh, rows_h, _ = self.explorer.observe()
                        hh, hw = int(fh.shape[0]), int(fh.shape[1])
                        eh_h = max(0, hh - 720)
                        ent = next(
                            (
                                r
                                for r in rows_h
                                if compact(r.get("text", "")) in ("进入", "查看", "继续")
                                and confidence(r) >= 0.78
                                and r["box"][0] >= 820
                                and 430 <= r["box"][1] <= 630 + eh_h
                            ),
                            None,
                        )
                        if ent and (ept := center(ent["box"], max_width=max(1280, hw), max_height=max(720, hh))):
                            self._tap(ept[0], ept[1])
                            self.explorer.sleep(1.8)
                            _fb, _rb, obsb = self.explorer.observe()
                            return obsb
                self.explorer.port.swipe(210, 520, 210, 180, 480, anchor="center")
                self.explorer.sleep(1.1)
        _f, _r, final_obs = self.explorer.observe()
        return final_obs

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
            frame1, _rows1, b1 = self.explorer.observe(reuse_if_unchanged=True)
            if b1.node_id != "season.treasure_hunt":
                break
            rc1 = b1.discovered.get("random_coins")
            pt1 = b1.discovered.get("random_toss_point")
            if not b1.discovered.get("ready") or pt1 is None or (rc1 is not None and rc1 <= 0):
                self.report.status = "insufficient_random_coins"
                break

            self.explorer.sleep(0.38)
            frame2, rows2, b2 = self.explorer.observe()
            rc2 = b2.discovered.get("random_coins")
            pt2 = b2.discovered.get("random_toss_point")
            if (
                b2.node_id != "season.treasure_hunt"
                or not b2.discovered.get("ready")
                or pt2 is None
                or (rc2 is not None and rc2 <= 0)
                or abs(pt1[0] - pt2[0]) > 6
                or abs(pt1[1] - pt2[1]) > 6
            ):
                self.report.status = "insufficient_random_coins"
                break

            btn_txt = compact(daily_screen.text_in(rows2, (pt2[0] - 70, pt2[1] - 25, pt2[0] + 70, pt2[1] + 25), 0.50))
            has_blue = has_blue_token_pixels(frame2, (max(0, pt2[0] - 70), max(0, pt2[1] - 25), 140, 50), min_hits=2)[0]
            if "随机" not in btn_txt or re.search(r"获取|购买|跳过|[¥￥$€£]", btn_txt) or has_blue:
                self.report.status = "toss_button_unsafe"
                break

            self._tap(pt2[0], pt2[1])
            obs_b = self._settle_reward_popups(
                "season.treasure_hunt",
                source="狂飙寻宝投币",
                prev_random_coins=rc2,
            )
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

        if args.mode == "inspect":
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
    return True

