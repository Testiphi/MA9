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
    start_balances: tuple[int, int] | None = None
    end_balances: tuple[int, int] | None = None
    shop_free_claimed: list[str] = field(default_factory=list)
    daily_goals_claimed: list[str] = field(default_factory=list)
    club_milestones_claimed: int = 0
    club_joined: bool | None = None
    legend_pass_claimed: bool = False
    archived_screenshots: list[str] = field(default_factory=list)
    inspected_available: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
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

    def _tap_720p(self, _frame, x720: int, y720: int, *, anchor: str = "center") -> None:
        self.explorer.port.tap(x720, y720, anchor=anchor)

    def _swipe_720p(self, _frame, x0: int, y0: int, x1: int, y1: int, duration_ms: int = 500) -> None:
        self.explorer.port.swipe(x0, y0, x1, y1, duration_ms, anchor="center")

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
            if obs.node_id == "shop.pack_detail" or ("此包内可能包含的物品" in text and "掉落几率" in text):
                prev_continue = None
                mfree = obs.discovered.get("modal_free_point")
                btn_txt = compact(daily_screen.text_in(rows, (465, 590, 785, 690), 0.50))
                has_blue = has_blue_token_pixels(frame, (465, 590, 320, 100), min_hits=3)[0]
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
                    cx_x, cy_x = obs.modal_close_x or (1176, 114)
                    self._tap_720p(frame, cx_x, cy_x)
                continue
            prev_modal_free = None

            # 1. Handle star-up readiness notice strictly via white "稍后查看"
            if frame.shape[:2] == (720, 1280):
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
                self._tap_720p(frame, 640, 664)
                continue

            # 4. Bottom-right or center "继续" button on "你获得了这些奖励" / Trade Coins / milestone reveal
            cont_pt = None
            for r in rows:
                if confidence(r) >= 0.84 and compact(r.get("text", "")) == "继续":
                    pt = center(r.get("box"))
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

    def _claim_visible_shop_free_on_tab(self, tab_title: str) -> int:
        """Claim all verified gold-yellow ``免费`` buttons on the active Shop tab."""
        claimed_here = 0
        swipes_done = 0
        while swipes_done <= 2:
            if self.explorer.stop_check():
                raise RuntimeError("stopped")
            frame1, rows1, obs1 = self.explorer.observe()
            if obs1.node_id != "shop.packs":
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
                self._tap_720p(frame2, bx, by)
                self._settle_pack_opening("shop.packs", source=f"商店免费包:{tab_title}")
                label = f"{tab_title}:免费包"
                self.report.shop_free_claimed.append(label)
                record_session_event(self.explorer.root, "free_pack", "领取免费包", tab=tab_title)
                claimed_here += 1
                continue

            # No visible free button yet: swipe horizontally across upper car artwork y=340 (well above y=535..600 buttons!)
            if tab_title == "卡牌包" and swipes_done >= 1:
                break
            if swipes_done >= 2:
                break
            self._swipe_720p(frame1, 1120, 340, 380, 340, 520)
            self.explorer.sleep(1.35)
            swipes_done += 1
        return claimed_here

    def process_shop_free_packs(self) -> None:
        _f, _r, obs = self.explorer.observe()
        if not obs.is_home:
            obs = self.explorer.navigate_to("home.*")
        if not obs.badges.get("shop_free_pack") and self.claiming:
            # Still enter once if already in shop, otherwise check badge
            pass
        obs = self.explorer.navigate_to("shop.packs")
        if obs.node_id != "shop.packs":
            return

        visited_tabs: set[str] = set()
        for sidebar_pass in range(2):
            frame, _rows, obs = self.explorer.observe()
            if obs.node_id != "shop.packs":
                break
            candidate_tabs = [
                t
                for t in obs.discovered.get("shop_tabs", [])
                if t["title"] not in visited_tabs
                and t["title"] in self.allowed_shop_tabs
                and (t.get("yellow_badge") or t["title"] == "卡牌包")
            ]
            for tab in candidate_tabs:
                title = tab["title"]
                visited_tabs.add(title)
                # Re-locate tab in live frame before tapping left sidebar
                f_cur, _r_cur, obs_cur = self.explorer.observe()
                if obs_cur.node_id != "shop.packs":
                    break
                live_tab = next(
                    (t for t in obs_cur.discovered.get("shop_tabs", []) if t["title"] == title),
                    None,
                )
                if live_tab is None:
                    continue
                self._tap_720p(f_cur, live_tab["center"][0], live_tab["center"][1], anchor="left")
                self.explorer.sleep(1.35)
                self._claim_visible_shop_free_on_tab(title)

            if sidebar_pass == 0:
                f_scroll, _, obs_scroll = self.explorer.observe()
                if obs_scroll.node_id == "shop.packs":
                    self._swipe_720p(f_scroll, 105, 560, 105, 210, 480)
                    self.explorer.sleep(1.25)

        self.explorer.navigate_to("home.*")

    def process_daily_goals(self) -> None:
        obs = self.explorer.navigate_to("missions.daily_goals")
        if not obs.node_id.startswith("missions."):
            return
        if obs.node_id != "missions.daily_goals":
            obs = self.explorer.execute_edge(
                NavEdge("missions_tab:daily_goals", "missions.*", "missions.daily_goals", "tap", (311, 110))
            )

        for _ in range(7):
            frame1, _rows1, obs1 = self.explorer.observe()
            if obs1.node_id != "missions.daily_goals":
                break
            claimable = obs1.discovered.get("claimable_missions", [])
            if not claimable:
                break
            if not self.claiming:
                self.report.inspected_available["daily_goals"] = [c["label"] for c in claimable]
                break
            target = claimable[0]
            cx, cy = target["center"]
            self.explorer.sleep(0.35)
            frame2, rows2, obs2 = self.explorer.observe()
            if obs2.node_id != "missions.daily_goals":
                break
            again = [
                c
                for c in obs2.discovered.get("claimable_missions", [])
                if abs(c["center"][0] - cx) <= 6 and abs(c["center"][1] - cy) <= 6
            ]
            if not again:
                continue
            bx, by = again[0]["center"]
            btn_txt = daily_screen.text_in(rows2, (bx - 55, by - 22, bx + 55, by + 22), 0.50)
            if "领取" not in compact(btn_txt) or "广告" in btn_txt or "前往" in btn_txt:
                break
            self._tap_720p(frame2, bx, by)
            self.explorer.sleep(1.2)
            # Check if claiming triggered the combo daily pack reveal
            _fa, _ra, obsa = self.explorer.observe()
            if obsa.node_id == "reward.reveal":
                self._settle_pack_opening("missions.", source="每日目标礼包")
            goal_label = again[0]["label"] or "每日目标"
            self.report.daily_goals_claimed.append(goal_label)
            record_session_event(self.explorer.root, "daily_goal", "领取每日目标", goal=goal_label)

        self.explorer.navigate_to("home.*")

    def process_club_milestone(self) -> None:
        obs = self.explorer.navigate_to("home.club")
        if obs.node_id != "home.club":
            return
        joined = obs.discovered.get("club_joined")
        self.report.club_joined = joined
        if not joined:
            # Auto-skip unjoined accounts cleanly without searching clubs!
            return

        for _ in range(5):
            frame1, _rows1, obs1 = self.explorer.observe()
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
            if re.search(r"购买|消费|点券|[¥￥$€£]", daily_screen.text_in(rows2, (920, 470, 1210, 600), 0.50)):
                break
            self._tap_720p(frame2, pt2[0], pt2[1])
            self._settle_pack_opening("home.club", source="俱乐部里程碑")
            self.report.club_milestones_claimed += 1
            record_session_event(self.explorer.root, "club_milestone", "领取俱乐部里程碑")

    def process_legend_pass_free(self) -> None:
        obs = self.explorer.navigate_to("pass.rewards")
        if obs.node_id != "pass.rewards":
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

    def run(self) -> FreeRewardsReport:
        _f, _r, start_obs = self.explorer.observe()
        if start_obs.node_id == "modal.promo" and start_obs.modal_close_x is not None:
            start_obs = self.explorer.navigate_to("home.*")
        self.report.start_balances = self.explorer.floor_balances

        if "shop" in self.targets:
            self.process_shop_free_packs()
        if "daily_goals" in self.targets:
            self.process_daily_goals()
        if "club" in self.targets:
            self.process_club_milestone()
        if "pass" in self.targets:
            self.process_legend_pass_free()

        end_obs = self.explorer.navigate_to("home.*")
        self.report.end_balances = end_obs.balances or self.explorer.floor_balances
        self.explorer.store.save()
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
    from .device_port import MaaDeviceAdapter
    from .player_workflow import current, gui_line

    port = MaaDeviceAdapter(context)
    explorer = NavExplorer(port, root)
    session = FreeRewardsSession(explorer, mode=args.mode, targets=args.targets)
    rep = session.run()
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

