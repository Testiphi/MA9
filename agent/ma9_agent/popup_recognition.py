"""Single-frame popup recognition. Evaluate safety gates before any actionable rule."""
from __future__ import annotations

from functools import cached_property
import re
from typing import Any, Callable

import numpy as np

from .account_conflict import account_conflict_from_ocr
from .currency_guard import (
    PURCHASE_MODAL_ROIS_720P, REFILL_MODAL_ROIS_720P, evaluate_purchase_popup, evaluate_refill_modal,
    is_forbidden_purchase_visual, is_safe_settlement_button,
)
from .popup_model import CommonPopupKind, PopupActionKind, PopupCategory, PopupDetection, POPUP_COORDS_720P
from .popup_vision import (
    DAILY_AD_CHECK, PASS_UNLOCK_CHECK, _daily_ad_text, _find_word_center,
    _in_roi, _is_concurrent_login_text, _join_roi_text, _norm_text, _pass_unlock_target,
    _refill_proof, CloseEvidence, club_milestone_token_rows, modal_close_evidence, is_in_race_pause_menu_visual,
    is_modal_top_bar_dimmed,
    is_season_carousel_visual, is_syndicate_hazard_full_visual, is_yellow_promo_visual, never_show_label,
    pick_dynamic_reward_card, reminder_words, season_banner_art, season_hero_art, season_welcome_notice, star_notice_later,
)
from .screen_evidence import Evidence, back_arrow_point, confidence, merged as raw_text
from .screen_risk import CRITICAL, untrusted_risk, store_grid, filter_brand_art, vehicle_art, vehicle_risk_rows, daily_loot_bg_risk_rows
from .td_hud_reader import is_race_hud_alive
from .track_recognizer import mp_navigation_blocked
from .viewport import Anchor, VAnchor, layout_of_frame


FREE_REWARD_TITLES = (
    "恭喜", "获得了这些奖励", "名人堂", "狂野之星", "里程碑奖励", "段位奖励",
    "赛季完赛奖励", "保持该联赛级别", "CONGRATULATIONS", "HALL OF FAME", "SEASON FINISH REWARDS",
)


