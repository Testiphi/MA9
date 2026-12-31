"""Inspect and claim free rewards with two-frame verification and confirmed return pages."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import time
from typing import Any

import cv2

from .currency_guard import is_forbidden_purchase_visual
from .milestone_archive import archive_star_or_unlock, record_session_event
from .nav_index import NavExplorer, ScreenObservation
from .reward_controls import checked, free_pack, milestone, mission_claim, reward_control
from .screen_evidence import compact, confidence, merged, only
from .screen_risk import CRITICAL, spend_text
from .viewport import REF_HEIGHT, REF_WIDTH


@dataclass
class FreeRewardsReport:
    mode: str
    status: str = "completed"
    start_balances: tuple[int, int] | None = None
    end_balances: tuple[int, int] | None = None
    shop_free_claimed: list[str] = field(default_factory=list)
    daily_goals_claimed: list[str] = field(default_factory=list)
    club_milestones_claimed: int = 0
    daily_events_claimed: int = 0
    club_joined: bool | None = None
    legend_pass_claimed: bool = False
    skipped_targets: list[str] = field(default_factory=list)
    archived_screenshots: list[str] = field(default_factory=list)
    inspected_available: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        start, end = self.start_balances, self.end_balances
        return dict(vars(self), start_balances=list(start) if start else None, end_balances=list(end) if end else None,
                    blue_delta=end[0]-start[0] if start and end else 0, coin_delta=end[1]-start[1] if start and end else 0)


def save_pack_snapshot(data_root, frame):
    """Only the masked copy may reach the encoder. Rotate our files before writing."""
    if not isinstance(data_root, (str, Path)):
        return
    try:
        folder = Path(data_root) / "pack_snapshots"
        folder.mkdir(parents=True, exist_ok=True)
        masked = frame.copy()
        masked[:round(len(frame)*.14)] = 0
        ok, data = cv2.imencode(".jpg", masked, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if ok:
            for old in sorted(folder.glob("pack-*.jpg"))[:-29]:
                old.unlink()
            (folder / f"pack-{time.time_ns():020d}.jpg").write_bytes(data.tobytes())
    except (OSError, cv2.error):
        pass  # Optional snapshots must not interrupt reward settlement.


class _RewardStalled(RuntimeError):
    """Stop the session before counting an unconfirmed reward."""


def settle_rewards(explorer, expected, *, source, archive, treasure=False, allow_pack=False,
                   require_transition=True, prev_random_coins=None, handoff=False, snapshot_root=None):
    """Shared, bounded reward loop. A blank, blocked or unrelated frame breaks a pair."""
    stealth = getattr(explorer.port, "set_overlay_stealth", None)
    hidden = bool(callable(stealth) and stealth(True))
    previous = thumb = None
    left_origin, claimed = not require_transition, False
    try:
        for step in range(28 if treasure else 32):
            if explorer.stop_check():
                raise RuntimeError("已停止领取奖励")
            explorer.sleep(.65 if step else 1.45)
            frame, rows, obs = explorer.observe()
            if frame.mean() <= 12:
                left_origin = True
                previous = thumb = None
                continue
            if archive is not None:
                archive(frame, rows, source=source)
            text = merged(rows)
            cues = text + "|" + spend_text(rows, frame=frame)
            if CRITICAL.search(cues):
                raise RuntimeError("领取奖励时遇到账号或网络提示，已停止操作")
            # The shelf can fade in before its top bar. Do not tap while it is unknown.
            shelf = obs.node_id in ("shop.packs", "shop.pack_detail")
            fading = (expected == "shop.packs" or handoff) and not shelf and (
                obs.node_id == "unknown" or "购买商品包" in cues)
            if (is_forbidden_purchase_visual(frame)
                    or re.search(r"确认购买|确定购买|确认消费|是否购买|点券不足|蓝币不足|支付密码|收银台", cues)
                    or "购买商品包" in cues and (
                        treasure or not (shelf or fading) or re.search("确认|确定|取消|是否|付款|支付", cues))):
                raise RuntimeError("领取奖励时出现购买或支付提示，已停止操作")

            on_target = obs.node_id == expected if treasure else obs.node_id.startswith(expected)
            on_board = treasure and expected == "season.treasure_hunt"
            count = obs.discovered.get("random_coins")
            busy = on_board and not obs.discovered.get("ready")
            banner = "多余的卡牌将被兑换为红币" in text
            if (not on_target or busy or banner
                    or (on_board and prev_random_coins is not None and count is not None and count < prev_random_coins)):
                left_origin = True

            current = None if fading else reward_control(frame, rows, obs, allow_pack=allow_pack)
            revealed = obs.node_id == "reward.reveal" and not fading
            claimed |= revealed
            reveal = snapshot_root is not None and revealed
            sample = cv2.resize(frame, (96, 54), interpolation=cv2.INTER_AREA) if reveal else None
            if current is not None and current.stable_with(previous):
                explorer.tap_canvas(*current.point)
                claimed |= current.kind == "pack"
                previous = None
            else:
                previous = current
            if reveal and thumb is not None and cv2.absdiff(sample, thumb).mean() < 2:
                save_pack_snapshot(snapshot_root, frame)
                snapshot_root = None
            thumb = sample
            if current is not None:
                continue
            if handoff and obs.node_id not in ("reward.reveal", "unknown"):
                return obs
            if on_target and not busy and not banner:
                min_wait = (7 if on_board else 4) if treasure else 3
                if left_origin or step >= min_wait:
                    if allow_pack:
                        obs.discovered["pack_claimed"] = claimed
                    return obs
        # A final unchecked capture must not turn a timeout into a successful claim.
        return explorer.observe()[2] if treasure else ScreenObservation("unknown")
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
            raise RuntimeError("已停止领取奖励")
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
        shop_tabs: tuple[str, ...] | None = None, save_pack_snapshots: bool = True,
    ) -> None:
        if mode not in ("inspect", "claim"):
            raise ValueError("免费福利模式无效")
        self.explorer = explorer
        self.save_pack_snapshots = save_pack_snapshots
        self.mode = mode
        self.claiming = mode == "claim"
        self.targets = tuple(targets)
        self.allowed_shop_tabs = tuple(shop_tabs) if shop_tabs is not None else self.DEFAULT_SHOP_TABS
        self.report = FreeRewardsReport(mode=mode)
        self.handoff_blocked = False

    def _swipe(self, x0, y0, x1, y1, duration_ms, *, anchor="center"):
        x0, x1 = round(x0*REF_WIDTH), round(x1*REF_WIDTH)
        y0, y1 = round(y0*REF_HEIGHT), round(y1*REF_HEIGHT)
        self.explorer.invalidate_observation_cache()
        if self.explorer.stop_check():
            raise RuntimeError("已停止领取奖励")
        if self.explorer.port.swipe(x0, y0, x1, y1, duration_ms, anchor=anchor) is False:
            raise RuntimeError("商店滑动失败，已停止操作")

    def _check_archive(self, frame, rows, source: str) -> None:
        saved = archive_star_or_unlock(self.explorer.root, frame, rows, source=source, vehicles=self.explorer.vehicles)
        if saved is not None:
            rel = str(saved.relative_to(self.explorer.root).as_posix())
            self.report.archived_screenshots.append(rel)

    def _settle_pack_opening(self, expected_return_prefix: str, *, source: str) -> ScreenObservation:
        pack = self.claiming and expected_return_prefix == "shop.packs"
        obs = settle_rewards(self.explorer, expected_return_prefix, source=source, archive=self._check_archive,
                             allow_pack=pack, snapshot_root=self.explorer.root if pack and self.save_pack_snapshots else None)
        if not obs.node_id.startswith(expected_return_prefix):
            self.report.status = "nav_stalled"
            self.handoff_blocked = True
            raise _RewardStalled(f"{source} · 未确认奖励结算完成，已停止领取")
        return obs

    @staticmethod
    def _eligible(tab):
        return tab["title"] == "卡牌包" or tab.get("yellow_badge") is True

    @staticmethod
    def _has_badge(obs, title):
        return any(t["title"] == title and t.get("yellow_badge") is True
                   for t in obs.discovered.get("shop_tabs", []))

    def _marked(self, obs, title):
        return title == "卡牌包" or self._has_badge(obs, title)

    def _claim_visible_shop_free_on_tab(self, tab_title: str, *, expect_free: bool = False) -> int:
        """Limit drags in both directions together to avoid a long search on stale badges."""
        claimed_here = swipes_done = 0
        max_swipes = 2 if tab_title == "卡牌包" else 3
        while swipes_done <= max_swipes and claimed_here < 6:
            if self.explorer.stop_check():
                raise RuntimeError("已停止领取奖励")
            frame1, rows1, obs1 = self.explorer.observe(reuse_if_unchanged=True)
            if obs1.node_id != "shop.packs":
                break
            active_now = str(obs1.discovered.get("active_tab") or "")
            if (tab_title not in self.allowed_shop_tabs or tab_title != active_now
                    or "车手联会" in active_now or "车联" in active_now or not self._marked(obs1, tab_title)):
                break
            free_btns = obs1.discovered.get("free_buttons", [])
            if free_btns:
                if not self.claiming:
                    tabs = self.report.inspected_available.setdefault("shop_free_tabs", [])
                    tabs.append({"tab": tab_title, "count": len(free_btns)})
                    return len(free_btns)
                first = free_pack(frame1, rows1, obs1, tab_title, self.allowed_shop_tabs)
                if first is None:
                    break
                self.explorer.sleep(.38)
                frame2, rows2, obs2 = self.explorer.observe()
                second = free_pack(frame2, rows2, obs2, tab_title, self.allowed_shop_tabs)
                if not self._marked(obs2, tab_title) or second is None or not second.stable_with(first):
                    break
                bx, by = second.point
                self.explorer.emit_log(f"商店 · 领取 {tab_title} 免费包")
                self.explorer.tap_canvas(bx, by)
                shelf = self._settle_pack_opening("shop.packs", source=f"商店免费包:{tab_title}")
                if not shelf.discovered.get("pack_claimed"):
                    break
                label = f"{tab_title}:免费包"
                self.report.shop_free_claimed.append(label)
                record_session_event(self.explorer.root, "free_pack", "领取免费包", tab=tab_title)
                claimed_here += 1
                continue

            layout = obs1.layout
            if not layout or swipes_done >= max_swipes:
                break
            divider_near_right = any(
                "免费福利" in compact(r.get("text", ""))
                and confidence(r) >= 0.70
                and (r.get("box") or [0])[0] >= layout.active_right - .31*REF_WIDTH
                for r in rows1
            )
            self.explorer.emit_log(f"商店 · 慢速滑动查看 {tab_title}")
            left = round(layout.active_left + .205*REF_WIDTH)
            right = round(layout.active_right - .016*REF_WIDTH)
            top, bottom = round(.28*len(frame1)), round(.945*len(frame1))
            before_crop = frame1[top:bottom, left:right].copy()
            if divider_near_right:
                self._swipe(.75, .41, .516, .41, 560)
            else:
                self._swipe(.8125, .41, .4375, .41, 680)
            self.explorer.sleep(0.95)
            swipes_done += 1
            frame_after, _rows_after, obs_after = self.explorer.observe()
            if (obs_after.node_id != "shop.packs" or obs_after.layout != obs1.layout
                    or obs_after.discovered.get("active_tab") != tab_title or not self._marked(obs_after, tab_title)):
                break
            if not obs_after.discovered.get("free_buttons") and frame_after.shape == frame1.shape:
                after_crop = frame_after[top:bottom, left:right]
                if float(cv2.absdiff(before_crop, after_crop).mean()) < 3.0:
                    if expect_free and not claimed_here and swipes_done < max_swipes:
                        self.explorer.emit_log(f"商店 · 回滑复查 {tab_title}")
                        self._swipe(.375, .41, .75, .41, 680)
                        self.explorer.sleep(0.95)
                        swipes_done += 1
                        continue
                    break
        return claimed_here

    def process_shop_free_packs(self) -> None:
        self.explorer.emit_log("免费福利 · 检查商店免费包")
        _f, _r, obs = self.explorer.observe(reuse_if_unchanged=True)
        if obs.node_id != "shop.packs":
            obs = self.explorer.navigate_to("shop.packs")
        if obs.node_id != "shop.packs":
            self.report.skipped_targets.append("shop")
            self.explorer.emit_log("商店 · 无法进入商店，安全跳过")
            return

        visited_tabs: set[str] = set()
        landing = obs.discovered.get("active_tab")
        if landing in self.allowed_shop_tabs and self._marked(obs, landing):
            visited_tabs.add(landing)
            marked = self._has_badge(obs, landing)
            self.explorer.emit_log(f"商店 · 优先检查当前分类 {landing}")
            self._claim_visible_shop_free_on_tab(landing, expect_free=marked)

        for sidebar_pass in range(2):
            _, _, obs = self.explorer.observe(reuse_if_unchanged=True)
            if obs.node_id != "shop.packs":
                break
            tabs = obs.discovered.get("shop_tabs", [])
            for tab in tabs:
                title = tab["title"]
                if title in visited_tabs or title not in self.allowed_shop_tabs:
                    continue
                visited_tabs.add(title)
                if not self._eligible(tab):
                    continue
                f_cur, _r_cur, obs_cur = self.explorer.observe(reuse_if_unchanged=True)
                if obs_cur.node_id != "shop.packs":
                    break
                live_tab = only(t for t in obs_cur.discovered.get("shop_tabs", []) if t["title"] == title)
                if live_tab is None or not self._eligible(live_tab):
                    continue
                if str(obs_cur.discovered.get("active_tab") or "") != title:
                    first = checked(f_cur, _r_cur, obs_cur, "tab", live_tab["center"], title)
                    if first is None:
                        continue
                    self.explorer.sleep(.32)
                    frame2, rows2, obs2 = self.explorer.observe()
                    next_tab = only(t for t in obs2.discovered.get("shop_tabs", []) if t["title"] == title)
                    if not next_tab or not self._eligible(next_tab):
                        continue
                    second = checked(frame2, rows2, obs2, "tab", next_tab["center"], title)
                    if not second or not second.stable_with(first):
                        continue
                    self.explorer.emit_log(f"商店 · 切换分类 {title}")
                    self.explorer.tap_canvas(*second.point)
                    self.explorer.sleep(0.95)
                self._claim_visible_shop_free_on_tab(title, expect_free=bool(live_tab.get("yellow_badge")))

            if sidebar_pass == 0 and any(t not in visited_tabs for t in self.allowed_shop_tabs):
                _, _, obs_scroll = self.explorer.observe(reuse_if_unchanged=True)
                if obs_scroll.node_id == "shop.packs":
                    self.explorer.emit_log("商店 · 下滑检查其余免费分类")
                    self._swipe(.082, .778, .082, .292, 460, anchor="left")
                    self.explorer.sleep(0.95)

        self.explorer.navigate_to("home.*")

    def process_daily_goals(self) -> None:
        from .daily_goal_rewards import run_daily_goals

        run_daily_goals(self)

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
        if pt1 is None:
            self.report.inspected_available["legend_pass_claim_all"] = False
            self.explorer.emit_log("传奇通行证 · 奖励已领完，返回主页")
        elif not self.claiming:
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
        if self.report.status != "completed":
            return True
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

    def run_verified(self, *, max_hops):
        """Both hosts require an independent final frame before releasing the queue."""
        try:
            rep = self.run()
            if rep.status != "completed":
                return rep
            if self.explorer.port.stopping():
                rep.status = "nav_stalled"
                return rep
            obs = finish_reward_handoff(self.explorer, self.explorer.observe()[2])
            if not obs.is_home and obs.node_id not in ("unknown", "reward.reveal"):
                obs = self.explorer.navigate_to("home.*", max_hops=max_hops)
            if not obs.is_home:
                rep.status = "nav_stalled"
            return rep
        except RuntimeError as exc:
            # Low-level navigation errors are also consumed by non-host callers.
            reason = {"stopped": "已停止领取奖励", "nav_tap_failed": "导航点击失败，已停止领取",
                      "critical_popup_blocked": "遇到账号或网络提示，已停止领取"}.get(str(exc))
            if not reason:
                raise
            raise RuntimeError(reason) from exc

    def run(self) -> FreeRewardsReport:
        from .engine.evidence import Observation
        from .engine.menu_evidence import positive_spend_modal

        # Switching foreground apps can briefly return the assistant or a blank
        # frame. Never navigate during this interval or spend a target retry.
        deadline = time.monotonic() + 6.0
        for poll in range(25):
            if self.explorer.stop_check():
                raise RuntimeError("已停止领取奖励")
            frame, rows, start_obs = self.explorer.observe()
            if positive_spend_modal(Observation(0, 0., frame, tuple(rows))):
                self.handoff_blocked = True
                self.report.status = "nav_stalled"
                return self.report
            if start_obs.node_id != "unknown":
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0 or poll == 24:
                self.report.status = "nav_stalled"
                return self.report
            self.explorer.sleep(min(.25, remaining))
        start_obs = finish_reward_handoff(self.explorer, start_obs)
        if start_obs.node_id in ("reward.reveal", "unknown"):
            self.report.status = "nav_stalled"
            return self.report
        if start_obs.node_id == "modal.promo" and start_obs.modal_close_x is not None:
            start_obs = self.explorer.navigate_to("home.*")
        self.report.start_balances = self.explorer.floor_balances

        from .daily_routine import inspect_daily_rewards
        stage_handlers = (
            ("shop", self.process_shop_free_packs),
            ("daily_goals", self.process_daily_goals),
            ("club", self.process_club_milestone),
            ("pass", self.process_legend_pass_free),
            ("daily_events", lambda: inspect_daily_rewards(self)),
        )
        for name, handler in stage_handlers:
            if name not in self.targets:
                continue
            try:
                handler()
            except _RewardStalled as exc:
                self.explorer.emit_log(str(exc))
                break
            if self._should_abort_session():
                break

        if self.report.status == "completed":
            end_obs = self.explorer.navigate_to("home.*")
            if not end_obs.is_home:
                self.report.status = "nav_stalled"
        else:
            _fe, _re, end_obs = self.explorer.observe(reuse_if_unchanged=True)
        self.report.end_balances = end_obs.balances or self.explorer.floor_balances
        self.explorer.store.save()
        total_claimed = (
            len(self.report.shop_free_claimed)
            + len(self.report.daily_goals_claimed)
            + int(self.report.club_milestones_claimed) + self.report.daily_events_claimed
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
    save = params.get("save_pack_snapshots", True)
    if set(params) - {"mode", "save_pack_snapshots"} or mode not in ("claim", "inspect") or type(save) is not bool:
        raise ValueError("免费福利选项无效")
    return SimpleNamespace(mode=mode, save_pack_snapshots=save, targets=("shop", "daily_goals", "club", "pass", "daily_events"))


def run_free_rewards_task(context, root, log, args) -> bool:
    import json
    from .device_port import as_device_port
    from .engine.host import Host
    from .engine.nav.navigator import reset_portal
    from .player_workflow import current, gui_line

    port = as_device_port(context)
    storage = getattr(context, "storage", None)
    explorer = NavExplorer(port, root, storage=storage)
    session = FreeRewardsSession(explorer, mode=args.mode, targets=args.targets,
                                 save_pack_snapshots=getattr(args, "save_pack_snapshots", True))
    if reset_portal(Host(context, root)):
        rep = session.run_verified(max_hops=6)
    else:
        rep = session.report
        rep.status = "nav_stalled"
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

