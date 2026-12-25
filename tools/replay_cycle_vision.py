"""用同组固定原图对照桌面与移动 OCR 的最终业务判断，不联机也不发车。"""
from __future__ import annotations

import argparse
from functools import lru_cache
import json
from pathlib import Path
from types import SimpleNamespace

if __package__:
    from .replay_vision_ocr import ROOT, engines, load_pinned_frame
else:
    from replay_vision_ocr import ROOT, engines, load_pinned_frame

from ma9_agent import daily_credit_screen as credits, daily_event_screen as daily
from ma9_agent.gauntlet_guard import Sample
from ma9_agent.hall_reward import hall_cards, preview_coins
from ma9_agent.mp_car_selection import max_rank_catalog
from ma9_agent.mp_card_screen import recheck_gold_card_rating, scan_mp_viewport, _norm_car_key
from ma9_agent.mp_detail_match import Nameplate, checked_list_title, performance_gate
from ma9_agent.mp_event_pool import Event
from ma9_agent.mp_event_selection import catalog_for_events, series_origin, survey_page
from ma9_agent.navigation import route
from ma9_agent.viewport import full_frame_roi


@lru_cache(maxsize=1)
def ranks():
    return max_rank_catalog(ROOT)


def trial_prestart(case, read):
    """Replay a scheduled sequence of real plate frames. No controller or Start call."""
    from ma9_agent.device_port import CallableDevicePort
    from ma9_agent.gauntlet_guard import DailyGuard, Halt
    from ma9_agent.mp_event_runtime import EventSession
    from ma9_agent.mp_event_selection import Listing

    items = [case, *case["more"]]
    images = [load_pinned_frame(item)[0] for item in items]
    if len({i["sha256"] for i in items}) != len(items):
        raise ValueError("同一原图只能引用一个编号")
    order = case["order"]
    if not order or order[0] != 0 or any(type(i) is not int or not 0 <= i < len(images) for i in order):
        raise ValueError("动态样本顺序无效")
    consumed = []
    cache = {}

    def capture(_):
        if len(consumed) >= len(order):
            raise ValueError("缺少发车前复核的下一帧")
        index = order[len(consumed)]
        consumed.append(index)
        return images[index].copy()

    def ocr(_, image, roi):
        key = (consumed[-1], tuple(roi))
        if key not in cache:
            cache[key] = read(image, roi)
        rows = cache[key]
        if case.get("add_prompt_at") == len(consumed):
            return [*rows, dict(text="确认消费", box=[699,401,117,31], confidence=.03)]
        return rows

    session = EventSession(Event.TRIAL, ROOT)
    session.listing = Listing(**case["listing"])
    session.detail_stars = []
    port = CallableDevicePort(capture_fn=lambda: capture(None), ocr_fn=read)
    session.guard = DailyGuard(port, capture, ocr, lambda _: None, None)
    try:
        session.verify()
        session.before_start()
        if len(consumed) < 2 or consumed[-1] == consumed[-2]:
            raise ValueError("发车前最后两次复核必须使用不同原图")
        status = "steady"
    except Halt as exc:
        status = str(exc)
    return [status, len(consumed), sum(x["at"] == "event_start_motion" for x in session.observations)]


def _distinct_frames(case, sizes):
    items = [case, *case["more"]]
    if len(items) not in sizes or len({i["sha256"].lower() for i in items}) != len(items):
        raise ValueError("回放帧数必须符合要求且原图互不重复")
    frames = [load_pinned_frame(item)[0] for item in items]
    if any(f.shape != frames[0].shape for f in frames):
        raise ValueError("回放画面尺寸不一致")
    return frames


def daily_home(case, read):
    """Check a sequence through the live entry detector. No controller or input is provided."""
    from ma9_agent.daily_loot import Loot
    from ma9_agent.mp_hub import settled_hub_capture
    from ma9_agent.screen_risk import review_wallet

    frames = _distinct_frames(case, range(2, 11))
    session = Loot(None, ROOT, ROOT)

    class Exhausted(Exception):
        pass

    def capture():
        if not frames:
            raise Exhausted
        return frames.pop(0)

    def observe_frame(*_, **__):
        session.frame = settled_hub_capture(capture(), capture, lambda _: None)
        if session.frame is None:
            raise Exhausted
        rows = read(session.frame, full_frame_roi(session.frame))
        if case.get("add_prompt"):
            rows = [*rows, dict(text="确认购买", box=[699,401,117,31], confidence=.03)]
        session.rows = rows
        session.text = "".join(v["text"].replace(" ", "") for v in rows)
        session.n += 1

    session.read = observe_frame
    session.record = lambda *_, **__: None
    try:
        observe_frame()
        result = session._daily_home_target(False, review_wallet(None, None), None)
    except Exhausted:
        return []
    except RuntimeError as error:
        if str(error).startswith(("popup guard:", "每日赛事入口存在消费或弹窗风险")):
            return []
        raise
    if not result:
        return []
    selected, (x, y) = result
    return ["entry" if selected else "tab", x, y]


