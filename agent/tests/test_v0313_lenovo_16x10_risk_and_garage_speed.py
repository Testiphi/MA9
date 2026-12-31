"""Real page readers, synthetic control frames and a timed offline DevicePort."""
from dataclasses import replace
import json
from types import SimpleNamespace as NS

import numpy as np
import pytest

from ma9_agent import android_host_ext, game_client
from ma9_agent.account_memo import AccountMemoStore
from ma9_agent.engine import account_memo, garage_scan as scan, menu_evidence as menu, mp_pages
from ma9_agent.engine.account_memo_boundaries import LENOVO_PACKAGE, register_android_channels
from ma9_agent.engine.channel_login_overlay import needs_consent
from ma9_agent.engine.car_picker.picker import CarPicker
from ma9_agent.engine.car_picker.scroll_driver import stationary_garage
from ma9_agent.engine.cycle_bridge import format_android_mp_result
from ma9_agent.engine.evidence import Control, Observation, PageCatalog, Risk
from ma9_agent.engine.garage_scan_fast import confirmation_roi, stationary
from ma9_agent.engine.route_recorder import LiveRouteActions, recording_status_text
from ma9_agent.viewport import capture_canvas
from test_v0312_mp_widescreen_and_garage_scan import replay


def word(text, x, y, score=.99):
    return dict(text=text, confidence=score, box=[x-24, y-10, 48, 20])


def test_lenovo_binding(tmp_path, monkeypatch):
    pkg = "com.aligames.kuang.kybc.lenovo"
    other = game_client.CLIENTS["小米"][0]
    # Isolate the Android registry from this desktop interpreter.
    monkeypatch.setattr(android_host_ext, "CLIENTS", game_client.CLIENTS.copy())
    monkeypatch.setattr(android_host_ext, "CHANNEL_BY_PACKAGE", game_client.CHANNEL_BY_PACKAGE.copy())
    register_android_channels(android_host_ext.CLIENTS, android_host_ext.CHANNEL_BY_PACKAGE)
    result = json.loads(android_host_ext.sync_detected_channels_json(tmp_path, json.dumps([pkg, pkg+".fake"])))
    assert result["selected_package"] == LENOVO_PACKAGE == pkg and result["selected_channel"] == "联想"
    context = NS(daily_game_port=NS(inspect=lambda: pkg))
    assert game_client.wake(context, inspect_only=True)["foreground"] == "联想"
    path = tmp_path / "account_memo.json"
    owner = AccountMemoStore(path, channel_package=pkg)
    owner.record_owned_vehicle("only-here")
    monkeypatch.setenv("MA9_ACCOUNT_MEMO_PATH", str(owner.path))
    assert scan._Scan(NS(), pkg, 110, None, None).memo.path == owner.path
    account_memo.get_account_memo_store().record_event_memo("solo", "event", "pass_locked")
    assert owner.should_skip_event("solo", "event")[0]
    for probe in (AccountMemoStore(path), AccountMemoStore(path, channel_package=other),
                  AccountMemoStore(path, channel_package=pkg, account_anchor="alt")):
        assert probe.path != owner.path
        assert not probe.get_owned_vehicle_ids() and not probe.should_skip_event("solo", "event")[0]
    assert owner.get_owned_vehicle_ids() == {"only-here"}


@pytest.mark.parametrize("sdk", ["联想游戏中心", "Lenovo", "乐商店"])
def test_sdk_badge_and_gate(sdk):
    assert not needs_consent([word(sdk, 30, 160)])
    for text in ("授权登录", "用户协议", "隐私政策"):
        assert needs_consent([word(sdk, 30, 160), word(text, 640, 360)])


def test_recorder():
    live = LiveRouteActions(lambda *a, **k: None)
    assert live.status_text == recording_status_text("Armed") == "待进局录制"
    live.race_started()
    assert live.status_text == recording_status_text("Recording") == "局内录制中"


@pytest.fixture(params=[(1280, 800), (2560, 1600), (3040, 1904)])
def tablet(request):
    width, height = request.param
    frame = capture_canvas(np.full((height, width, 3), 32, np.uint8))[0]
    frame[:50] = 245
    for x, y in ((32, 28), (42, 16), (42, 40)):
        frame[y:y+4, x:x+4] = 4
    frame[132:135, 546:574] = (100, 0, 240)
    return frame


def observe(frame, page, *extra):
    rows = ((word("经典系列赛", 220, 146), word("排行榜", 230, 725), word("奖励", 610, 725),
             word("选车", 1100, 730)) if page == "lobby" else (word("车辆选择", 225, 100),))
    rows += (word("充值+", 970, 65), word("蓝币", 740, 62), word("联想游戏中心", 28, 165))
    catalog = PageCatalog(mp_pages.multiplayer_pages())
    return menu.resolve_menu(catalog.read(Observation(1, 0., frame, rows+extra)), catalog)