class PopupObservation:
    """A fresh object for every image. No evidence survives a capture or a tap."""

    def __init__(self, frame, words, *, bgr=True, min_confidence=.55):
        words = [w for w in words if isinstance(w, dict)]
        if (frame is not None and any(w.get("text") == "世界系列赛" for w in words)
                and any(w.get("text") in ("对决", "擂台") for w in words)):
            from .mp_hub import hub_canvas
            frame, words = hub_canvas(frame, words)
        self.frame, self.bgr = frame, bgr
        self.layout = layout_of_frame(frame)
        self.raw = words
        self.reliable = [w for w in self.raw if str(w.get("text", "")).strip()
                         and confidence(w) >= min_confidence]
        self.observed = tuple(str(w["text"]).strip() for w in self.reliable)
        self.text = _norm_text(" ".join(self.observed))
        self.compact = self.text.replace(" ", "")
        self.all_text = raw_text(self.raw)

    def _roi(
        self,
        roi_720p: tuple[int, int, int, int],
        anchor: Anchor = "center",
        v_anchor: VAnchor = "center",
    ) -> tuple[int, int, int, int]:
        return self.layout.roi_xywh_to_canvas(roi_720p, anchor, v_anchor=v_anchor)

    def _pt(
        self,
        pt_720p: tuple[int, int],
        anchor: Anchor = "center",
        v_anchor: VAnchor = "center",
    ) -> tuple[int, int]:
        return self.layout.point_to_canvas(pt_720p, anchor, v_anchor=v_anchor)

    def _find_word(
        self,
        keywords,
        *,
        roi: tuple[int, int, int, int] | None = None,
        anchor: Anchor = "center",
        v_anchor: VAnchor = "center",
    ) -> tuple[int, int] | None:
        mapped = self._roi(roi, anchor, v_anchor) if roi is not None else None
        return _find_word_center(self.reliable, keywords, roi=mapped, frame=self.frame)

    @cached_property
    def hud(self):
        return self.frame is not None and is_race_hud_alive(self.frame, bgr=self.bgr).alive

    @cached_property
    def blocked(self):
        return self.hud or mp_navigation_blocked(self.frame, self.reliable, bgr=self.bgr)

    @cached_property
    def close_evidence(self):
        if self.frame is not None and not self.hud:
            return modal_close_evidence(self.frame, bgr=self.bgr)
        return CloseEvidence()

    @property
    def cross(self):
        return self.close_evidence.point

    @cached_property
    def header_art(self):
        if not self.cross:
            return False
        bx, by = self._pt((863, 220), "center", "center")
        if abs(self.cross[0] - bx) <= 3 and abs(self.cross[1] - by) <= 3 and season_banner_art(
            self.frame, self.raw, bgr=self.bgr
        ):
            return True
        return season_hero_art(self.frame, self.raw, self.cross, bgr=self.bgr)

    @cached_property
    def purchase_visual(self):
        return self.frame is not None and is_forbidden_purchase_visual(self.frame, bgr=self.bgr)

    @cached_property
    def dimmed(self):
        return self.frame is None or is_modal_top_bar_dimmed(self.frame, bgr=self.bgr)

    @cached_property
    def race_result(self):
        return any(
            k in self.text
            for k in ("比赛奖励", "你的用时", "总金币", "错失机会", "RACE REWARDS", "YOUR TIME", "MISS OUT")
        ) and not any(
            k in self.text
            for k in ("购买", "确认购买", "消耗蓝币", "点券", "CONFIRM PURCHASE", "PURCHASE", "SPEND")
        )

    @cached_property
    def spend_action(self):
        return any(
            k in self.text
            for k in (
                "PURCHASE", "VOUCHER", "BLUE COIN", "USING BLUE", "SPEND", "SKIP FOR",
                "购买", "点券", "消耗", "确认购买", "礼包", "购买通行证", "购买赛季通行证", "立即购买",
            )
        )

    @cached_property
    def free_reward(self):
        return any(k in self.text for k in FREE_REWARD_TITLES) and not self.spend_action and not any(
            k in self.text for k in ("CANCEL", "取消", "是否消耗", "CONFIRM PURCHASE")
        )

    @cached_property
    def dynamic_reward(self):
        return any(k in self.compact for k in ("动态奖励", "从这组奖励中选一个", "DYNAMICREWARD"))

    @cached_property
    def reward_context(self):
        return self.dynamic_reward or self.free_reward or self.race_result

    @cached_property
    def spend_overlay(self):
        return (
            self.spend_action or self.purchase_visual
            or any(k in self.compact for k in ("购买", "消耗", "支付", "充值", "点券", "补油", "补票",
                                          "加油", "补充门票", "补充油量", "取消", "CANCEL", "BUY", "REFILL",
                                          "PURCHASE", "SPEND", "PAYNOW", "VOUCHER"))
            or any(re.search(r"[$¥￥€£]\s*\d|\d\s*(?:元|円|[$¥￥€£])",
                             re.sub(r"[xX×]\s*\d+\$", "", text)) for text in self.observed)
        )

    @cached_property
    def no_close(self):
        return (
            self.dynamic_reward or self.race_result
            or self.free_reward
            or any(k in self.text for k in ("动态奖励", "从这组奖励中选一个", "你已降级", "你已升级", "DEMOTED", "PROMOTED"))
        )

    @cached_property
    def club_milestone_tokens(self):
        return club_milestone_token_rows(self.raw, self.frame, bgr=self.bgr)

    @cached_property
    def explicit_spend(self):
        return self.spend_action or ("蓝币" in self.text and not (
            self.free_reward or self.dynamic_reward or bool(self.club_milestone_tokens)
        ))

    @property
    def close_target(self):
        return None if self.no_close else self.cross

    def account(self):
        conflict = account_conflict_from_ocr(self.reliable)
        if conflict.get("detected") or _is_concurrent_login_text(self.text):
            return PopupDetection(
                kind=CommonPopupKind.CONCURRENT_LOGIN,
                category=PopupCategory.SYSTEM_CRITICAL,
                action=PopupActionKind.HANDOFF_CALLER,
                reason="concurrent_login_detected",
                target=self.cross or self._pt((1090, 244), "center", "center"),
                observed_text=self.observed,
                metadata={"account_conflict": conflict},
            )

    def daily_offer(self):
        if not self.bgr or self.purchase_visual:
            return None
        from .popup_vision import league_offer_layout, league_offer_text
        if (("每日超能礼包" in self.text and _daily_ad_text(self.raw, frame=self.frame))
                or ("联赛礼包" in self.text and league_offer_text(
                    self.raw, self.frame, league_offer_layout(self.frame)))):
            return PopupDetection(
                kind=CommonPopupKind.FORBIDDEN_PURCHASE, category=PopupCategory.CURRENCY_SAFETY,
                action=PopupActionKind.ABORT_SAFE, reason=DAILY_AD_CHECK, observed_text=self.observed,
            )

    def season_pass(self):
        if "级别" in self.compact and "现已解锁" in self.compact:
            # A free reward name is sometimes "蓝币". Only exclude that exact
            # isolated label inside the left reward artwork, never the button area.
            reward_roi = self._roi((140, 210, 470, 55), "center", "center")
            pass_text = "".join(_norm_text(str(w["text"])).replace(" ", "") for w in self.reliable
                                if not (_norm_text(str(w["text"])) == "蓝币"
                                        and _in_roi(w, reward_roi)))
            target = None if self.purchase_visual else _pass_unlock_target(self.frame, pass_text, self.cross, bgr=self.bgr)
            return PopupDetection(
                kind=CommonPopupKind.FORBIDDEN_PURCHASE, category=PopupCategory.CURRENCY_SAFETY,
                action=PopupActionKind.ABORT_SAFE, target=target,
                reason=PASS_UNLOCK_CHECK if target else "unverified_season_pass",
                observed_text=self.observed,
            )

    def reward_overlay(self):
        if self.reward_context and self.spend_overlay:
            return PopupDetection(
                kind=CommonPopupKind.FORBIDDEN_PURCHASE, category=PopupCategory.CURRENCY_SAFETY,
                action=PopupActionKind.ABORT_SAFE, reason="reward_spend_overlay", observed_text=self.observed,
            )

    def _payment_text(self):
        title_roi = self._roi(PURCHASE_MODAL_ROIS_720P["title"], "center", "center")
        body_roi = self._roi(PURCHASE_MODAL_ROIS_720P["body"], "center", "center")
        left_roi = self._roi(PURCHASE_MODAL_ROIS_720P["left_btn"], "center", "center")
        right_roi = self._roi(PURCHASE_MODAL_ROIS_720P["right_btn"], "center", "center")
        card_Free = self.club_milestone_tokens
        payment_words = ([w for w in self.reliable if not any(w is r for r in card_Free)]
                         if card_Free else self.reliable)
        title_txt = _join_roi_text(payment_words, title_roi)
        body_txt = _join_roi_text(payment_words, body_roi)
        left_txt = _join_roi_text(self.reliable, left_roi)
        right_txt = _join_roi_text(self.reliable, right_roi)
        # Fallback when unit-test / flat OCR supplies words without strict ROI geometry
        if not (title_txt or body_txt or left_txt or right_txt) and self.text:
            cues = ("PURCHASE", "VOUCHER", "BLUE COIN", "USING BLUE", "SPEND", "SKIP FOR",
                    "购买", "点券", "蓝币", "消耗", "确认购买")
            has_modal_words = any(k in self.text for k in cues)
            if has_modal_words and any(k in self.text for k in ("CANCEL", "取消", "CLOSE", "关闭")):
                body_txt = self.text
                left_txt = "CANCEL" if "CANCEL" in self.text else "取消"

        return title_txt, body_txt, left_txt, right_txt

    def payment(self):
        title_txt, body_txt, left_txt, right_txt = self._payment_text()
        non_modal_normal_screen = (
            self.frame is not None
            and not self.dimmed
            and not self.purchase_visual
            and not self.explicit_spend
        )
        if (not self.no_close) and (not non_modal_normal_screen) and (
            self.purchase_visual or title_txt or body_txt or left_txt or right_txt
        ):
            # Exclude refill modals (handled separately below)
            refill_hdr_roi = self._roi(REFILL_MODAL_ROIS_720P["header"], "center", "center")
            header_u = _norm_text(title_txt or _join_roi_text(self.reliable, refill_hdr_roi))
            is_refill_header = any(
                k in header_u
                for k in ("REFILL", "FAST FORWARD", "补充门票", "补充油量", "加满油", "加速加油", "立即加油")
            )
            if not is_refill_header:
                has_modal_or_price_cue = bool(
                    self.purchase_visual
                    or self.close_evidence.candidate
                    or self.explicit_spend
                    or any(k in _norm_text(left_txt) for k in ("CANCEL", "NO", "CLOSE", "取消", "关闭"))
                    or bool(re.search(r"\d+", right_txt))
                )
                # A brand caption can touch the left edge of the price ROI.
                # No digit, currency or action label is ever an artwork label.
                brand = (not self.purchase_visual and not self.explicit_spend
                         and "筛选条件" in self.text and _norm_text(right_txt) in ("", "ARTEGA")
                         and filter_brand_art(self.raw, self.frame, bgr=self.bgr))
                verdict = evaluate_purchase_popup(
                    title_txt,
                    body_txt,
                    left_txt,
                    "" if brand else right_txt,
                    visual_hit=self.purchase_visual,
                    frame=self.frame if (has_modal_or_price_cue and (self.purchase_visual or self.dimmed)) else None,
                    bgr=self.bgr,
                    verified_art=brand or (not self.purchase_visual and vehicle_art(self.raw, self.frame, bgr=self.bgr)),
                )
                if not verdict.allowed:
                    if verdict.action == "click_cancel" and verdict.safe_dismiss_target is not None:
                        cancel_pt = (
                            self._find_word(
                                ("CANCEL", "NO", "CLOSE", "取消", "关闭"),
                                roi=PURCHASE_MODAL_ROIS_720P["left_btn"],
                                anchor="center",
                                v_anchor="center",
                            )
                            or verdict.safe_dismiss_target
                        )
                        return PopupDetection(
                            kind=CommonPopupKind.FORBIDDEN_PURCHASE,
                            category=PopupCategory.CURRENCY_SAFETY,
                            action=PopupActionKind.CLICK_TARGET,
                            reason=verdict.reason,
                            target=cancel_pt,
                            currency_verdict=verdict,
                            observed_text=self.observed,
                        )
                    # Preserve the verdict and all price checks. A false cross
                    # may never be returned as a safe dismissal of a purchase.
                    if self.close_target is not None and not self.header_art:
                        return PopupDetection(
                            kind=CommonPopupKind.FORBIDDEN_PURCHASE,
                            category=PopupCategory.CURRENCY_SAFETY,
                            action=PopupActionKind.CLICK_CLOSE_X,
                            reason="forbidden_purchase_close_x",
                            target=self.close_target,
                            currency_verdict=verdict,
                            observed_text=self.observed,
                        )
                    return PopupDetection(
                        kind=CommonPopupKind.FORBIDDEN_PURCHASE,
                        category=PopupCategory.CURRENCY_SAFETY,
                        action=PopupActionKind.ABORT_SAFE,
                        reason="forbidden_purchase_no_safe_dismiss",
                        currency_verdict=verdict,
                        observed_text=self.observed,
                    )

    def refill(self, allow_free_refill, allow_watch_ad):
        if any(
            k in self.text
            for k in ("FAST FORWARD", "REFILL TICKET", "REFILL FUEL", "补充门票", "补充油量", "加速加油", "立即加油", "加满油")
        ):
            r_left_roi = self._roi(REFILL_MODAL_ROIS_720P["ticket_left_btn"], "center", "center")
            r_right_roi = self._roi(REFILL_MODAL_ROIS_720P["ticket_right_btn"], "center", "center")
            r_left = _join_roi_text(self.reliable, r_left_roi)
            r_right = _join_roi_text(self.reliable, r_right_roi)
            verdict = evaluate_refill_modal(
                r_left,
                r_right,
                allow_free=allow_free_refill,
                allow_watch_ad=allow_watch_ad,
                frame=self.frame,
                left_btn_roi=REFILL_MODAL_ROIS_720P["ticket_left_btn"],
                right_btn_roi=REFILL_MODAL_ROIS_720P["ticket_right_btn"],
                bgr=self.bgr,
                anchor="center",
                v_anchor="center",
            )
            if verdict.allowed and verdict.action == "free_full":
                return PopupDetection(
                    kind=CommonPopupKind.REFILL_MODAL,
                    category=PopupCategory.CURRENCY_SAFETY,
                    action=PopupActionKind.CLICK_TARGET,
                    reason=verdict.reason,
                    target=self._pt(POPUP_COORDS_720P["refill_ticket_left"], "center", "center"),
                    currency_verdict=verdict,
                    observed_text=self.observed,
                )
            if verdict.allowed and verdict.action in ("free_one", "watch_ad"):
                return PopupDetection(
                    kind=CommonPopupKind.REFILL_MODAL,
                    category=PopupCategory.CURRENCY_SAFETY,
                    action=PopupActionKind.CLICK_TARGET,
                    reason=verdict.reason,
                    target=self._pt(POPUP_COORDS_720P["refill_ticket_right"], "center", "center"),
                    currency_verdict=verdict,
                    observed_text=self.observed,
                )
            proof = _refill_proof(self.frame, self.raw) if self.bgr else None
            return PopupDetection(
                kind=CommonPopupKind.REFILL_MODAL,
                category=PopupCategory.CURRENCY_SAFETY,
                action=PopupActionKind.CLICK_CLOSE_X,
                reason=verdict.reason,
                target=proof[1] if proof else None,
                currency_verdict=verdict,
                observed_text=self.observed,
            )

    def unresolved_spend(self):
        if self.spend_overlay or self.explicit_spend:
            return PopupDetection(
                kind=CommonPopupKind.FORBIDDEN_PURCHASE, category=PopupCategory.CURRENCY_SAFETY,
                action=PopupActionKind.ABORT_SAFE, reason="unresolved_spend_overlay",
                observed_text=self.observed,
            )

    def hazard(self):
        if (self.frame is not None and is_syndicate_hazard_full_visual(self.frame, bgr=self.bgr)) or (
            ("危险度" in self.text and ("15/15" in self.text or "已满" in self.text))
            or ("HAZARD" in self.text and ("FULL" in self.text or "15/15" in self.text or "EMPTY ALL" in self.text))
        ):
            return PopupDetection(
                kind=CommonPopupKind.SYNDICATE_HAZARD_FULL,
                category=PopupCategory.CURRENCY_SAFETY,
                action=PopupActionKind.CLICK_CLOSE_X if self.close_target else PopupActionKind.ABORT_SAFE,
                reason="syndicate_hazard_full_avoid_blue_token",
                target=self.close_target,
                observed_text=self.observed,
            )

    def connection(self):
        if (
            ("CONNECTION" in self.text and ("ERROR" in self.text or "RETRY" in self.text or "SERVER" in self.text))
            or "网络连接" in self.text
            or "连接错误" in self.text
            or "连接失败" in self.text
            or "重新连接" in self.text
        ):
            return PopupDetection(
                kind=CommonPopupKind.CONNECTION_ERROR,
                category=PopupCategory.SYSTEM_CRITICAL,
                action=PopupActionKind.HANDOFF_CALLER,
                reason="connection_error_popup",
                target=self._find_word(("RETRY", "重试", "确定")) or self.close_target,
                observed_text=self.observed,
            )

    def server(self):
        if (
            ("SERVER" in self.text and ("ERROR" in self.text or "EXECUTE" in self.text or "BUSY" in self.text))
            or "服务器错误" in self.text or "服务器繁忙" in self.text
            or "无法在服务器上执行" in self.text
            or "未能找到对手" in self.text or "NO OPPONENTS WERE FOUND" in self.text
        ):
            return PopupDetection(
                kind=CommonPopupKind.SERVER_ERROR,
                category=PopupCategory.SYSTEM_CRITICAL,
                action=PopupActionKind.HANDOFF_CALLER,
                reason="server_or_match_error_popup",
                target=self.close_target or self._find_word(("X", "×", "确定", "重试", "RETRY", "OK")) or self._pt((1091, 241), "center", "center"),
                observed_text=self.observed,
            )

    def disconnect(self):
        if "DISCONNECT" in self.text or "CONNECTION LOST" in self.text or "已断开连接" in self.text or "连接已断开" in self.text:
            return PopupDetection(
                kind=CommonPopupKind.DISCONNECTED_RESULT,
                category=PopupCategory.INTERRUPTION,
                action=PopupActionKind.CLICK_TARGET,
                reason="disconnected_result_screen",
                target=self._find_word(("NEXT", "CONTINUE", "继续", "下一步"))
                or self._pt(POPUP_COORDS_720P["disconnected_next"], "right", "bottom"),
                observed_text=self.observed,
            )

    def pause(self):
        pause_vis = is_in_race_pause_menu_visual(self.frame, bgr=self.bgr) if self.frame is not None else False
        has_resume = (
            "RESUME" in self.text
            or "继续比赛" in self.text
            or "恢复游戏" in self.text
            or "返回游戏" in self.text
        )
        has_pause_sibling = any(
            k in self.text
            for k in (
                "QUIT", "CAMERA", "CONTROLS", "SOUND",
                "游戏菜单", "退出比赛", "视角", "镜头", "操控", "操作", "声音",
            )
        )
        if (has_resume and has_pause_sibling) or (pause_vis and has_resume):
            return PopupDetection(
                kind=CommonPopupKind.IN_RACE_PAUSE_MENU,
                category=PopupCategory.INTERRUPTION,
                action=PopupActionKind.CLICK_TARGET,
                reason="in_race_pause_menu_detected",
                target=self._find_word(("RESUME", "返回游戏", "继续比赛", "恢复游戏"))
                or self._pt(POPUP_COORDS_720P["pause_resume"], "right", "center"),
                observed_text=self.observed,
            )

    def vehicle(self):
        if "升星" in self.compact and ("稍后查看" in self.compact or
                                    "你有足够的图纸来提升车库" in self.compact):
            proof = star_notice_later(self.frame, self.raw) if self.bgr else None
            return PopupDetection(
                kind=CommonPopupKind.STAR_UP_OR_UNLOCK_CAR,
                category=PopupCategory.INTERRUPTION,
                action=PopupActionKind.CHECK_AND_CONFIRM if proof else PopupActionKind.ABORT_SAFE,
                reason="car_star_up_or_unlock_guard",
                target=proof[0] if proof else None,
                metadata={"star_notice": proof[1]} if proof else {},
                observed_text=self.observed,
            )
        if (
            ("STAR UP" in self.text or "UNLOCK CAR" in self.text or "升星" in self.text or "解锁车辆" in self.text)
            and ("蓝图" in self.text or "BLUEPRINT" in self.text or "NEXT" in self.text or "升级" in self.text or "车库" in self.text)
        ):
            return PopupDetection(
                kind=CommonPopupKind.STAR_UP_OR_UNLOCK_CAR,
                category=PopupCategory.INTERRUPTION,
                action=PopupActionKind.CLICK_TARGET,
                reason="car_star_up_or_unlock_guard",
                target=self.close_target or self._pt(POPUP_COORDS_720P["back_top_left"], "left", "top"),
                observed_text=self.observed,
            )

    def gauntlet_guide(self):
        if (
            ("WELCOME" in self.text and "GAUNTLET" in self.text)
            or ("欢迎来到" in self.text and ("擂台" in self.text or "对决" in self.text))
        ):
            reminder = self.reminder_label
            return PopupDetection(
                kind=CommonPopupKind.GAUNTLET_WELCOME_GUIDE,
                category=PopupCategory.PROMO_GUIDE,
                action=(PopupActionKind.CHECK_AND_CONFIRM if reminder else
                        PopupActionKind.CLICK_CLOSE_X if self.close_target else PopupActionKind.ABORT_SAFE),
                reason="gauntlet_welcome_guide_popup",
                target=None if reminder else self.close_target,
                checkbox_target=self.reminder_point() if reminder else None,
                observed_text=self.observed,
            )

    def later(self):
        # The single-claim season rollover also says 欢迎来到新赛季.
        # Only the two-control announcement can be deferred here.
        if ("欢迎来到" in self.all_text and "赛季" in self.all_text
                and any(k in self.all_text for k in ("稍后查看", "立即查看", "立刻查看"))):
            welcome = season_welcome_notice(self.frame, self.raw, bgr=self.bgr)
            point, title = welcome or (None, None)
            return PopupDetection(
                kind=CommonPopupKind.CHECK_IT_LATER_UNLOCK,
                category=PopupCategory.PROMO_GUIDE,
                action=PopupActionKind.CLICK_TARGET if point else PopupActionKind.ABORT_SAFE,
                reason="season_welcome_notice",
                target=point,
                metadata={"season_title": title},
                observed_text=self.observed,
            )
        if "CHECK IT LATER" in self.text or "稍后查看" in self.text or "以后再看" in self.text:
            from .screen_evidence import Evidence, only
            words = Evidence.for_frame(self.raw, self.frame)
            later = only(w for w in words.words if w.text.upper() in ("CHECKITLATER", "LATER", "稍后查看", "以后再看"))
            later_pt = later.point if later is not None and later.score >= .90 else None
            return PopupDetection(
                kind=CommonPopupKind.CHECK_IT_LATER_UNLOCK,
                category=PopupCategory.PROMO_GUIDE,
                action=PopupActionKind.CLICK_TARGET if later_pt else PopupActionKind.ABORT_SAFE,
                reason="check_it_later_promo_or_unlock",
                target=later_pt,
                observed_text=self.observed,
            )

    def conversion(self):
        if (
            ("EVENT" in self.text and ("ENDED" in self.text or "CONVERTED" in self.text))
            or ("活动" in self.text and ("已结束" in self.text or "转化" in self.text))
        ) and ("CLAIM" in self.text or "领取" in self.text):
            return PopupDetection(
                kind=CommonPopupKind.EVENT_ENDED_CONVERT,
                category=PopupCategory.REWARD_SETTLEMENT,
                action=PopupActionKind.CLICK_TARGET,
                reason="event_ended_reward_convert",
                target=self._find_word(("CLAIM", "领取")) or self._pt(POPUP_COORDS_720P["event_ended_claim"], "center", "bottom"),
                observed_text=self.observed,
            )

    def club(self):
        if (
            ("WELCOME" in self.text and "CLUB" in self.text)
            or ("欢迎加入" in self.text and "俱乐部" in self.text)
        ):
            reminder = self.reminder_label
            return PopupDetection(
                kind=CommonPopupKind.WELCOME_CLUB,
                category=PopupCategory.PROMO_GUIDE,
                action=PopupActionKind.CHECK_AND_CONFIRM if reminder else PopupActionKind.CLICK_TARGET,
                reason="welcome_to_club_popup",
                target=None if reminder else (self._find_word(("OK", "确定", "知道了"))
                                              or self._pt(POPUP_COORDS_720P["welcome_club_ok"], "right", "bottom")),
                checkbox_target=self.reminder_point() if reminder else None,
                observed_text=self.observed,
            )

    def _club_tabs(self):
        if ("俱乐部赛事" not in self.compact or self.close_evidence.candidate or self.dimmed
                or re.search("领取|确认|确定|恭喜|达成|CLAIM|CONFIRM", self.all_text)
                or not back_arrow_point(self.frame)):
            return False
        h = self.layout.canvas_height
        words = [w for w in Evidence.for_frame(self.reliable, self.frame).words
                 if w.score >= .85 and .1*h < w.y < .4*h]
        return any(a.x < b.x < c.x and max(abs(a.y-b.y), abs(c.y-b.y)) < .04*h
                   for a in words if a.text == "里程碑"
                   for b in words if b.text in {"排行榜", "俱乐部排行榜"}
                   for c in words if c.text == "成员")

    def club_milestone(self):
        explicit_later = "CLAIM LATER" in self.text or "稍后领取" in self.text
        on_club_home_tab = (
            not explicit_later
            and "你的俱乐部达成了" not in self.compact
            and (
                "俱乐部赛季经验" in self.compact or self._club_tabs()
                or ("通行证" in self.compact and "每日" in self.compact and "多人" in self.compact)
            )
        )
        if not on_club_home_tab and (
            ("CLUB" in self.text and "MILESTONE" in self.text)
            or ("俱乐部" in self.text and "里程碑" in self.text)
            or explicit_later
        ):
            return PopupDetection(
                kind=CommonPopupKind.CLUB_MILESTONE,
                category=PopupCategory.PROMO_GUIDE,
                action=PopupActionKind.CLICK_TARGET,
                reason="club_milestone_claim_later",
                target=self._find_word(("CLAIM LATER", "LATER", "稍后领取"))
                or self._pt(POPUP_COORDS_720P["club_milestone_later"], "center", "bottom"),
                observed_text=self.observed,
            )

    def pass_over(self):
        if ("IS OVER" in self.text or ("通行证" in self.text and "已结束" in self.text)) and (
            "OK" in self.text or "CLAIM" in self.text or "确定" in self.text or "领取" in self.text
        ):
            if is_safe_settlement_button(self.text):
                return PopupDetection(
                    kind=CommonPopupKind.PRIME_PASS_OVER,
                    category=PopupCategory.REWARD_SETTLEMENT,
                    action=PopupActionKind.CLICK_TARGET,
                    reason="prime_pass_over_popup",
                    target=self._find_word(("OK", "CLAIM", "确定", "领取"))
                    or self._pt(POPUP_COORDS_720P["prime_pass_over_ok"], "center", "center"),
                    observed_text=self.observed,
                )

    def prime_box(self):
        if (
            ("PRIME BOX" in self.text or "至尊礼盒" in self.text)
            and "TIER" not in self.text
            and "等级" not in self.text
            and ("CLAIM" in self.text or "领取" in self.text)
            and self.close_target is None and not self.close_evidence.candidate
        ):
            return PopupDetection(
                kind=CommonPopupKind.PRIME_BOX_UNLOCKED,
                category=PopupCategory.REWARD_SETTLEMENT,
                action=PopupActionKind.CLICK_TARGET,
                reason="prime_box_unlocked_claim",
                target=self._find_word(("CLAIM", "领取")) or self._pt(POPUP_COORDS_720P["prime_box_claim"], "center", "bottom"),
                observed_text=self.observed,
            )

    @cached_property
    def reminder_line(self):
        if "不" in self.compact or "SHOW" in self.compact:
            return reminder_words(self.raw, frame=self.frame)
        return ()

    @cached_property
    def reminder_label(self):
        # This is a hint for the classifier. The actual box is found afresh
        # on screen by mechanic_controls and is never tapped by its label.
        if self.reminder_line:
            return "".join(w.text for w in self.reminder_line)
        return next((_norm_text(w["text"]) for w in self.reliable if never_show_label(w["text"])), None)

    def reminder_point(self):
        if self.reminder_line:
            return self.reminder_line[0].point
        keys = (self.reminder_label,) if self.reminder_label else (
            "NEVER", "SHOW AGAIN", "不再提示", "不再提醒", "不再显示")
        return self._find_word(keys)

    def reward_complete(self):
        if (
            ("ALL REWARDS" in self.text and ("COMPLETED" in self.text or "CLAIMED" in self.text))
            or ("全部奖励" in self.text and ("已完成" in self.text or "已领取" in self.text))
        ):
            return PopupDetection(
                kind=CommonPopupKind.ALL_REWARDS_COMPLETED,
                category=PopupCategory.PROMO_GUIDE,
                action=PopupActionKind.CHECK_AND_CONFIRM,
                reason="all_rewards_completed_popup",
                target=self._find_word(("OK", "CONTINUE", "确定", "继续"))
                or self.close_target
                or self._pt(POPUP_COORDS_720P["mechanic_confirm"], "right", "bottom"),
                checkbox_target=self.reminder_point(),
                observed_text=self.observed,
            )

    def mechanic_tip(self):
        if (
            self.reminder_label
            or "NEVER SHOW AGAIN" in self.text
            or "DON'T SHOW AGAIN" in self.text
            or "DON’T SHOW AGAIN" in self.text
            or "不再提醒" in self.text
            or "不再提示" in self.text
            or "不再显示" in self.text
            or ("NEVER" in self.text and "AGAIN" in self.text)
        ):
            cb_pt = self.reminder_point()
            if cb_pt is not None:
                checkbox_xy = (max(48, cb_pt[0] - 85), cb_pt[1])
            else:
                checkbox_xy = self._pt(POPUP_COORDS_720P["mechanic_checkbox"], "left", "bottom")
            confirm_xy = (
                self._find_word(("GOT IT", "PLAY", "OK", "CONFIRM", "CONTINUE", "知道了", "确定", "确认", "开始", "继续"))
                or self._pt(POPUP_COORDS_720P["mechanic_confirm"], "right", "bottom")
            )
            return PopupDetection(
                kind=CommonPopupKind.GAMEPLAY_MECHANIC_TIP,
                category=PopupCategory.PROMO_GUIDE,
                action=PopupActionKind.CHECK_AND_CONFIRM,
                reason="gameplay_mechanic_tip_with_never_show",
                target=confirm_xy,
                checkbox_target=checkbox_xy,
                observed_text=self.observed,
            )

    def carousel(self):
        if self.frame is not None and is_season_carousel_visual(self.frame, bgr=self.bgr):
            return PopupDetection(
                kind=CommonPopupKind.SEASON_UPDATE_CAROUSEL,
                category=PopupCategory.PROMO_GUIDE,
                action=PopupActionKind.SWIPE_TO_END_AND_CONFIRM,
                reason="season_update_carousel_visual",
                target=self._pt(POPUP_COORDS_720P["carousel_confirm"], "center", "center"),
                observed_text=self.observed,
            )

    def promo(self):
        if self.frame is not None and is_yellow_promo_visual(self.frame, bgr=self.bgr):
            expected = self._pt(POPUP_COORDS_720P["yellow_promo_close_x"], "center", "center")
            close = self.close_target
            if close and max(abs(a-b) for a, b in zip(close, expected)) > 10:
                close = None
            return PopupDetection(
                kind=CommonPopupKind.YELLOW_PROMO_POPUP,
                category=PopupCategory.PROMO_GUIDE,
                action=PopupActionKind.CLICK_CLOSE_X if close else PopupActionKind.ABORT_SAFE,
                reason="yellow_promo_bundle_visual",
                target=close,
                observed_text=self.observed,
            )

    def pack(self):
        if ("PACK CONTENT" in self.text or "DROP RATE" in self.text or "卡包内容" in self.text or "掉落概率" in self.text) and self.close_target:
            return PopupDetection(
                kind=CommonPopupKind.PACK_PREVIEW_MODAL,
                category=PopupCategory.PROMO_GUIDE,
                action=PopupActionKind.CLICK_CLOSE_X,
                reason="pack_preview_modal",
                target=self.close_target,
                observed_text=self.observed,
            )

    def generic_close(self):
        hub = ("经典系列赛" in self.compact or "世界系列赛" in self.compact) and any(
            k in self.compact for k in ("多人", "周末对决", "试驾挑战")
        )
        if self.close_target is not None and not hub and not self.header_art:
            return PopupDetection(
                kind=CommonPopupKind.GENERIC_MODAL_CLOSE_X,
                category=PopupCategory.PROMO_GUIDE,
                action=PopupActionKind.CLICK_CLOSE_X,
                reason="generic_dimmed_modal_pink_close_x",
                target=self.close_target,
                observed_text=self.observed,
            )

    def unverified_receipt(self):
        return PopupDetection(
            kind=CommonPopupKind.FORBIDDEN_PURCHASE, category=PopupCategory.CURRENCY_SAFETY,
            action=PopupActionKind.ABORT_SAFE, reason="unverified_receipt_control",
            observed_text=self.observed,
        )

    def ordinary_receipt(self, reason, target, *, decline_ad=False):
        """Only generic Next and Decline actions use this path."""
        from .screen_risk import receipt_control_veto
        if self.purchase_visual or receipt_control_veto(self.raw, self.frame, decline_ad=decline_ad):
            return self.unverified_receipt()
        return PopupDetection(
            kind=CommonPopupKind.SETTLEMENT_CONTINUE, category=PopupCategory.REWARD_SETTLEMENT,
            action=PopupActionKind.CLICK_TARGET, reason=reason, target=target, observed_text=self.observed,
        )

    def settlement(self, dynamic_reward_picker):
        from .screen_risk import reward_prompt_veto
        # 22-0. Multiplayer milestone "动态奖励 / 从这组奖励中选一个" (pick one card then tap 确认)
        if self.dynamic_reward and not self.explicit_spend:
            chosen_pt, candidates = pick_dynamic_reward_card(
                self.reliable, frame=self.frame, bgr=self.bgr, custom_picker=dynamic_reward_picker)
            confirm_pt = self._find_word(
                ("确认", "CONFIRM", "CLAIM", "领取"),
                roi=(450, 540, 380, 140),
                anchor="center",
                v_anchor="bottom",
            )
            if self.purchase_visual or (confirm_pt and reward_prompt_veto(self.raw, self.frame, confirm_pt)):
                return self.unverified_receipt()
            return PopupDetection(
                kind=CommonPopupKind.SETTLEMENT_CONTINUE,
                category=PopupCategory.REWARD_SETTLEMENT,
                action=PopupActionKind.CHECK_AND_CONFIRM,
                reason="settlement_dynamic_reward_pick_one",
                target=confirm_pt,
                checkbox_target=chosen_pt if confirm_pt else None,
                observed_text=self.observed,
                metadata={"dynamic_reward_candidates": candidates},
            )
        # 22-1. Multiplayer league demotion / promotion modal ("你已降级!" / "你已升级!" / "PROMOTED" / "DEMOTED")
        changes = ("你已降级", "你已升级", "已降级", "已晋级", "升入更高联赛",
                   "DEMOTED", "PROMOTED", "LEAGUE PROMOTION", "LEAGUE DEMOTION")
        if any(k in self.text for k in changes) and not self.spend_action:
            ok_pt = self._find_word(
                ("确定", "确认", "继续", "OK", "CONTINUE"),
                roi=(460, 460, 360, 140),
                anchor="center",
                v_anchor="center",
            )
            if not ok_pt or self.purchase_visual or reward_prompt_veto(self.raw, self.frame, ok_pt):
                return self.unverified_receipt()
            return PopupDetection(
                kind=CommonPopupKind.SETTLEMENT_CONTINUE,
                category=PopupCategory.REWARD_SETTLEMENT,
                action=PopupActionKind.CLICK_TARGET,
                reason="settlement_league_rank_change_confirm",
                target=ok_pt,
                observed_text=self.observed,
            )
        # 22a. Post-race ad-multiplier / rating-loss "错失机会 / MISS OUT" safe skip button
        miss_pt = self._find_word(
            ("错失机会", "MISS OUT", "NO THANKS"),
            roi=(840, 580, 430, 140),
            anchor="right",
            v_anchor="bottom",
        )
        if miss_pt is not None and not self.explicit_spend:
            return self.ordinary_receipt("settlement_miss_out_skip_ad", miss_pt, decline_ad=True)
        # 22b. Free reward showcase ("恭喜！你获得了这些奖励" / "名人堂 狂野之星组" + "继续")
        # Safe even when one of the awarded cards is free blue tokens ("蓝币 28").
        if self.free_reward:
            congrats_pt = self._find_word(
                ("CONTINUE", "NEXT", "CLAIM", "继续", "下一步", "确定", "领取"),
                roi=(860, 580, 420, 140),
                anchor="right",
                v_anchor="bottom",
            )
            if congrats_pt is not None:
                if self.purchase_visual or reward_prompt_veto(self.raw, self.frame, congrats_pt):
                    return self.unverified_receipt()
                return PopupDetection(
                    kind=CommonPopupKind.SETTLEMENT_CONTINUE,
                    category=PopupCategory.REWARD_SETTLEMENT,
                    action=PopupActionKind.CLICK_TARGET,
                    reason="settlement_congrats_free_rewards",
                    target=congrats_pt,
                    observed_text=self.observed,
                )
        if is_safe_settlement_button(self.text):
            if any(k in self.text for k in ("TAP TO CONTINUE", "TAP ANYWHERE", "点击任意位置继续", "点击屏幕继续")):
                center = self._pt(POPUP_COORDS_720P["settlement_tap_center"], "center", "bottom")
                return self.ordinary_receipt("fullscreen_settlement_tap_continue", center)
            next_pt = self._find_word(
                ("NEXT", "CONTINUE", "CLAIM", "下一步", "继续", "领取"),
                roi=(860, 580, 420, 140),
                anchor="right",
                v_anchor="bottom",
            )
            if next_pt is not None:
                return self.ordinary_receipt("bottom_right_settlement_continue", next_pt)

    def classify(self, *, inspect_loading_overlay=False, allow_generic_close_x=True,
                 allow_settlement=False, allow_free_refill=False, allow_watch_ad=False,
                 dynamic_reward_picker=None):
        account = self.account()
        if account or self.hud or (not inspect_loading_overlay and self.blocked):
            return account
        if store_grid(self.raw, frame=self.frame) and not CRITICAL.search(self.all_text):
            return PopupDetection(
                kind=CommonPopupKind.FORBIDDEN_PURCHASE, category=PopupCategory.CURRENCY_SAFETY,
                action=PopupActionKind.ABORT_SAFE, reason="store_product_grid", observed_text=self.observed,
            )
        from .passive_screen import passive_screen
        passive = passive_screen(self.frame, self.raw, bgr=self.bgr)
        if passive:
            info = passive == "duel_info"
            return PopupDetection(
                kind=CommonPopupKind.DUEL_INFO if info else CommonPopupKind.REWARD_ANIMATION,
                category=PopupCategory.PROMO_GUIDE if info else PopupCategory.REWARD_SETTLEMENT,
                action=PopupActionKind.HANDOFF_CALLER, reason=passive, observed_text=self.observed,
            )
        checked_raw = daily_loot_bg_risk_rows(
            vehicle_risk_rows(self.raw, self.frame, bgr=self.bgr), self.frame, bgr=self.bgr
        )
        checked_rel = self.reliable
        if self.club_milestone_tokens:
            checked_raw = [r for r in checked_raw if not any(r is t for t in self.club_milestone_tokens)]
            checked_rel = [r for r in checked_rel if not any(r is t for t in self.club_milestone_tokens)]
        if untrusted_risk(checked_raw, checked_rel):
            if CRITICAL.search(self.all_text):
                return PopupDetection(
                    kind=CommonPopupKind.CONNECTION_ERROR, category=PopupCategory.SYSTEM_CRITICAL,
                    action=PopupActionKind.ABORT_SAFE, reason="unverified_interruption", observed_text=self.observed,
                )
            return PopupDetection(
                kind=CommonPopupKind.FORBIDDEN_PURCHASE, category=PopupCategory.CURRENCY_SAFETY,
                action=PopupActionKind.ABORT_SAFE, reason="unverified_spend", observed_text=self.observed,
            )
        risk = (self.daily_offer() or (self.season_pass() if allow_settlement else None)
                or self.reward_overlay() or self.payment() or self.refill(allow_free_refill, allow_watch_ad)
                or self.unresolved_spend() or self.hazard())
        if risk:
            return risk
        if self.bgr and "名人堂" in self.text and "狂野之星组" in self.text:
            from .hall_reward import hall_cards
            hall = hall_cards(self.frame, self.raw)
            if hall:
                return PopupDetection(
                    kind=CommonPopupKind.SETTLEMENT_CONTINUE,
                    category=PopupCategory.REWARD_SETTLEMENT,
                    action=PopupActionKind.CLICK_TARGET,
                    reason="settlement_congrats_free_rewards", target=hall["target"],
                    observed_text=self.observed, metadata={"hall_reward": hall},
                )
        for probe in INTERRUPTIONS + ORDINARY:
            result = probe(self)
            if result:
                return result
        if allow_generic_close_x:
            result = self.generic_close()
            if result:
                return result
        if allow_settlement and self.text:
            return self.settlement(dynamic_reward_picker)
        return None