class _EndOfLootReplay(Exception):
    pass


def _offline_loot(frames, read, *, prompt=False, every_frame=False):
    """Use the live readers on pinned captures only. No controller, sleep or filesystem writes."""
    from ma9_agent.daily_loot import Loot
    from ma9_agent.mp_observation import FrameReader

    def refuse(*args):
        raise _EndOfLootReplay

    def capture(_):
        if not frames:
            raise _EndOfLootReplay
        return frames.pop(0)

    def recognize(_, image, roi, **kwargs):
        rows = read(image, roi, **kwargs)
        if prompt and (every_frame or not frames) and tuple(roi) == full_frame_roi(image):
            return [*rows, dict(text="确认购买", box=[699,401,117,31], confidence=.03)]
        return rows

    loot = Loot(None, ROOT, ROOT)
    loot.reader = FrameReader(capture, recognize, lambda: None)
    loot.tap = loot.save = refuse
    loot.record = lambda *a, **k: None
    loot.read = lambda delay=0: Loot.read(loot)
    return loot


def promo_sequence(case, read):
    """Compare the first proposed card after consecutive checks."""
    frames = _distinct_frames(case, range(2, 17))
    loot = _offline_loot(frames, read, prompt=case.get("add_prompt"), every_frame=True)

    def proposal(x, y, action):
        if action != "切换到零票赛事卡，跳过充值活动" or loot.n < 2:
            raise AssertionError("回放发生预期以外的输入请求")
        raise _EndOfLootReplay(x, y)

    loot.tap = proposal
    try:
        loot.read()
        loot.leave_promo()
    except _EndOfLootReplay as end:
        return list(end.args)
    return []


def loot_detail(case, read):
    """Only verify an already enabled TouchDrive detail. There is no input backend."""
    from ma9_agent.daily_loot import TITLES

    frames = _distinct_frames(case, (2,))
    car, wallet = case["car"], case["wallet"]
    if (not isinstance(car, str) or car not in TITLES or not isinstance(wallet, list)
            or len(wallet) != 2 or not all(type(n) is int and n >= 0 for n in wallet)):
        raise ValueError("战利品车辆或余额无效")

    loot = _offline_loot(frames, read, prompt=case.get("add_prompt"))
    try:
        loot.read()
        fuel = loot.verify(car, tuple(wallet))
    except _EndOfLootReplay:
        return []
    except RuntimeError as error:
        if str(error).startswith("popup guard:"):
            return []
        raise
    if frames or not fuel:
        return []
    return [loot.car_detail["vehicle_title"], loot.car_detail["rating"], fuel, loot.fuel_detail["fuel_max"]]


def account_conflict(case, read):
    """Check one pair of frames only, without advancing a timer or sending input."""
    from ma9_agent.account_conflict import _stationary_close, verified_conflict_close_target

    first, second = _distinct_frames(case, (2,))
    start = verified_conflict_close_target(first, read(first, full_frame_roi(first)))
    rows = read(second, full_frame_roi(second))
    if case.get("add_prompt"):
        rows = [*rows, dict(text="确认购买", box=[699,401,117,31], confidence=.03)]
    end = verified_conflict_close_target(second, rows)
    return list(end) if _stationary_close(first, start, second, end) else []


def match_rejection(case, read):
    """Only reproduce the close-X decision. Never call a controller."""
    from ma9_agent.mp_interruptions import QUEUE_EMPTY, Probe, Response, recognize_interruption
    from ma9_agent.mp_runtime import _verify_match_error
    candidate, *fresh = _distinct_frames(case, (4,))
    verdict = recognize_interruption(candidate, read(candidate,full_frame_roi(candidate)),
                                     stage="matching", probe=Probe.ERROR_LAYOUT)
    if verdict.response != Response.VERIFY_REJECTION or verdict.reason != QUEUE_EMPTY:
        return []

    def scan(_, frame, roi):
        words = read(frame, roi)
        if case.get("add_prompt") and frame is fresh[-1]:
            return [*words, dict(text="确认购买",box=[650,405,88,29],confidence=.02)]
        return words

    ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
    remaining = iter(fresh[1:])
    return list(_verify_match_error(ctx,fresh[0],lambda _:next(remaining),scan,QUEUE_EMPTY) or ())