@pytest.mark.parametrize("page", ["lobby", "garage"])
def test_static_wallet(tablet, page):
    seen = observe(tablet, page)
    assert seen.page == page and seen.risk.level == Risk.CLEAR
    assert seen.raw.level == Risk.OFFER and not menu.navigation_modal(seen)
    target = seen.read.controls["选车" if page == "lobby" else "返回"]
    assert menu.navigation_risk(seen, target).level == Risk.CLEAR
    assert menu.navigation_risk(seen, Control("返回", (970, 65))).level == Risk.DIALOG
    if page == "garage":
        card = NS(box=(120, 240, 440, 220), fuel=3, vehicle_id="A", uncertain=False)
        assert not menu.vehicle_card_tap_risk(seen, card, (340, 340))
        blocked = observe(tablet, page, word("未解锁礼包", 400, 268))
        assert blocked.risk.level == Risk.CLEAR
        assert menu.vehicle_card_tap_risk(blocked, card, (340, 340))


@pytest.mark.parametrize("page", ["lobby", "garage"])
def test_checkout_always_vetoes(tablet, page):
    for text in ("¥68", "￥6.00", "6元", "RMB", "立即购买", "充值", "50蓝币", "代币100", "确认支付", "花费代币",
                 "购买50代币", "花费30蓝币", "充值6元", "消耗10点券", "购买：50", "购买蓝币",
                 "50代币购买", "使用50蓝币", "点券兑换", "解锁30", "50 TOKENS PURCHASE", "BUY 50 TOKENS", "TOKENS BUY",
                 "解锁礼包 RMB", "使用50", "购买50", "50购买", "兑换：50", "购买 50 个", "充值+60"):
        seen = observe(tablet, page, word(text, 675, 540, .15))
        assert menu.navigation_modal(seen), text
        assert menu.navigation_risk(seen, Control("返回", (40, 30))).level == Risk.DIALOG
        assert menu.vehicle_card_tap_risk(seen, None, (340, 340))
    seen = observe(tablet, page, word("购", 655, 460), word("买", 704, 460), word("取消", 300, 560))
    assert menu.navigation_modal(seen)
    assert menu.navigation_modal(observe(tablet, page, word("50", 1080, 717), word("兑换", 1132, 717)))
    assert not menu.navigation_modal(observe(tablet, page, word("50", 1080, 180), word("兑换", 1132, 717)))


def test_rmb_requires_amount_for_global_spend_but_stays_local_on_tablet(tablet):
    from ma9_agent.screen_risk import risk_words

    assert not risk_words([word("RMB", 340, 210)])
    for text in ("RMB 30", "30RMB", "RMB:6", "¥6"):
        assert risk_words([word(text, 630, 420)])
        assert menu.navigation_modal(observe(tablet, "lobby", word(text, 630, 420)))
    assert risk_words([word("RMB", 630, 420), word("30", 680, 420)])


def test_vehicle_numbers_and_task_counts_are_not_prices(tablet):
    for text in ("使用Mazda RX-7 Spirit R完成比赛", "使用 Mazda RX-7 Spirit R 完成比赛", "解锁3项条件",
                 "使用911 GT3完成比赛", "使用50次氮气", "使用RX-7", "驾驶F50完成3场比赛"):
        assert not menu.navigation_modal(observe(tablet, "lobby", word(text, 640, 400))), text
    assert menu.navigation_modal(observe(tablet, "lobby", word("使用RX-7", 630, 400), word("50蓝币", 680, 400)))


def test_wallet_and_negative_rank_are_not_a_dialog(tablet):
    balance = word("蓝币1234", 840, 50)
    for status in ("排名未确定", "未确定", "不确定", "待确定", "未确认"):
        seen = observe(tablet, "lobby", balance, word(status, 650, 390))
        assert not menu.navigation_modal(seen) and seen.risk.level == Risk.CLEAR
        assert seen.page == "lobby" and seen.raw.level == Risk.OFFER
    assert not menu.navigation_modal(observe(tablet, "lobby", balance, word("取消", 650, 390)))
    assert menu.navigation_modal(observe(tablet, "lobby", balance, word("购买此包", 650, 315),
                                         word("确定", 680, 525)))
    for x, y in ((680, 494), (1150, 728)):
        frame = tablet.copy()
        frame[y:y+18, x:x+18] = (222, 126, 15)
        seen = observe(frame, "lobby", balance)
        assert not menu.navigation_modal(seen)
        assert menu.button_risk(seen.obs, (x+9, y+9))


