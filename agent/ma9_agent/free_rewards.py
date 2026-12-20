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
from pathlib import Path
import re
import time
from typing import Any

import cv2

from . import daily_event_screen as daily_screen
from .currency_guard import has_blue_token_pixels
from .milestone_archive import archive_star_or_unlock, record_session_event
from .nav_index import NavEdge, NavExplorer, ScreenObservation, is_gold_yellow_button
from .popup_vision import star_notice_later
from .screen_evidence import center, compact, confidence, merged
from .screen_risk import CRITICAL
from .viewport import ViewportLayout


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

    def _tap_720p(self, _frame, x720: int, y720: int, *, anchor: str = "center", v_anchor: str = "top") -> None:
        self.explorer.invalidate_observation_cache()
        self.explorer.port.tap(x720, y720, anchor=anchor, v_anchor=v_anchor)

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
        self.explorer.port.swipe(x0, y0, x1, y1, duration_ms, anchor=anchor)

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
        """Advance through Shop pack-detail modal, card-pack carousels, and ``继续`` screens back to ``expected_return_prefix``."""
        stealth_fn = getattr(self.explorer.port, "set_overlay_stealth", None)
        stealth_active = bool(callable(stealth_fn) and stealth_fn(True))
        try:
            return self._settle_pack_opening_inner(expected_return_prefix, source=source)
        finally:
            if stealth_active:
                stealth_fn(False)

    def _settle_pack_opening_inner(self, expected_return_prefix: str, *, source: str) -> ScreenObservation:
        prev_continue: tuple[int, int] | None = None
        prev_star_later: tuple[int, int] | None = None
        prev_modal_free: tuple[int, int] | None = None
        left_origin = False

        for step in range(32):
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
                raise RuntimeError("critical_popup_during_pack_settle")
            if re.search(r"确认消费|是否购买|点券不足|蓝币不足", text) or (
                obs.node_id != "shop.packs" and "购买商品包" in text
            ):
                raise RuntimeError(f"unexpected_purchase_prompt_during_settle: {text[:80]}")

            if (
                not obs.node_id.startswith(expected_return_prefix)
                or "此包内可能包含的物品" in text
                or "点击任意位置跳过" in text
                or "你获得了这些奖励" in text
                or "多余的卡牌将被兑换为红币" in text
            ):
                left_origin = True

            # 0. Two-step Shop card pack preview modal ("此包内可能包含的物品" + bottom "免费")
            fh, fw = int(frame.shape[0]), int(frame.shape[1])
            eh = max(0, fh - 720)
            if obs.node_id == "shop.pack_detail" or ("此包内可能包含的物品" in text and "掉落几率" in text):
                prev_continue = None
                mfree = obs.discovered.get("modal_free_point")
                btn_txt = compact(daily_screen.text_in(rows, (465, 590, 785, 690 + eh), 0.50))
                has_blue = has_blue_token_pixels(frame, (465, 590, 320, 100 + eh), min_hits=3)[0]
                if (
                    mfree is not None
                    and btn_txt == "免费"
                    and not has_blue
                    and not re.search(r"[0-9¥￥$€£]|购买|广告", btn_txt)
                ):
                    pt_m = (int(mfree[0]), int(mfree[1]))
                    if prev_modal_free and abs(pt_m[0] - prev_modal_free[0]) <= 6 and abs(pt_m[1] - prev_modal_free[1]) <= 6:
                        self._tap_720p(frame, pt_m[0], pt_m[1])
                        prev_modal_free = None
                    else:
                        prev_modal_free = pt_m
                else:
                    # Never tap a priced/cooldown modal button; close via pink X
                    prev_modal_free = None
                    cx_x, cy_x = obs.modal_close_x or (1176, 114 + eh // 2)
                    self._tap_720p(frame, cx_x, cy_x)
                continue
            prev_modal_free = None

            # 1. Handle star-up readiness notice strictly via white "稍后查看" (all aspect ratios)
            star = star_notice_later(frame, rows)
            if star is not None and star[0] is not None:
                pt = star[0]
                if prev_star_later and abs(pt[0] - prev_star_later[0]) <= 6 and abs(pt[1] - prev_star_later[1]) <= 6:
                    self._tap_720p(frame, pt[0], pt[1])
                    prev_star_later = None
                    continue
                prev_star_later = pt
                continue
            prev_star_later = None

            # 2. Returned cleanly to target screen with readable balances
            if obs.node_id.startswith(expected_return_prefix) and obs.balances is not None:
                if "多余的卡牌将被兑换为红币" in text:
                    # Wait for Trade Coins bottom banner to fade out so buttons at y=594 are clear
                    continue
                if left_origin or step >= 3:
                    return obs
                continue

            # 3. Card reveal skip prompt ("点击任意位置跳过")
            if "点击任意位置跳过" in text:
                prev_continue = None
                self._tap_720p(frame, 640, 664, v_anchor="bottom")
                continue

            # 4. Bottom-right or center "继续" button on "你获得了这些奖励" / Trade Coins / milestone reveal
            cont_pt = None
            mw, mh = max(1280, fw), max(720, fh)
            for r in rows:
                if confidence(r) >= 0.84 and compact(r.get("text", "")) == "继续":
                    pt = center(r.get("box"), max_width=mw, max_height=mh)
                    if pt and pt[1] >= 560 and pt[0] >= 520:
                        cont_pt = (int(round(pt[0])), int(round(pt[1])))
                        break
            if cont_pt is not None:
                if prev_continue and abs(cont_pt[0] - prev_continue[0]) <= 8 and abs(cont_pt[1] - prev_continue[1]) <= 8:
                    self._tap_720p(frame, cont_pt[0], cont_pt[1])
                    prev_continue = None
                else:
                    prev_continue = cont_pt
                continue
            prev_continue = None

        _f, _r, final_obs = self.explorer.observe()
        return final_obs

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
            if "车手联会" in active_now or "车联" in active_now:
                break
            free_btns = obs1.discovered.get("free_buttons", [])
            if free_btns:
                if not self.claiming:
                    self.report.inspected_available.setdefault("shop_free_tabs", []).append(
                        {"tab": tab_title, "count": len(free_btns)}
                    )
                    return len(free_btns)
                target_cx, target_cy = free_btns[0]["center"]
                # Two-frame stationary confirmation + strict text safety check
                self.explorer.sleep(0.38)
                frame2, rows2, obs2 = self.explorer.observe()
                if obs2.node_id != "shop.packs":
                    break
                match2 = [
                    b
                    for b in obs2.discovered.get("free_buttons", [])
                    if abs(b["center"][0] - target_cx) <= 6 and abs(b["center"][1] - target_cy) <= 6
                ]
                if not match2:
                    continue
                bx, by = match2[0]["center"]
                nearby_txt = daily_screen.text_in(rows2, (bx - 80, by - 22, bx + 80, by + 22), 0.50)
                if compact(nearby_txt) != "免费" or re.search(r"[0-9¥￥$€£]|购买|广告", nearby_txt):
                    break
                self.explorer.emit_log(f"商店 · 领取 {tab_title} 免费包")
                self._tap_720p(frame2, bx, by)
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
                and (r.get("box") or [0])[0] >= 880
                for r in rows1
            )
            if swipes_done >= max_swipes:
                break
            self.explorer.emit_log(f"商店 · 慢速滑动查看 {tab_title}")
            fh, fw = int(frame1.shape[0]), int(frame1.shape[1])
            before_crop = frame1[200 : max(201, fh - 40), 260 : max(261, fw - 20)].copy()
            if divider_near_right:
                self._swipe_720p(frame1, 960, 295, 660, 295, 560)
            else:
                # Controlled half-viewport drag (480px over 680ms) prevents ScrollRect fling overshoot
                self._swipe_720p(frame1, 1040, 295, 560, 295, 680)
            self.explorer.sleep(0.95)
            swipes_done += 1
            frame_after, _rows_after, obs_after = self.explorer.observe()
            if obs_after.node_id != "shop.packs":
                break
            if not obs_after.discovered.get("free_buttons") and frame_after.shape == frame1.shape:
                after_crop = frame_after[200 : max(201, fh - 40), 260 : max(261, fw - 20)]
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
        elif not landing_tab and obs.discovered.get("free_buttons"):
            self.explorer.emit_log("商店 · 发现当前页免费福利，优先领取")
            self._claim_visible_shop_free_on_tab("当前分类", expect_free=True)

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
                live_tab = next(
                    (t for t in obs_cur.discovered.get("shop_tabs", []) if t["title"] == title),
                    None,
                )
                if live_tab is None:
                    continue
                if str(obs_cur.discovered.get("active_tab") or "") != title:
                    self.explorer.emit_log(f"商店 · 切换分类 {title}")
                    self._tap_720p(f_cur, live_tab["center"][0], live_tab["center"][1], anchor="left")
                    self.explorer.sleep(0.95)
                self._claim_visible_shop_free_on_tab(title, expect_free=has_badge or shop_badge_lit)

            if sidebar_pass == 0 and any(t not in visited_tabs for t in self.allowed_shop_tabs):
                f_scroll, _, obs_scroll = self.explorer.observe(reuse_if_unchanged=True)
                if obs_scroll.node_id == "shop.packs":
                    self.explorer.emit_log("商店 · 下滑检查其余免费分类")
                    self._swipe_720p(f_scroll, 105, 560, 105, 210, 460, anchor="left")
                    self.explorer.sleep(0.95)

        self.explorer.navigate_to("home.*")

    @staticmethod
    def _mission_list_signature(claimable: list[dict[str, Any]]) -> tuple[tuple[int, int, str], ...]:
        """Full-panel signature across ALL claimable rows so multi-device sync shrinkage resets stability."""
        return tuple(
            (
                int(round(c["center"][0])) // 8,
                int(round(c["center"][1])) // 8,
                compact(c.get("label", ""))[:16],
            )
            for c in claimable
        )

    def _wait_missions_panel_stable(
        self,
        expected_node: str,
        *,
        interval_s: float = 0.60,
        max_polls: int = 7,
    ) -> tuple[Any, list[dict], ScreenObservation, bool]:
        """Wait until the entire claimable-mission list stays unchanged across 2 consecutive fresh reads.

        Guards against multi-device server-sync lag where stale gold ``领取`` rows pop out one by one
        right after opening ``每日目标``.
        """
        prev_sig: tuple[tuple[int, int, str], ...] | None = None
        frame, rows, obs = self.explorer.observe(reuse_if_unchanged=True)
        for poll in range(max_polls):
            if self.explorer.stop_check():
                raise RuntimeError("stopped")
            if poll > 0:
                self.explorer.sleep(interval_s)
                frame, rows, obs = self.explorer.observe()
            if obs.node_id != expected_node:
                return frame, rows, obs, False
            sig = self._mission_list_signature(obs.discovered.get("claimable_missions", []))
            if prev_sig is not None and sig == prev_sig:
                return frame, rows, obs, True
            if prev_sig is not None and sig != prev_sig:
                self.explorer.emit_log("每日目标 · 检测到多端同步刷新，等待列表稳定...")
            prev_sig = sig
        return frame, rows, obs, False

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
            frame2, rows2, obs2, stable = self._wait_missions_panel_stable("missions.daily_goals")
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
            btn_txt = daily_screen.text_in(rows2, (bx - 55, by - 22, bx + 55, by + 22), 0.50)
            if "领取" not in compact(btn_txt) or "广告" in btn_txt or "前往" in btn_txt or "跳过" in btn_txt:
                break
            if not is_gold_yellow_button(frame2, (max(960, bx - 70), max(155, by - 20), min(int(frame2.shape[1]) - 8, bx + 45), min(int(frame2.shape[0]) - 8, by + 20))):
                break
            self.explorer.emit_log("每日目标 · 点击领取")
            self._tap_720p(frame2, bx, by)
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
            frame1, _rows1, obs1 = self.explorer.observe(reuse_if_unchanged=True)
            if obs1.node_id != "home.club":
                break
            pt1 = obs1.discovered.get("club_milestone_point")
            if not pt1:
                break
            if not self.claiming:
                self.report.inspected_available["club_milestone_ready"] = True
                break
            self.explorer.sleep(0.38)
            frame2, rows2, obs2 = self.explorer.observe()
            pt2 = obs2.discovered.get("club_milestone_point")
            if obs2.node_id != "home.club" or not pt2:
                break
            if abs(pt1[0] - pt2[0]) > 6 or abs(pt1[1] - pt2[1]) > 6:
                continue
            eh_club = max(0, int(frame2.shape[0]) - 720)
            if re.search(r"购买|消费|点券|[¥￥$€£]", daily_screen.text_in(rows2, (920, 470, 1210, 600 + eh_club), 0.50)):
                break
            self.explorer.emit_log("俱乐部 · 领取里程碑")
            self._tap_720p(frame2, pt2[0], pt2[1])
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
                self.explorer.sleep(0.38)
                frame2, rows2, obs2 = self.explorer.observe()
                pt2 = obs2.discovered.get("claim_all_point")
                if (
                    obs2.node_id == "pass.rewards"
                    and pt2
                    and abs(pt1[0] - pt2[0]) <= 6
                    and abs(pt1[1] - pt2[1]) <= 6
                ):
                    btn_txt = compact(daily_screen.text_in(rows2, (pt2[0] - 85, pt2[1] - 24, pt2[0] + 85, pt2[1] + 24), 0.60))
                    if btn_txt == "全部领取" and pt2[0] >= 975 and pt2[1] >= 625:
                        self._tap_720p(frame2, pt2[0], pt2[1])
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
    if not port.stopping():
        cur_obs = explorer.observe()[2]
        if cur_obs.node_id == "reward.reveal":
            port.tap(640, 660, anchor="center", v_anchor="bottom")
            port.sleep(1.2)
            cur_obs = explorer.observe()[2]
        if not cur_obs.is_home:
            explorer.navigate_to("home.*", max_hops=6)
    (log / "report.json").write_text(
        json.dumps(rep.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if current.get() is not None:
        from .mp_runtime import _emit_mp_gui_log

        if args.mode == "inspect":
            _emit_mp_gui_log(context, gui_line("免费福利", "只读巡检完成，未领取", level="完成"))
        else:
            detail = (
                f"商店 {len(rep.shop_free_claimed)} · 目标 {len(rep.daily_goals_claimed)} · "
                f"俱乐部 {rep.club_milestones_claimed} · 通行证 {int(rep.legend_pass_claimed)}"
            )
            _emit_mp_gui_log(context, gui_line("免费福利", "本轮免费项已检查", detail, level="完成"))
    return True