def dynamic_selection(case, read):
    """Exercise the production picker with an in-memory touch log and no device."""
    from ma9_agent.device_port import StoragePaths
    from ma9_agent.mp_dynamic_reward import CHOICE, confirm_dynamic
    from ma9_agent.mp_reward_options import CatalogPicker
    from ma9_agent.mp_reward_strip import measure_strip

    images = _distinct_frames(case, range(3, 49))
    picked = {}
    swipes = []
    taps = []
    current = -1
    job = SimpleNamespace(wait=lambda: SimpleNamespace(succeeded=True))

    class Located(Exception):
        pass

    class TouchLog:
        def post_touch_down(self, x, y, **_):
            self.x = self.end = x
            return job

        def post_touch_move(self, x, y, **_):
            self.end = x
            return job

        def post_touch_up(self, **_):
            swipes.append("right" if self.end < self.x else "left")
            return job

        def post_click(self, x, y):
            if not taps:
                strip = measure_strip(images[current])
                if not strip or abs(y-strip.y(50)) > 3:
                    raise ValueError("选择点不在已核对的卡片内")
                slot, = (i+1 for i,v in enumerate(strip.centers) if abs(x-v) <= 3)
                taps.append(slot)
                if case.get("locate_only"):
                    raise Located()
            elif len(taps) == 1 and abs(x-640) <= 12 and y > images[current].shape[0]-160:
                taps.append("confirm")
            else:
                raise ValueError("额外点击或确认位置不符")
            return job

    def capture(_):
        nonlocal current
        current += 1
        if current >= len(images):
            raise ValueError("缺少独立的奖励帧")
        return images[current]

    def scan(_, frame, roi):
        labels = read(frame, roi)
        if case.get("prompt_at") == current:
            return [*labels, dict(text="确认购买", box=[697, 404, 112, 34], confidence=.01)]
        return labels

    ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=TouchLog()))
    picker = CatalogPicker(ROOT, case["choices"]) if case.get("choices") else None
    try:
        status = confirm_dynamic(ctx, SimpleNamespace(reason=CHOICE), capture_fn=capture,
                                 ocr_fn=scan, sleep=lambda _: None, dynamic_reward_picker=picker,
                                 storage=StoragePaths.desktop(ROOT), receipt=picked)
    except Located:
        status = "located"
    return [status or "confirmed", swipes, taps, picked.get("model", ""), picked.get("quantity", 0)]


def earned_receipt(case, read):
    """Run the production receipt verifier against distinct, hash-pinned frames."""
    from ma9_agent.common_popups import classify_common_popup
    from ma9_agent.device_port import StoragePaths
    from ma9_agent.mp_event_rewards import _classic_receipt_page, classic_pack_target, classic_receipt_target

    frames = _distinct_frames(case, (3,4))
    ctx = SimpleNamespace(storage=StoragePaths.desktop(ROOT), tasker=SimpleNamespace(stopping=False))
    row = dict(start_sent=True, entered=True, race_finished=True, result_confirmed=True,
               multiplier_declined=True, result_evidence=["result_screen","settlement_ocr"])
    if case.get("direct_after_ad"):
        row.pop("multiplier_declined")
        row.update(start_attempted=True, ad_declined=True, settled=False, returned=False,
                   lobby=dict(league_source="rating_threshold"),
                   race_summary=dict(status="finished_race", stop_reason="screen:result"),
                   settlement_rewards=case["race_result"])
    cards = case["kind"] == "diamond_cards"
    if case["kind"] == "dynamic_receipt":
        row.update(dynamic_reward_claimed=True, dynamic_card=case["picked"])
    if cards:
        row.update(league_preview_closed=True, promotion_observed=True, promotion_claimed=True,
                   promotion_claims=["钻石"], player_league="翡翠",
                   lobby=dict(league="翡翠", league_source="rating_threshold"))
        if case.get("after_first"):
            row.update(promotion_receipt="cards", promotion_receipts=["cards"], diamond_pages=[1])
    def scan(_, frame, roi):
        words = read(frame,roi)
        if case.get("add_prompt"):
            words = [*words, dict(text="确认购买", box=[699,401,117,31], confidence=.03)]
        return words
    frames_iter = iter(frames[1:])
    first = frames[0]
    labels = scan(ctx,first,full_frame_roi(first))
    popup = classify_common_popup(labels,frame=first,allow_settlement=True)
    proof = {}
    def line(frame,roi):
        return read(frame,roi,only_rec=True,model="english_v4")
    verifier = classic_receipt_target if cards else classic_pack_target
    options = dict(read_line=line) if cards else dict(read_brand=line)
    try:
        target = verifier(ctx,row,first,labels,popup,capture_fn=lambda _:next(frames_iter),
                          ocr_fn=scan,sleep=lambda _:None,evidence=proof,**options)
    except StopIteration as exc:
        raise ValueError("缺少后续独立观测帧") from exc
    if not target:
        return []
    if case["kind"] == "dynamic_receipt":
        return [row["dynamic_card"]["model"], row["dynamic_card"]["quantity"]]
    if case["kind"] == "classic_trades":
        page = _classic_receipt_page(first, labels, popup, storage=ctx.storage, carousel=True, read_brand=line)
        if not page or not isinstance(page[1], tuple) or not page[1]:
            raise ValueError("未验证交易标志和奖励金额")
        return [card[2] for card in page[1]]
    if case["kind"] == "classic_parts":
        page = _classic_receipt_page(first,labels,popup,storage=ctx.storage,carousel=True)
        if not page or not isinstance(page[1],str) or not page[1].startswith("parts:"):
            raise ValueError("零件回执与已核实的继续按钮不符")
        return [page[1]]
    if cards:
        return [proof["diamond_page"]]
    award = proof["currencies"]
    return [award.coins,*award.tokens]