@pytest.mark.parametrize("height", [720, 800])
def test_balance_without_recharge_and_negative_rank(height):
    frame = np.full((height, 1280, 3), 32, np.uint8)
    frame[:50] = 245
    for x, y in ((32, 28), (42, 16), (42, 40)):
        frame[y:y+4, x:x+4] = 4
    rows = (word("经典系列赛", 220, 146), word("排行榜", 230, height-75), word("奖励", 610, height-75),
            word("选车", 1100, height-70), word("蓝币1234", 840, 50))
    catalog = PageCatalog(mp_pages.multiplayer_pages())
    for status in ("排名未确定", "未确定", "不确定", "待确定", "未确认"):
        seen = catalog.read(Observation(1, 0., frame, (*rows, word(status, 650, 390))))
        assert seen.page == "lobby" and seen.raw.level <= Risk.NOUN
        assert not menu.navigation_modal(seen)
        if height == 800:
            assert menu.resolve_menu(seen, catalog).risk.level == Risk.CLEAR
    danger = Observation(2, 1., frame, (*rows, word("排名未确定", 650, 390), word("确定购买", 650, 520)))
    assert menu.navigation_modal(danger)


def test_picker_only_accepts_proven_garage_and_clear_contact(tablet):
    seen = observe(tablet, "garage")
    assert CarPicker._clean(seen) and seen.raw.level == Risk.OFFER
    assert not CarPicker._clean(replace(seen, page="detail"))
    for page in ("daily_event_garage", "loot_garage"):
        assert CarPicker._clean(replace(seen, page=page))
    assert not CarPicker._clean(replace(seen, read=replace(seen.read, explained=())))
    for attr in ("modal", "hazard"):
        assert not CarPicker._clean(replace(seen, spec=replace(seen.spec, **{attr: True})))
    card = NS(box=(120, 240, 440, 220), fuel=3, vehicle_id="A", uncertain=False)
    samples = []
    for seq in range(1, 23):
        fresh = replace(seen, obs=replace(seen.obs, seq=seq, at=seq*.2))
        assert stationary_garage(samples, fresh) == (seq >= 4)
    for bad in (replace(seen, spec=replace(seen.spec, hazard=True)),
                replace(seen, obs=replace(seen.obs, ocr_reused=True)), replace(seen, risk=seen.raw)):
        samples.append(seen)
        assert not CarPicker._clean(bad) and not stationary_garage(samples, bad) and not samples
    for x, y in ((331, 331), (350, 319)):
        frame = tablet.copy()
        frame[y:y+18, x:x+18] = (220, 130, 20)
        frame[y+7:y+9, 305:375] = (220, 130, 20)
        assert menu.vehicle_card_tap_risk(replace(seen, obs=Observation(2, 1., frame)), card, (340, 340))
    tablet[413:431, 491:509] = (220, 130, 20)
    assert not menu.vehicle_card_tap_risk(observe(tablet, "garage"), card, (340, 340))
    tablet[280:440, 180:520] = (220, 130, 20)
    assert not menu.vehicle_card_tap_risk(observe(tablet, "garage"), card, (340, 340))


@pytest.mark.parametrize("starts,flight,phase,pending", [
    (1, False, "navigation", False), (2, False, "navigation", True),
    (1, True, "navigation", True), (1, False, "cycle_unsettled_start", True)])
def test_settled_batch_followed_by_failed_navigation(starts, flight, phase, pending):
    summary = NS(booked_rounds=1, starts_sent=starts, race_in_flight=flight, booked_coins=50,
                 facts={"phase": phase}, terminal="cycle_withheld", status_code="blocked",
                 report=NS(status="failed", reason="navigation"))
    report = format_android_mp_result(NS(_emit_log=lambda _: None), "classic", "经典", live=True, started=0,
                                      summary=summary, port_error={}, cycle=None, pilot=None, evidence_fn=None,
                                      result_cls=lambda *args: args[-1])
    assert report["rounds_settled"] == 1 and report.get("suspected_start", False) is pending
    assert ("guard_detail" in report) != pending


@pytest.mark.parametrize("unsafe", [False, True])
def test_page_change_rechecks_full_frames_before_restoring_filter(replay, monkeypatch, unsafe):
    reads = []
    def interrupted(run):
        assert replay.owned
        replay.ocr = lambda frame, roi: reads.append(roi) or [word("购买" if unsafe else "车库", 310, 400)]
        raise scan._Stop("page_changed")

    monkeypatch.setattr(scan._Scan, "scroll_pair", interrupted)
    result = scan.run_android_garage_scan(replay, channel_package="nine")
    assert reads and all(roi is None for roi in reads)
    assert result["status"] == ("risk_veto" if unsafe else "page_changed")
    assert result["filter_restore_pending"] is replay.owned is unsafe