INTERRUPTIONS = (
    PopupObservation.connection, PopupObservation.server, PopupObservation.disconnect,
    PopupObservation.pause, PopupObservation.vehicle,
)
ORDINARY = (
    PopupObservation.gauntlet_guide, PopupObservation.later, PopupObservation.conversion,
    PopupObservation.club, PopupObservation.club_milestone, PopupObservation.pass_over,
    PopupObservation.prime_box, PopupObservation.reward_complete, PopupObservation.mechanic_tip,
    PopupObservation.carousel, PopupObservation.promo, PopupObservation.pack,
)


def classify_common_popup(
    ocr_words: list[dict[str, Any]],
    *,
    frame: np.ndarray | None = None,
    bgr: bool = True,
    min_confidence: float = 0.55,
    inspect_loading_overlay: bool = False,
    allow_generic_close_x: bool = True,
    allow_settlement: bool = False,
    allow_free_refill: bool = False,
    allow_watch_ad: bool = False,
    dynamic_reward_picker: Callable[[list[dict[str, Any]]], int | None] | None = None,
) -> PopupDetection | None:
    """Classify the highest-priority popup visible in ``ocr_words`` and/or ``frame``.

    Pure function: never clicks or mutates external state.
    """
    return PopupObservation(frame, ocr_words, bgr=bgr, min_confidence=min_confidence).classify(
        inspect_loading_overlay=inspect_loading_overlay, allow_generic_close_x=allow_generic_close_x,
        allow_settlement=allow_settlement, allow_free_refill=allow_free_refill,
        allow_watch_ad=allow_watch_ad, dynamic_reward_picker=dynamic_reward_picker,
    )
