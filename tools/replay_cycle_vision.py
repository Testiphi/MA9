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

    session = EventSession(Event.TRIAL, ROOT, number_fn=lambda *args: "".join(
        row["text"] for row in ocr(*args)))
    session.listing = Listing(**case["listing"])
    session.detail_stars = []
    session.guard = DailyGuard(SimpleNamespace(), capture, ocr, lambda _: None, None)
    try:
        session.verify()
        session.before_start()
        if len(consumed) < 2 or consumed[-1] == consumed[-2]:
            raise ValueError("发车前最后两次复核必须使用不同原图")
        status = "steady"
    except Halt as exc:
        status = str(exc)
    return [status, len(consumed), sum(x["at"] == "event_start_motion" for x in session.observations)]


def observe(case, read):
    if case["kind"] == "trial_prestart":
        return trial_prestart(case, read)
    frame, _ = load_pinned_frame(case)
    rows = read(frame, full_frame_roi(frame))
    kind = case["kind"]
    if kind in ("classic_pack", "trial_fade", "trial_promotion", "trial_coins"):
        from ma9_agent.mp_event_rewards import _classic_receipt_page, promotion_card, trial_preview_wait
        from ma9_agent.common_popups import classify_common_popup
        from ma9_agent.vision_nodes import StoragePaths
        if case.get("add_prompt"):
            rows = [*rows, dict(text="确认购买", box=[699,401,117,31], confidence=.03)]
        det = classify_common_popup(rows, frame=frame, allow_settlement=True)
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
        return [item[2] for item in page[1]] if page else []

    def line(pixels, roi, model="english_v4"):
        return read(pixels, roi, only_rec=True, model=model)

    def local(roi):
        return read(frame, roi)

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
        return [pulse, bool(detail.playable), detail.fuel_cur, detail.fuel_max,
                Nameplate.read(rows, frame=frame).rating]
    if kind == "trial_detail":
        from ma9_agent.mp_event_selection import detail_car, Listing
        listing = Listing(**case["listing"])
        evidence = {}
        found = detail_car(Sample(frame, rows, None, None), listing, lambda roi: "".join(
            item["text"] for item in local(roi)), catalog=catalog_for_events(ROOT),
            reread=local, evidence=evidence)
        return [found.title,found.score,found.fuel,found.access.value] if found else [evidence["stage"]]
    if kind == "choice":
        from ma9_agent.common_popups import classify_common_popup
        from ma9_agent.mp_dynamic_reward import _choice
        popup = classify_common_popup(rows, frame=frame, allow_settlement=True)
        choice = _choice(frame, rows, popup, lambda image, roi: line(image, roi, ""))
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
        return [preview_coins(frame,rows), reward and reward["coins"], reward and reward["tokens"]]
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