def test_unverified_background_and_price_contact(tablet):
    catalog = PageCatalog(mp_pages.multiplayer_pages())
    seen = observe(tablet, "lobby", word("段位礼包", 342, 110))
    assert seen.risk.level == Risk.CLEAR and seen.raw.level == Risk.OFFER
    for attr in (dict(complete=False), dict(ocr_reused=True), dict(reused_from=2)):
        stale = catalog.read(replace(seen.obs, **attr))
        assert menu.resolve_menu(stale, catalog).risk.level >= Risk.OFFER
    obs = Observation(1, 0., tablet, (word("购买", 727, 400, .10),))
    assert menu.button_risk(obs, (640, 400), size=(132, 48))
    obs = Observation(1, 0., tablet, (word("充值", 970, 65),))
    assert menu.resolve_menu(catalog.read(obs), catalog).raw.level >= Risk.OFFER


def test_motion_and_safety_roi(tablet):
    second = tablet.copy()
    roi = confirmation_roi(tablet, second)
    assert stationary(tablet, second) and roi and roi[3] < len(second)
    second[280:310, 420:510] = 255
    assert not stationary(tablet, second)
    second[10, 500] = 0
    assert confirmation_roi(tablet, second) is None


def test_scroll_requires_independent_full_safety_read(tmp_path, monkeypatch):
    frame = np.full((720, 1280, 3), 32, np.uint8)
    moving = frame.copy()
    moving[280:340, 420:510] = 255
    frames = iter([moving, frame, frame.copy()])
    calls = []

    def ocr(image, roi):
        calls.append(roi)
        return [word("车库" if roi else "确认购买", 650, 350)]

    port = NS(data_root=tmp_path, capture=lambda: next(frames), ocr=ocr)
    run = scan._Scan(port, LENOVO_PACKAGE, 60, None, None)
    monkeypatch.setattr(scan, "_identify", lambda o, _: scan._View(o, "list"))
    with pytest.raises(scan._Stop, match="risk_veto"):
        run.scroll_pair()
    assert run.seq == 3 and len(calls) == 2 and calls[0] and calls[1] is None


def test_budget_295(tmp_path, monkeypatch):
    """74 windows of up to four new cars. Latencies are assumptions, not measurements."""
    from test_v0312_mp_widescreen_and_garage_scan import Port

    port = Port(tmp_path)
    clock = NS(t=0., cropped=0)
    def delay(seconds):
        clock.t += seconds

    def capture():
        delay(.045)
        frame = np.full((720, 1280, 3), 32, np.uint8)
        frame[300:320, 400:460] = min(73, port.swipes)
        return frame

    def ocr(frame, roi):
        clock.cropped += int(roi is not None)
        delay(.15 if roi else .25)
        return [word("车库", 155, 320)]

    def swipe(*args):
        delay(args[-1]/1000)
        return Port.swipe(port, *args)

    def proofs(obs, catalog, session):
        delay(.055)
        base = int(obs.frame[300, 400, 0])*4
        ids = [f"car-{i}" for i in range(base, min(base+4, 295))]
        if not obs.complete:
            ids.append(f"noise-{obs.seq}")
        return {vid: (dict(id=vid, title=vid, rank=1500, stars=3, **{"class": "D"}),
                      (80, 225, 480, 423)) for vid in ids}

    monkeypatch.setattr(scan, "time", NS(monotonic=lambda: clock.t, sleep=delay))
    monkeypatch.setattr(scan, "_identify", lambda obs, root: replace(port.view(obs, root), hint=295))
    monkeypatch.setattr(scan.processing, "effective_catalog", lambda _: ({"vehicles": []},))
    monkeypatch.setattr(scan, "_proofs", proofs)
    monkeypatch.setattr(scan.tail, "layout", lambda image: dict(
        r_marker_score=1., grid_candidate=bool(image[300, 400, 0] == 73), placeholder_score=1.,
        top=[[90, 260, 400, 180]], bottom=[], placeholder_box=[1], r_marker_box=[1]))
    port.capture, port.ocr, port.swipe = capture, ocr, swipe
    result = scan.run_android_garage_scan(port, channel_package=LENOVO_PACKAGE)
    assert result["status"] == "complete" and result["whole_inventory_complete"]
    assert result["scanned_count"] == 295 and port.swipes == clock.cropped == 75
    assert not result["filter_restore_pending"] and not port.owned and port.page == "list"
    memo = AccountMemoStore(scan.resolve_account_memo_path(tmp_path), channel_package=LENOVO_PACKAGE)
    cars = memo.export_snapshot()["owned_vehicles"]
    assert len(cars) == 295 and all(k.startswith("car-") and len(set(v["frames"])) == 2 for k, v in cars.items())
    print(f"295 cars simulated {clock.t:.2f}s, {port.swipes} swipes")
    assert clock.t <= 120