def moving_plate(case, read):
    """Full rolling title and three fresh clean detail reads. No controller."""
    from ma9_agent.common_popups import classify_common_popup
    from ma9_agent.mp_detail_match import _verify_detail, rolling_title

    frames = _distinct_frames(case, range(3, 33))
    card = dict(vehicle_title=case["title"], rating=case["rating"])
    performance = performance_gate(ranks(), card["vehicle_title"], card["rating"])
    if performance["reason"]:
        return []
    fuel, capacity = case["fuel"]
    selection = dict(card=card, performance=performance,
                     detail=dict(fuel_cur=fuel, fuel_max=capacity, touchdrive_on=True))
    coverage = []
    streak = 0
    for frame in frames:
        words = read(frame, full_frame_roi(frame))
        if classify_common_popup(words, frame=frame, allow_settlement=True):
            return []
        reason, detail = _verify_detail(frame, words, selection)
        if reason not in (None, "vehicle_changed", "unsafe_detail"):
            return []
        matched = rolling_title(words, selection, ranks(), coverage, frame=frame)
        clean = matched and reason != "unsafe_detail" and detail["playable"]
        streak = streak + 1 if clean else 0
    return [performance["model"], card["rating"]] if streak >= 3 else []


def promotion_sequence(case, read):
    """Replay a preview, chest and successive reveals from one earned result, with no input port."""
    from ma9_agent import mp_event_rewards as rewards
    from ma9_agent.common_popups import classify_common_popup
    from ma9_agent.device_port import StoragePaths
    from ma9_agent.mp_promotion_cards import PromotionPages
    from ma9_agent.popup_model import CommonPopupKind

    frames = _distinct_frames(case, range(11, 47, 5))
    if "prompt_at" in case and (type(case["prompt_at"]) is not int or not 0 <= case["prompt_at"] < len(frames)):
        raise ValueError("风险提示必须绑定到本次回放中的一帧")
    ctx = SimpleNamespace(storage=StoragePaths.desktop(ROOT), tasker=SimpleNamespace(stopping=False))
    tier = case["league"]
    row = dict(start_sent=True, entered=True, race_finished=True, result_confirmed=True,
               result_evidence=["result_screen", "settlement_ocr"], multiplier_declined=True,
               lobby=dict(league=tier, league_source="rating_threshold"), player_league=tier)
    pages = PromotionPages()

    def scan(_, image, roi):
        words = read(image, roi)
        if "prompt_at" in case and image is frames[case["prompt_at"]]:
            return [*words, dict(text="确认购买", box=[699,401,117,31], confidence=.03)]
        return words

    def sample(i):
        image = frames[i]
        words = scan(None, image, full_frame_roi(image))
        return image, words, classify_common_popup(words, frame=image, allow_settlement=True)

    def target(i, verify, **kwargs):
        following = iter(frames[i+1:i+3])
        return verify(ctx, row, *sample(i), capture_fn=lambda _:next(following), ocr_fn=scan,
                      sleep=lambda _:None, **kwargs)

    league = rewards.next_classic_chest_league(row)
    if not league or not target(0, rewards.league_preview_target):
        return []
    row.update(league_preview_closed=True)
    if not target(3, rewards.classic_chest_target):
        return []
    row.update(promotion_claimed=True, promotion_claims=[league], promotion_observed=True)
    proof = [league]
    for i in range(6, len(frames), 5):
        for j in (i, i+1):
            image, words, popup = sample(j)
            if popup and popup.kind != CommonPopupKind.REWARD_ANIMATION:
                return []
            point = pages.reveal.observe(j, image, words)
            if bool(point) != (j == i+1):
                return []
        if not target(i+2, rewards.classic_receipt_target, pages=pages):
            return []
        first, words, popup = sample(i+2)
        receipt = rewards._classic_receipt_page(first, words, popup, storage=ctx.storage)
        if not receipt or isinstance(receipt[1], str):
            return []
        proof.append([trade[2] for trade in receipt[1]])
        pages.remember(first)
        row.setdefault("promotion_receipts", []).append("cards")
        row.update(promotion_receipt="cards")
    return proof


