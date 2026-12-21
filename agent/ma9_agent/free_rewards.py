"""Zero-spend daily free rewards automation built on ``NavExplorer`` & ``milestone_archive``.

Safely inspects and claims:
1. Shop free card packs & event free welfare gifts (gold-yellow ``免费`` buttons only;
   strictly ignores paid lime-green buttons and white ``观看广告`` buttons).
2. Daily Goals completed yellow ``领取`` rows (run after Shop free packs so ``从商店中领取卡牌包``
   is automatically claimed in the same pass).
3. Club Milestone yellow ``领取`` rewards on ``我的俱乐部`` (auto-skips unjoined accounts without
   ever entering club search).
4. Legend Pass free-tier rewards via bottom-right gold-yellow ``全部领取`` (strictly ignoring
   left ``获取`` and mid-row ``购买级别``).

Every tap requires two-frame stationary confirmation and non-decreasing ``(blue_tokens, coins)``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

import cv2

from .milestone_archive import archive_star_or_unlock, record_session_event
from .nav_index import NavEdge, NavExplorer, ScreenObservation
from .reward_controls import checked, free_pack, milestone, mission_claim, reward_control
from .screen_evidence import compact, confidence, merged, only
from .screen_risk import CRITICAL, spend_text


@dataclass
class FreeRewardsReport:
    mode: str
    status: str = "completed"
    start_balances: tuple[int, int] | None = None
    end_balances: tuple[int, int] | None = None
    shop_free_claimed: list[str] = field(default_factory=list)
    daily_goals_claimed: list[str] = field(default_factory=list)
    club_milestones_claimed: int = 0
    club_joined: bool | None = None
    legend_pass_claimed: bool = False
    skipped_targets: list[str] = field(default_factory=list)
    archived_screenshots: list[str] = field(default_factory=list)
    inspected_available: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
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
            "shop_free_claimed": self.shop_free_claimed,
            "daily_goals_claimed": self.daily_goals_claimed,
            "club_milestones_claimed": self.club_milestones_claimed,
            "club_joined": self.club_joined,
            "legend_pass_claimed": self.legend_pass_claimed,
            "skipped_targets": self.skipped_targets,
            "archived_screenshots": self.archived_screenshots,
            "inspected_available": self.inspected_available,
        }


def settle_rewards(explorer, expected, *, source, archive, treasure=False, allow_pack=False,
                   require_transition=True, prev_random_coins=None, handoff=False):
    """Shared, bounded reward loop. A blank, blocked or unrelated frame breaks a pair."""
    stealth = getattr(explorer.port, "set_overlay_stealth", None)
    hidden = bool(callable(stealth) and stealth(True))
    previous = None
    left_origin = not require_transition
    try:
        for step in range(28 if treasure else 32):
            if explorer.stop_check():
                raise RuntimeError("stopped")
            explorer.sleep(.65 if step else 1.45)
            frame, rows, obs = explorer.observe()
            if frame.mean() <= 12:
                left_origin = True
                previous = None
                continue
            if archive is not None:
                archive(frame, rows, source=source)
            text = merged(rows)
            if CRITICAL.search(text) or CRITICAL.search(spend_text(rows, frame=frame)):
                raise RuntimeError("critical_popup_during_reward_settle")
            if (re.search(r"确认消费|是否购买|点券不足|蓝币不足", text)
                    or ((treasure or obs.node_id != "shop.packs") and "购买商品包" in text)):
                raise RuntimeError("unexpected_purchase_prompt_during_reward_settle")

            on_target = obs.node_id == expected if treasure else obs.node_id.startswith(expected)
            on_board = treasure and expected == "season.treasure_hunt"
            count = obs.discovered.get("random_coins")
            busy = on_board and not obs.discovered.get("ready")
            banner = "多余的卡牌将被兑换为红币" in text
            if (not on_target or busy or banner
                    or (on_board and prev_random_coins is not None and count is not None and count < prev_random_coins)):
                left_origin = True

            current = reward_control(frame, rows, obs, allow_pack=allow_pack)
            if current is not None:
                if current.stable_with(previous):
                    explorer.tap_canvas(*current.point)
                    previous = None
                else:
                    previous = current
                continue
            previous = None
            if handoff and obs.node_id not in ("reward.reveal", "unknown"):
                return obs
            if on_target and not busy and not banner and (treasure or obs.balances is not None):
                min_wait = (7 if on_board else 4) if treasure else 3
                if left_origin or step >= min_wait:
                    return obs
        return explorer.observe()[2]
    finally:
        if hidden:
            stealth(False)


def finish_reward_handoff(explorer, obs):
    """Recover a pending reveal without granting permission for any new pack."""
    if obs.node_id != "reward.reveal":
        return obs
    return settle_rewards(explorer, "home.", source="奖励收尾", archive=None,
                          require_transition=False, handoff=True)


def wait_missions_panel(explorer, expected_node, *, interval_s=.60, max_polls=7):
    """Both mission tabs need the same complete list, geometry and safe control twice."""
    previous = None
    frame, rows, obs = explorer.observe(reuse_if_unchanged=True)
    for poll in range(max_polls):
        if explorer.stop_check():
            raise RuntimeError("stopped")
        if poll:
            explorer.sleep(interval_s)
            frame, rows, obs = explorer.observe()
        if obs.node_id != expected_node or obs.layout is None:
            return frame, rows, obs, False
        claims = obs.discovered.get("claimable_missions", [])
        signature = tuple((x // 8, y // 8, compact(c.get("label")))
                          for c in claims for x, y in (c["center"],))
        target = mission_claim(frame, rows, obs)
        if previous is not None:
            last_layout, last_list, last_target = previous
            if obs.layout == last_layout and signature == last_list:
                if not claims or (target is not None and target.stable_with(last_target)):
                    return frame, rows, obs, True
            else:
                explorer.emit_log("任务列表已刷新，等待稳定")
        previous = obs.layout, signature, target
    return frame, rows, obs, False


class FreeRewardsSession:
    # Explicit Shop free-pack tab allowlist ("车手联会" / "车联" deliberately excluded per boundary)
    DEFAULT_SHOP_TABS: tuple[str, ...] = ("卡牌包", "狂飙寻宝", "特殊赛事", "多人游戏")

    def __init__(
        self,
        explorer: NavExplorer,
        *,
        mode: str = "inspect",
        targets: tuple[str, ...] = ("shop", "daily_goals", "club", "pass"),
        shop_tabs: tuple[str, ...] | None = None,
    ) -> None:
        if mode not in ("inspect", "claim"):
            raise ValueError(f"Unsupported free_rewards mode: {mode}")
        self.explorer = explorer
        self.mode = mode
        self.claiming = mode == "claim"
        self.targets = tuple(targets)
        self.allowed_shop_tabs = tuple(shop_tabs) if shop_tabs is not None else self.DEFAULT_SHOP_TABS
        self.report = FreeRewardsReport(mode=mode)

    def _swipe_720p(
        self,
        _frame,
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        duration_ms: int = 500,
        *,
        anchor: str = "center",
    ) -> None:
        self.explorer.invalidate_observation_cache()
        if self.explorer.stop_check():
            raise RuntimeError("stopped")
        if self.explorer.port.swipe(x0, y0, x1, y1, duration_ms, anchor=anchor) is False:
            raise RuntimeError("nav_swipe_failed")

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

    def _settle_pack_opening(self, expected_return_prefix: str, *, source: str) -> ScreenObservation:
        return settle_rewards(self.explorer, expected_return_prefix, source=source, archive=self._check_archive,
                              allow_pack=self.claiming and expected_return_prefix == "shop.packs")

    def _claim_visible_shop_free_on_tab(self, tab_title: str, *, expect_free: bool = False) -> int:
        """Claim all verified gold-yellow ``免费`` buttons on the active Shop tab.

        Uses controlled half-viewport drags (480px over 680ms) so Unity ScrollRect inertial
        fling never overshoots narrow (~280px) ``免费`` cards on wide tabs like ``多人游戏``.
        """
        claimed_here = 0
        swipes_done = 0
        back_swipes_done = 0
        max_swipes = 2 if tab_title == "卡牌包" else 6
        while swipes_done <= max_swipes and claimed_here < 6:
            if self.explorer.stop_check():
                raise RuntimeError("stopped")
            frame1, rows1, obs1 = self.explorer.observe(reuse_if_unchanged=True)
            if obs1.node_id != "shop.packs":
                break
            active_now = str(obs1.discovered.get("active_tab") or "")
            if (tab_title not in self.allowed_shop_tabs or tab_title != active_now
                    or "车手联会" in active_now or "车联" in active_now):
                break
            free_btns = obs1.discovered.get("free_buttons", [])
            if free_btns:
                if not self.claiming:
                    self.report.inspected_available.setdefault("shop_free_tabs", []).append(
                        {"tab": tab_title, "count": len(free_btns)}
                    )
                    return len(free_btns)
                first = free_pack(frame1, rows1, obs1, tab_title, self.allowed_shop_tabs)
                if first is None:
                    break
                self.explorer.sleep(.38)
                frame2, rows2, obs2 = self.explorer.observe()
                second = free_pack(frame2, rows2, obs2, tab_title, self.allowed_shop_tabs)
                if second is None or not second.stable_with(first):
                    break
                bx, by = second.point
                self.explorer.emit_log(f"商店 · 领取 {tab_title} 免费包")
                self.explorer.tap_canvas(bx, by)
                self._settle_pack_opening("shop.packs", source=f"商店免费包:{tab_title}")
                label = f"{tab_title}:免费包"
                self.report.shop_free_claimed.append(label)
                record_session_event(self.explorer.root, "free_pack", "领取免费包", tab=tab_title)
                claimed_here += 1
                continue

            # If "免费福利" divider is already visible near the right edge, nudge gently (300px) to center it
            divider_near_right = any(
                "免费福利" in compact(r.get("text", ""))
                and confidence(r) >= 0.70
                and (r.get("box") or [0])[0] >= obs1.layout.x_to_canvas(880, "right")
                for r in rows1
            )
            if swipes_done >= max_swipes:
                break
            self.explorer.emit_log(f"商店 · 慢速滑动查看 {tab_title}")
            fh, fw = int(frame1.shape[0]), int(frame1.shape[1])
            left = round(obs1.layout.x_to_canvas(260, "left"))
            right = round(obs1.layout.x_to_canvas(1260, "right"))
            before_crop = frame1[200:fh-40, left:right].copy()
            if divider_near_right:
                self._swipe_720p(frame1, 960, 295, 660, 295, 560)
            else:
                # Controlled half-viewport drag (480px over 680ms) prevents ScrollRect fling overshoot
                self._swipe_720p(frame1, 1040, 295, 560, 295, 680)
            self.explorer.sleep(0.95)
            swipes_done += 1
            frame_after, _rows_after, obs_after = self.explorer.observe()
            if (obs_after.node_id != "shop.packs" or obs_after.layout != obs1.layout
                    or obs_after.discovered.get("active_tab") != tab_title):
                break
            if not obs_after.discovered.get("free_buttons") and frame_after.shape == frame1.shape:
                after_crop = frame_after[200:fh-40, left:right]
                if float(cv2.absdiff(before_crop, after_crop).mean()) < 3.0:
                    # Hit right end: if this tab was flagged with a free badge and nothing claimed yet,
                    # do up to 2 controlled back-drags in case the card was already scrolled off the left edge.
                    if expect_free and claimed_here == 0 and back_swipes_done < 2:
                        self.explorer.emit_log(f"商店 · 回滑复查 {tab_title}")
                        self._swipe_720p(frame_after, 480, 295, 960, 295, 680)
                        self.explorer.sleep(0.95)
                        back_swipes_done += 1
                        continue
                    break
        return claimed_here

    def process_shop_free_packs(self) -> None:
        self.explorer.emit_log("免费福利 · 检查商店免费包")
        _f, _r, obs = self.explorer.observe(reuse_if_unchanged=True)
        # If already on shop.packs, stay directly on Shop instead of bouncing out to Home and back!
        if obs.node_id != "shop.packs":
            obs = self.explorer.navigate_to("shop.packs")
        if obs.node_id != "shop.packs":
            self.report.skipped_targets.append("shop")
            self.explorer.emit_log("商店 · 无法进入商店，安全跳过")
            return

        visited_tabs: set[str] = set()
        # 0. Handle game's auto-jump landing tab (e.g. entering Shop auto-jumps straight to 狂飙寻宝 free dice tab!)
        landing_tab = str(obs.discovered.get("active_tab") or "")
        if landing_tab and "车手联会" not in landing_tab and "车联" not in landing_tab:
            if landing_tab in self.allowed_shop_tabs:
                visited_tabs.add(landing_tab)
                landing_has_badge = any(
                    t["title"] == landing_tab and t.get("yellow_badge")
                    for t in obs.discovered.get("shop_tabs", [])
                )
                self.explorer.emit_log(f"商店 · 优先检查当前分类 {landing_tab}")
                self._claim_visible_shop_free_on_tab(landing_tab, expect_free=landing_has_badge)

        for sidebar_pass in range(2):
            frame, _rows, obs = self.explorer.observe(reuse_if_unchanged=True)
            if obs.node_id != "shop.packs":
                break
            shop_badge_lit = bool(obs.badges.get("shop_free_pack"))
            candidate_tabs = [
                t
                for t in obs.discovered.get("shop_tabs", [])
                if t["title"] not in visited_tabs
                and t["title"] in self.allowed_shop_tabs
                and (
                    t.get("yellow_badge")
                    or t["title"] == "卡牌包"
                    or shop_badge_lit
                    or t.get("active")
                    or len(self.allowed_shop_tabs) == 1
                )
            ]
            for tab in candidate_tabs:
                title = tab["title"]
                has_badge = bool(tab.get("yellow_badge"))
                visited_tabs.add(title)
                # Re-locate tab in live frame before tapping left sidebar
                f_cur, _r_cur, obs_cur = self.explorer.observe(reuse_if_unchanged=True)
                if obs_cur.node_id != "shop.packs":
                    break
                live_tab = only(t for t in obs_cur.discovered.get("shop_tabs", []) if t["title"] == title)
                if live_tab is None:
                    continue
                if str(obs_cur.discovered.get("active_tab") or "") != title:
                    first = checked(f_cur, _r_cur, obs_cur, "tab", live_tab["center"], title)
                    if first is None:
                        continue
                    self.explorer.sleep(.32)
                    frame2, rows2, obs2 = self.explorer.observe()
                    next_tab = only(t for t in obs2.discovered.get("shop_tabs", []) if t["title"] == title)
                    second = next_tab and checked(frame2, rows2, obs2, "tab", next_tab["center"], title)
                    if not second or not second.stable_with(first):
                        continue
                    self.explorer.emit_log(f"商店 · 切换分类 {title}")
                    self.explorer.tap_canvas(*second.point)
                    self.explorer.sleep(0.95)
                self._claim_visible_shop_free_on_tab(title, expect_free=has_badge or shop_badge_lit)

            if sidebar_pass == 0 and any(t not in visited_tabs for t in self.allowed_shop_tabs):
                f_scroll, _, obs_scroll = self.explorer.observe(reuse_if_unchanged=True)
                if obs_scroll.node_id == "shop.packs":
                    self.explorer.emit_log("商店 · 下滑检查其余免费分类")
                    self._swipe_720p(f_scroll, 105, 560, 105, 210, 460, anchor="left")
                    self.explorer.sleep(0.95)

        self.explorer.navigate_to("home.*")

    def process_daily_goals(self) -> None:
        self.explorer.emit_log("免费福利 · 检查每日目标")
        obs = self.explorer.navigate_to("missions.daily_goals")
        if not obs.node_id.startswith("missions."):
            self.report.skipped_targets.append("daily_goals")
            self.explorer.emit_log("每日目标 · 未进入任务面板，安全跳过")
            return
        if obs.node_id != "missions.daily_goals" and not self.explorer.last_nav_aborted:
            obs = self.explorer.execute_edge(
                NavEdge("missions_tab:daily_goals", "missions.*", "missions.daily_goals", "tap", (311, 110), "center", "center")
            )
        if obs.node_id != "missions.daily_goals":
            self.report.skipped_targets.append("daily_goals")
            self.explorer.emit_log(f"每日目标 · 无法切至目标页签（当前 {obs.node_id}），安全跳过")
            self.explorer.navigate_to("home.*")
            return

        for _ in range(7):
            frame2, rows2, obs2, stable = wait_missions_panel(self.explorer, "missions.daily_goals")
            if obs2.node_id != "missions.daily_goals":
                break
            if not stable:
                self.explorer.emit_log("每日目标 · 列表同步尚未稳定，安全跳过不误点")
                break
            claimable = obs2.discovered.get("claimable_missions", [])
            if not claimable:
                break
            if not self.claiming:
                self.report.inspected_available["daily_goals"] = [c["label"] for c in claimable]
                break
            target = claimable[0]
            bx, by = target["center"]
            self.explorer.emit_log("每日目标 · 点击领取")
            self.explorer.tap_canvas(bx, by)
            self.explorer.sleep(1.0)
            # Check if claiming triggered the combo daily pack reveal
            _fa, _ra, obsa = self.explorer.observe()
            if obsa.node_id == "reward.reveal":
                self._settle_pack_opening("missions.", source="每日目标礼包")
            goal_label = target["label"] or "每日目标"
            self.report.daily_goals_claimed.append(goal_label)
            record_session_event(self.explorer.root, "daily_goal", "领取每日目标", goal=goal_label)

        self.explorer.navigate_to("home.*")

    def process_club_milestone(self) -> None:
        self.explorer.emit_log("免费福利 · 检查俱乐部里程碑")
        obs = self.explorer.navigate_to("home.club")
        if obs.node_id != "home.club":
            self.report.skipped_targets.append("club")
            self.explorer.emit_log("俱乐部 · 无法进入俱乐部页，安全跳过")
            return
        joined = obs.discovered.get("club_joined")
        self.report.club_joined = joined
        if not joined:
            # Auto-skip unjoined accounts cleanly without searching clubs!
            return

        for _ in range(5):
            frame1, rows1, obs1 = self.explorer.observe(reuse_if_unchanged=True)
            if obs1.node_id != "home.club":
                break
            pt1 = obs1.discovered.get("club_milestone_point")
            if not pt1:
                break
            if not self.claiming:
                self.report.inspected_available["club_milestone_ready"] = True
                break
            first = milestone(frame1, rows1, obs1)
            if first is None:
                break
            self.explorer.sleep(.38)
            second = milestone(*self.explorer.observe())
            if second is None or not second.stable_with(first):
                break
            self.explorer.emit_log("俱乐部 · 领取里程碑")
            self.explorer.tap_canvas(*second.point)
            self._settle_pack_opening("home.club", source="俱乐部里程碑")
            self.report.club_milestones_claimed += 1
            record_session_event(self.explorer.root, "club_milestone", "领取俱乐部里程碑")

    def process_legend_pass_free(self) -> None:
        self.explorer.emit_log("免费福利 · 检查传奇通行证")
        obs = self.explorer.navigate_to("pass.rewards")
        if obs.node_id != "pass.rewards":
            self.report.skipped_targets.append("pass")
            self.explorer.emit_log("传奇通行证 · 无法进入奖励页，安全跳过")
            self.explorer.navigate_to("home.*")
            return
        pt1 = obs.discovered.get("claim_all_point")
        if pt1:
            if not self.claiming:
                self.report.inspected_available["legend_pass_claim_all"] = True
            else:
                first = milestone(*self.explorer.observe(reuse_if_unchanged=True))
                if first is not None and first.page == "pass.rewards":
                    self.explorer.sleep(.38)
                    second = milestone(*self.explorer.observe())
                    if second is not None and second.stable_with(first):
                        self.explorer.tap_canvas(*second.point)
                        self._settle_pack_opening("pass.rewards", source="传奇通行证免费奖励")
                        self.report.legend_pass_claimed = True
                        record_session_event(self.explorer.root, "legend_pass", "领取通行证免费奖励")
        self.explorer.navigate_to("home.*")

    def _should_abort_session(self) -> bool:
        if self.explorer.total_edges_executed >= self.explorer.max_total_edges:
            self.report.status = "step_limit_stopped"
            self.explorer.emit_log("免费福利 · 已达安全步数上限，自动结束防循环")
            return True
        if len(self.report.skipped_targets) >= 2 and self.explorer.last_nav_aborted:
            _f, _r, cur = self.explorer.observe(reuse_if_unchanged=True)
            if not cur.is_home:
                self.report.status = "nav_stalled"
                self.explorer.emit_log("免费福利 · 连续导航受阻，安全终止避免往返循环")
                return True
        return False

    def run(self) -> FreeRewardsReport:
        _f, _r, start_obs = self.explorer.observe()
        start_obs = finish_reward_handoff(self.explorer, start_obs)
        if start_obs.node_id == "reward.reveal":
            self.report.status = "nav_stalled"
            return self.report
        if start_obs.node_id == "modal.promo" and start_obs.modal_close_x is not None:
            start_obs = self.explorer.navigate_to("home.*")
        self.report.start_balances = self.explorer.floor_balances

        stage_handlers = (
            ("shop", self.process_shop_free_packs),
            ("daily_goals", self.process_daily_goals),
            ("club", self.process_club_milestone),
            ("pass", self.process_legend_pass_free),
        )
        for name, handler in stage_handlers:
            if name not in self.targets:
                continue
            handler()
            if self._should_abort_session():
                break

        if self.report.status == "completed":
            end_obs = self.explorer.navigate_to("home.*")
        else:
            _fe, _re, end_obs = self.explorer.observe(reuse_if_unchanged=True)
        self.report.end_balances = end_obs.balances or self.explorer.floor_balances
        self.explorer.store.save()
        total_claimed = (
            len(self.report.shop_free_claimed)
            + len(self.report.daily_goals_claimed)
            + int(self.report.club_milestones_claimed)
            + int(bool(self.report.legend_pass_claimed))
        )
        try:
            from .webhook_notifier import RoutineSessionSnapshot

            snap = RoutineSessionSnapshot.load(self.explorer.root)
            snap.bump(task="免费福利", free_packs=total_claimed)
            snap.save(self.explorer.root)
        except Exception:
            pass
        return self.report


def free_rewards_options(_context, raw, *, entry=None):
    from types import SimpleNamespace
    from .task_options import action_object

    if entry is not None and entry != "通用_免费福利入口":
        raise ValueError("免费福利选项无效")
    params = action_object(raw, error="免费福利选项无效")
    mode = params.get("mode", "claim")
    if set(params) - {"mode"} or mode not in ("claim", "inspect"):
        raise ValueError("免费福利选项无效")
    return SimpleNamespace(mode=mode, targets=("shop", "daily_goals", "club", "pass"))


def run_free_rewards_task(context, root, log, args) -> bool:
    import json
    from .device_port import as_device_port
    from .player_workflow import current, gui_line

    port = as_device_port(context)
    storage = getattr(context, "storage", None)
    explorer = NavExplorer(port, root, storage=storage)
    session = FreeRewardsSession(explorer, mode=args.mode, targets=args.targets)
    rep = session.run()
    if not port.stopping() and rep.status == "completed":
        cur_obs = finish_reward_handoff(explorer, explorer.observe(reuse_if_unchanged=True)[2])
        if cur_obs.node_id == "reward.reveal":
            rep.status = "nav_stalled"
        elif not cur_obs.is_home:
            explorer.navigate_to("home.*", max_hops=6)
    (log / "report.json").write_text(
        json.dumps(rep.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if current.get() is not None:
        from .mp_runtime import _emit_mp_gui_log

        if rep.status != "completed":
            _emit_mp_gui_log(context, gui_line("免费福利", "导航受阻，已停止领取", level="安全停止"))
        elif args.mode == "inspect":
            _emit_mp_gui_log(context, gui_line("免费福利", "只读巡检完成，未领取", level="完成"))
        else:
            detail = (
                f"商店 {len(rep.shop_free_claimed)} · 目标 {len(rep.daily_goals_claimed)} · "
                f"俱乐部 {rep.club_milestones_claimed} · 通行证 {int(rep.legend_pass_claimed)}"
            )
            _emit_mp_gui_log(context, gui_line("免费福利", "本轮免费项已检查", detail, level="完成"))
    return rep.status == "completed"