def trial_promotion_sequence(case, read):
    """Replay moving preview -> claim -> interim lobby -> reveal -> receipt without a controller."""
    from ma9_agent import mp_event_rewards as rewards
    from ma9_agent.common_popups import classify_common_popup
    from ma9_agent.device_port import StoragePaths
    from ma9_agent.gauntlet_guard import DailyGuard, Halt
    from ma9_agent.mp_event_runtime import EventSession

    frames = _distinct_frames(case, range(14, 32))
    at = case.get("prompt_at")
    if at is not None and (type(at) is not int or not 0 <= at < len(frames)):
        raise ValueError("确认提示帧越界")
    ctx = SimpleNamespace(storage=StoragePaths.desktop(ROOT), tasker=SimpleNamespace(stopping=False))
    lobby = dict(title=Event.TRIAL.value, league=case["league"], rating=case["rating"], unranked=False)
    row = dict(start_sent=True, entered=True, race_finished=True, result_confirmed=True,
               result_evidence=["result_screen", "settlement_ocr"], event_last_continue="skip_ad",
               player_league=lobby["league"], lobby=lobby)
    actions = []

    class ReplayGuard(DailyGuard):
        def tap(self, point, reason):
            actions.append(reason)

    def ocr(_, image, roi):
        words = read(image, roi)
        if at is not None and image is frames[at]:
            return [*words, dict(text="确认消费", box=[699, 401, 117, 31], confidence=.03)]
        return words

    def sample(image):
        words = ocr(ctx, image, full_frame_roi(image))
        return image, words, classify_common_popup(words, frame=image, allow_settlement=True)

    stream = iter(frames[2:])
    def capture(_):
        return next(stream)

    if not rewards.league_preview_transition(*sample(frames[0]), row):
        return []
    if not rewards.league_preview_target(ctx, row, *sample(frames[1]), capture_fn=capture, ocr_fn=ocr,
                                         sleep=lambda _: None):
        return []
    row["league_preview_closed"] = True
    session = EventSession(Event.TRIAL, ROOT)
    session.guard = ReplayGuard(ctx, capture, ocr, lambda _: None, None)
    session.lobby = SimpleNamespace(**lobby)
    try:
        if not session.promotion_reward(row, *sample(capture(ctx))):
            return actions
        if session.advance_promotion_receipt(row, *sample(capture(ctx))) != "tokens":
            return actions
    except Halt:
        return actions
    if next(stream, None) is not None or not row.get("trial_token_closed"):
        raise ValueError("晋级回执未按序核完")
    award = row["event_promotion"]
    return [award["league"], award["blue_tokens"], *actions]


def pass_unlock(case, read):
    """Observe the actual close request. No target reaches a controller."""
    from ma9_agent import common_popups as pop
    from ma9_agent.device_port import CallableDevicePort, AndroidContextBridge, StoragePaths
    items = [case, *case["more"]]
    if len(items) != 3 or len({item["sha256"] for item in items}) != 3:
        raise ValueError("通行证复核需要三张不同的原帧")
    frames = iter(load_pinned_frame(item)[0] for item in items)
    sent = []
    def request(x, y, *_):
        sent.append([x, y])
        return False
    port = CallableDevicePort(capture_fn=lambda: next(frames), ocr_fn=read, tap_fn=request)
    ctx = AndroidContextBridge(port, storage=StoragePaths.desktop(ROOT))
    frame = next(frames)
    words = read(frame, full_frame_roi(frame))
    raw = pop.classify_common_popup(words, frame=frame, allow_settlement=True)

    def observe_next(_, image, roi):
        current = read(image, roi)
        if case.get("add_prompt"):
            current = [*current, dict(text="确认", box=[575,402,86,38], confidence=.01)]
        return current

    io = dict(capture_fn=lambda _: next(frames), ocr_fn=observe_next, sleep=lambda _: None)
    frame, words, det = pop.review_pass_sample(ctx, frame, words, raw, **io)
    if not det or det.reason != pop.PASS_UNLOCK_CHECK:
        return []
    pop.close_verified_pass_unlock(ctx, frame, det, first_words=words, **io)
    if not sent:
        return []
    level = det.metadata.get("pass_level") or pop._pass_controls(frame, words, context=ctx)
    return [level, *sent]


def repeated_plate(case, read):
    """Check the two independently captured detail plates against the original list."""
    from ma9_agent.mp_classic_screen import read_mp_detail_status
    from ma9_agent.mp_detail_match import _verify_detail, model_glyph_evidence, repeated_model_proof
    title, rating = case["vehicle"], case["rating"]
    if case["sha256"] == case["next"]["sha256"]:
        raise ValueError("不能用同一张详情图重复核准")
    first, _ = load_pinned_frame(case)
    rows = read(first, full_frame_roi(first))
    plate = Nameplate.read(rows, frame=first)
    observed = _norm_car_key(" ".join(t for _, _, t in sorted(plate.names)))
    status = read_mp_detail_status(first, rows, require_verified_fuel=True)
    if plate.conflict or not status.playable or plate.rating != rating:
        return False
    sel = dict(initial_detail_title=observed, detail=status.to_dict(),
               card=dict(vehicle_title=title, rating=rating, fully_visible=True),
               performance=performance_gate(ranks(), title, rating))
    sel["_model_seed"] = model_glyph_evidence(rows, sel, ranks())
    frame, _ = load_pinned_frame(case["next"])
    words = read(frame, full_frame_roi(frame))
    reason, evidence = _verify_detail(frame, words, sel)
    if reason != "vehicle_changed" or not sel["_model_seed"]:
        return False
    ok, _ = repeated_model_proof(words, sel, ranks(), evidence, frame=frame)
    return evidence.get("catalog_title_verified",False) if ok else False


def observe(case, read):
    if case["kind"] == "pass_unlock":
        return pass_unlock(case, read)
    if case["kind"] == "repeated_plate":
        return repeated_plate(case, read)
    if case["kind"] == "moving_plate":
        return moving_plate(case, read)
    if case["kind"] == "promotion_sequence":
        return promotion_sequence(case, read)
    if case["kind"] == "trial_promotion_sequence":
        return trial_promotion_sequence(case, read)
    if case["kind"] == "promo_sequence":
        return promo_sequence(case, read)
    if case["kind"] == "daily_home":
        return daily_home(case, read)
    if case["kind"] == "account_conflict":
        return account_conflict(case, read)
    if case["kind"] == "loot_detail":
        return loot_detail(case, read)
    if case["kind"] == "match_rejection":
        return match_rejection(case, read)
    if case["kind"] == "trial_prestart":
        return trial_prestart(case, read)
    if case["kind"] == "dynamic_selection":
        return dynamic_selection(case, read)
    if case["kind"] in ("classic_currencies","classic_parts","diamond_cards","dynamic_receipt","classic_trades"):
        return earned_receipt(case, read)
    frame, _ = load_pinned_frame(case)
    rows = read(frame, full_frame_roi(frame))
    kind = case["kind"]
    if kind in ("classic_pack", "trial_fade", "trial_promotion", "trial_coins", "refusal_fade"):
        from ma9_agent.mp_event_rewards import _classic_receipt_page, promotion_card, trial_preview_wait
        from ma9_agent.common_popups import classify_common_popup
        from ma9_agent.vision_nodes import StoragePaths
        if case.get("add_prompt"):
            rows = [*rows, dict(text="确认购买", box=[699,401,117,31], confidence=.03)]
        det = classify_common_popup(rows, frame=frame, allow_settlement=True)
        if kind == "refusal_fade":
            from ma9_agent.mp_event_rewards import reward_badge_wait, settlement_button
            if reward_badge_wait(rows, det, frame=frame):
                return "wait"
            # A second OCR engine may see the actual star. The dim control
            # still cannot authorize another click.
            if det and det.reason == "settlement_miss_out_skip_ad" and det.target:
                return settlement_button(frame, rows, det.target) or "wait"
            return "stop"
        if kind == "trial_fade":
            return trial_preview_wait(frame, rows, det)
        if kind == "trial_promotion":
            reward = promotion_card(Sample(frame, rows, None, None))
            return [reward.league, reward.amount] if reward else []
        if kind == "trial_coins":
            page = _classic_receipt_page(frame, rows, det, storage=StoragePaths.desktop(ROOT))
            return page[1] if page else False
        page = _classic_receipt_page(frame, rows, det, storage=StoragePaths.desktop(ROOT), carousel=True,
                                     read_brand=lambda image, roi: read(image, roi, only_rec=True, model="english_v4"))
        if not page:
            return []
        return [page[1]] if isinstance(page[1],str) else [item[2] for item in page[1]]

    def line(pixels, roi, model="english_v4"):
        return read(pixels, roi, only_rec=True, model=model)

    def local(roi):
        return read(frame, roi)

    if kind in ("promo_loot", "loot_trade", "loot_bundle", "selected_loot"):
        from ma9_agent.daily_loot import Loot
        from ma9_agent.device_port import CallableDevicePort
        port = CallableDevicePort(capture_fn=lambda:frame,ocr_fn=read)
        loot = Loot(port,ROOT,ROOT)
        loot.reader = SimpleNamespace(read=lambda _,img,roi,**kw:read(img,roi,**kw))
        if case.get("add_prompt"):
            rows = [*rows,dict(text="确认购买",box=[699,401,117,31],confidence=.03)]
        loot.frame,loot.rows = frame,rows
        loot.text = "".join(w["text"] for w in rows)
        if kind == "selected_loot":
            try:
                entry = loot.loot_entry()
            except RuntimeError:
                return "stop"
            return "enter" if entry else "wait"
        if kind == "loot_bundle":
            proof = loot.trade_page(earned_currency=True)
            if proof and not proof.target:
                return "wait"
            if not proof or not proof.currencies:
                return []
            return [proof.cards[0][-1], proof.currencies.coins, *proof.currencies.tokens]
        if kind == "loot_trade":
            # A single frame only classifies the earned cards. It never
            # supplies a Continue point or replaces review_trade_prize().
            page = loot.trade_prize()
            if not page:
                return []
            return [digits for _,digits in page[0]] if page[1] else "wait"
        candidate = loot.free_card_beside_promo()
        return list(loot._promo_card_point) if candidate else []
    if kind == "classic_miniature":
        from ma9_agent.mp_detail_match import miniature_model
        title, rating = case["vehicle"], case["rating"]
        sel = dict(card=dict(vehicle_title=title,rating=rating,fully_visible=True),
                   performance=performance_gate(ranks(),title,rating))
        return miniature_model(frame,rows,sel,ranks(),lambda roi:line(frame,roi)) or False
    if kind == "classic_pulse":
        from ma9_agent.button_frames import play_pulse
        from ma9_agent.mp_classic_screen import detail_fuel_rows, read_mp_detail_status
        from ma9_agent.mp_runtime import MP_DETAIL_START_RACE_TAP_720P
        from ma9_agent.viewport import layout_of_frame
        point = layout_of_frame(frame).point_to_canvas(
            MP_DETAIL_START_RACE_TAP_720P, "right", v_anchor="bottom")
        pulse = bool(play_pulse(frame, point))
        rows = [*rows, *detail_fuel_rows(frame, rows, local, pulse=pulse)]
        detail = read_mp_detail_status(frame, rows, require_verified_fuel=True)
        result = [pulse, bool(detail.playable), detail.fuel_cur, detail.fuel_max,
                  Nameplate.read(rows, frame=frame).rating]
        if case.get("include_label"):
            from ma9_agent.mp_classic_screen import detail_label_state
            result.append(detail_label_state(frame, rows, detail.play_button_text))
        return result
    if kind == "trial_detail":
        from ma9_agent.device_port import CallableDevicePort
        from ma9_agent.mp_event_runtime import read_digits
        from ma9_agent.mp_event_selection import detail_car, Listing
        listing = Listing(**case["listing"])
        evidence = {}
        port = CallableDevicePort(capture_fn=lambda: frame, ocr_fn=read)
        found = detail_car(Sample(frame, rows, None, None), listing, lambda roi: read_digits(port, frame, roi),
            catalog=catalog_for_events(ROOT),
            reread=local, evidence=evidence)
        return [found.title,found.score,found.fuel,found.access.value] if found else [evidence["stage"]]
    if kind == "choice":
        from ma9_agent.common_popups import classify_common_popup
        from ma9_agent.device_port import StoragePaths
        from ma9_agent.mp_dynamic_reward import _choice
        popup = classify_common_popup(rows, frame=frame, allow_settlement=True)
        choice = _choice(frame, rows, popup, StoragePaths.desktop(ROOT))
        return [choice.label, choice.quantity, choice.lit] if choice else None
    if kind == "lobby":
        from ma9_agent.mp_classic_screen import read_mp_lobby_status
        from ma9_agent.mp_stats import parse_top_bar_currencies
        lobby = read_mp_lobby_status(rows, frame=frame, bundle_root=ROOT, read_score=line).to_dict()
        currency = parse_top_bar_currencies(rows, frame=frame)
        return [lobby["on_intro_screen"], lobby["league"], lobby["rating"], lobby["milestone_score"],
                currency["blue_tokens"], currency["coins"]]
    if kind in ("promotion", "receipt"):
        from ma9_agent.common_popups import classify_common_popup
        from ma9_agent.device_port import StoragePaths
        from ma9_agent.mp_event_rewards import _classic_chest_page, _classic_receipt_page
        popup = classify_common_popup(rows, frame=frame, allow_settlement=True)
        storage = StoragePaths.desktop(ROOT)
        if kind == "promotion":
            point = _classic_chest_page(frame, rows, popup, case["league"], storage=storage,
                                        read_badge=lambda image, roi: read(image, roi))
            return bool(point)
        result = _classic_receipt_page(frame, rows, popup, storage=storage)
        if not result:
            return None
        return result[1] if isinstance(result[1], str) else [t[2] for t in result[1]]
    if kind == "trial_crest":
        from ma9_agent.common_popups import classify_common_popup, hub_reference, navigation_wait
        from ma9_agent.screen_risk import risk_words
        if case.get("add_prompt"):
            rows = [*rows, dict(text="￥6", box=[690,166,22,19], confidence=.01)]
        popup = classify_common_popup(rows, frame=frame, allow_settlement=True)
        if popup or risk_words(rows):
            if navigation_wait(frame, rows, popup) != "recheck_price":
                return False
        return bool(hub_reference(frame, rows))
    if kind == "hub":
        result = [route(frame, rows, goal, None, skip_unlisted=True) for goal in ("classic", Event.TRIAL)]
        return [action[1] if action and action[0] == "ready" else None for action in result]
    if kind == "trial":
        options = SimpleNamespace(event=Event.TRIAL, league=case["league"])
        page = Sample(frame, rows, None, None)
        if case.get("first") and not series_origin(page, Event.TRIAL, reread=local,
                                                  read_line=lambda roi: line(frame, roi, "")):
            return None
        cars = survey_page(page, options, catalog_for_events(ROOT),
                               lambda roi: "".join(z["text"] for z in local(roi)), lambda: None, reread=local,
                               read_line=lambda roi: line(frame, roi, ""))
        return [[car["title"], car["score"], list(car["fuel"])] for car, listing in cars
                if listing is not None and not car.get("reason")]
    if kind in ("classic", "list_name"):
        cards = scan_mp_viewport(frame, ocr_words=rows)["cards"]
        cards = [recheck_gold_card_rating(frame,c,ranks(),line) for c in cards if c.fully_visible]
        if kind == "classic":
            return [[c.vehicle_title, c.rating, c.fuel_status] for c in cards]
        detail, _ = load_pinned_frame(case["detail"])
        plate = Nameplate.read(read(detail, full_frame_roi(detail)), frame=detail)
        name = _norm_car_key(" ".join(t for _, _, t in sorted(plate.names)))
        matches = [c for c in cards if c.rating == plate.rating]
        if plate.conflict or len(matches) != 1 or not plate.rating:
            return None
        card = matches[0]
        sel = dict(initial_detail_title=name, card=card.to_dict(),
                   performance=performance_gate(ranks(), name, plate.rating))
        resolved = (_norm_car_key(card.vehicle_title) if _norm_car_key(card.vehicle_title) == name
                    else checked_list_title(frame, sel, ranks(), line))
        return [resolved, plate.rating]
    if kind == "hall":
        reward = hall_cards(frame, rows, daily.image_folder(ROOT))
        preview = preview_coins(frame,rows)
        return [list(preview) if isinstance(preview,tuple) else preview,
                reward and reward["coins"], reward and reward["tokens"]]
    if kind == "credits":
        goals = credits.credit_goals(frame, rows, reread=lambda roi: line(frame, roi, ""))
        return [credits.credit_title(frame, rows), [goal.done for goal in goals],
                credits.best_time(frame, rows), credits.no_best_time(frame, rows)]
    if kind == "fastest":
        car = credits.highest_owned(frame, rows, daily.catalog(ROOT), local)
        return [car.name, car.rating, car.second] if car else None
    raise ValueError("未知场景类型")


def compare(cases, readers):
    if not cases or len(readers) != 2:
        raise ValueError("需要固定样本和两套识别引擎")
    result = []
    for index, case in enumerate(cases):
        pair = [observe(case, read) for read in readers]
        passed = case["expected"] is not None and pair[0] == pair[1] == case["expected"]
        result.append(dict(index=index, kind=case["kind"], passed=passed, sha256=case["sha256"]))
    return dict(passed=all(item["passed"] for item in result), total=len(result), results=result)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cases", required=True, type=Path)
    ap.add_argument("--portable", required=True, type=Path)
    ap.add_argument("--mobile", type=Path, default=ROOT / "android/app/src/main/assets/ma9_bundle")
    args = ap.parse_args()
    cases = json.loads(args.cases.read_bytes())
    result = compare(cases, engines(args.portable.resolve()/"resource",args.mobile.resolve()/"ocr"))
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
