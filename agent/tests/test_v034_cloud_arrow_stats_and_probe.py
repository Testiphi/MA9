"""Offline cloud input and display-only evidence checks."""
from datetime import datetime
import json
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from ma9_agent import free_rewards, screen_probe, stats_history
from ma9_agent.android_host import AndroidHostSession, AndroidTaskResult
from ma9_agent.android_host_ext import get_stats_history_json
from ma9_agent.engine.bridge import ANDROID_UI_OPTIONS, _BoundedJob
from ma9_agent.engine.car_picker import CarCandidate, DailyEventCarPolicy, PickerStatus, CarPicker, GarageScrollDriver
from ma9_agent.engine.chart import Outcome
from ma9_agent.engine.daily_event_host import DailyEventHost
from ma9_agent.engine.evidence import Observation, PageRead, Sighting
from ma9_agent.engine.ledger import Receipt, StartLedger
from ma9_agent.engine.purse import Purse
from ma9_agent.engine.recovery import FaultError
from ma9_agent.engine.solo_finish import SoloFinish
from ma9_agent.nav_index import ScreenObservation
from test_nav_geometry import ROOT, image, word
from test_v032_free_pack_and_shop_exit import reveal


def card(index, x, fuel):
    return CarCandidate(str(index), f"Make Model{index}", 2000+index, 3000, fuel, 5, 3, 4,
                        (x+136, 322), (x, 200, 400, 200), fuel > 0, False)


def browse(target=2, *, direct=False, unchanged=False, blocked=False, arrow=True):
    assert "car_browse_mode" in ANDROID_UI_OPTIONS
    host = Mock()
    host.tap.return_value = True
    with patch.object(DailyEventHost, "__post_init__", lambda self: None):
        port = DailyEventHost(host, {}, options={"car_browse_mode": "detail_arrow"})
    port.hunt_session = None
    port._column_memory = Mock()
    port._column_memory.tracked_keys.return_value = ()
    policy = DailyEventCarPolicy(priority_cars=(f"Make Model{target}",), allow_any_fallback=False)
    catalog = {str(i): dict(id=str(i), title=f"Make Model{i}") for i in range(30)}
    port._build_picker_policy_and_reader = Mock(return_value=(policy, SimpleNamespace(catalog=catalog)))
    garage = image(1280)
    cards = [card(0, -50, 2), card(1, 120, 0)]
    if direct:
        cards.append(card(2, 560, 2))
    checks = [Sighting(Observation(i, i, garage), "daily_event_garage") for i in (1, 2)]
    frame = image(1280)
    if arrow:
        cv2.polylines(frame, [np.int32([[1210, 342], [1228, 360], [1210, 378]])], False, (255,)*3, 4)
    def details():
        for seq in range(3, 65):
            index = 2 if direct else 1 if unchanged else (seq-3)//2 + 1
            rows = [word("Make", 250, 118), word(f"Model{index}", 250, 147)]
            if blocked:
                rows.append(word(blocked, 1220, 360))
            facts = dict(fuel=0 if index == 1 else 2, tank=5, score=2000+index,
                         playable=index > 1, touchdrive=True, price=1)
            yield Sighting(Observation(seq, seq, frame, tuple(rows)), "detail", PageRead(facts=facts))
    host.gateway.look.side_effect = details()
    with patch.object(GarageScrollDriver, "wait_settled_garage", side_effect=checks), \
         patch.object(CarPicker, "_visible", return_value=cards), patch.object(CarPicker, "pick") as swipe:
        picked = port.choose(SimpleNamespace(memo=SimpleNamespace()))
    swipe.assert_not_called()
    taps = [call.args for call in host.tap.call_args_list]
    assert host.gateway.foreign_input.call_count == len(taps)
    return picked, taps


def test_detail_arrow_selects_by_identity_with_no_swipes():
    picked, taps = browse()
    assert picked.status is PickerStatus.READY and picked.facts["vehicle_title"] == "Make Model2"
    assert picked.facts["arrow_steps"] == 1 and picked.facts["swipes"] == 0
    assert taps == [(256, 322), (1219, 360)]
    picked, taps = browse(direct=True)
    assert picked.status is PickerStatus.READY and taps == [(696, 322)]


@pytest.mark.parametrize("kwargs,count", [({"blocked": "确认购买"}, 1), ({"arrow": False}, 1),
                                           ({"blocked": "升级"}, 1), ({"blocked": "图纸"}, 1),
                                           ({"unchanged": True}, 2), ({"target": 29}, 26)])
def test_no_blind_or_repeated_contacts(kwargs, count):
    picked, taps = browse(**kwargs)
    assert picked.status is PickerStatus.UNSURE
    assert len(taps) == count and set(taps[1:]) <= {(1219, 360)}


def test_midnight_monday_and_measured_zero(tmp_path):
    monday = datetime.fromisoformat("2026-12-28T00:00:00+08:00").timestamp()
    stats_history.record_stats(tmp_path, "daily.loot", [(monday-1, 3000), (monday, None), (monday+1, 0)],
                               60, now=monday+20)
    stats_history.record_stats(tmp_path, "classic", [(monday+86400, None)], 8, now=monday+86420)
    summary = json.loads(stats_history.get_stats_summary_json(tmp_path, now=monday+86421))
    assert summary["today"]["rounds"] == summary["today"]["unknown_rounds"] == 1
    assert not summary["today"]["est"]
    assert summary["week"]["runtime_s"] == 28 and summary["week"]["rounds"] == 3
    assert summary["total"]["runtime_s"] == 68 and summary["total"]["rounds"] == 4
    assert summary["total"]["coins"] == 3000 and summary["total"]["coins_display"] == "≈7,200"
    days = json.loads((tmp_path/"stats/stats_history.json").read_text("utf-8"))
    assert days["2026-12-28"]["est"] and days["2026-12-28"]["estimated_rounds"] == 1
    assert days["2026-12-27"]["runtime_s"] == 40
    assert json.loads(get_stats_history_json(tmp_path))["days"] == days


def test_result_without_coins_does_not_credit_or_reset_wallet(tmp_path):
    purse = Purse(blue_fuse=True)
    purse.check((10, 1000))
    ledger = StartLedger(tmp_path/"starts.jsonl", time.time)
    job = SimpleNamespace(name="daily.loot")
    def race():
        permit = ledger.reserve(job.name, before=purse.known, session="one")
        ledger.arm(permit)
        ledger.advance("finished", delivered=True)
        ledger.settle(Receipt(job.name, "one", permit.entry.id, None, None))
        return Outcome("finished", "uncredited", "settle")
    job.run = race
    bounded = _BoundedJob(job, ledger, max_rounds=1, wait_when_parked=False, mirror=Mock(), stats_root=tmp_path)
    bounded.run()
    bounded.run()
    total = json.loads(get_stats_history_json(tmp_path))["total"]
    assert total["estimated_rounds"] == total["rounds"] == 1 and total["coins"] == 0
    assert bounded.booked_coins == bounded.booked_rounds == 0
    final = json.loads(ledger.path.read_text("utf-8").splitlines()[-1])
    assert final["phase"] == "uncredited" and final["facts"]["reason"] == "no_result"
    assert "coins" not in final["facts"] and "est" not in final["facts"]
    assert purse.known == (10, 1000)
    with pytest.raises(FaultError, match="blue_tokens_dropped"):
        purse.check((9, 5200))


@pytest.mark.parametrize("enabled,moving", [(True, False), (False, False), (True, True)])
def test_pack_only_after_static_reveal(tmp_path, enabled, moving):
    frame, rows, obs = reveal()
    frame[:65] = 230
    before = frame.copy()
    if moving:
        before[200:400] = 200
    exp = Mock(root=tmp_path, port=object())
    exp.stop_check.return_value = False
    exp.observe.side_effect = [(before, rows, obs), (frame, rows, obs), (frame, [], ScreenObservation("shop.packs"))]
    session = free_rewards.FreeRewardsSession(exp, mode="claim", save_pack_snapshots=enabled)
    session._check_archive = Mock()
    session._settle_pack_opening("shop.packs", source="商店免费包")
    files = list((tmp_path/"pack_snapshots").glob("*.jpg"))
    assert len(files) == int(enabled and not moving)
    assert frame[30].min() == 230
    if files:
        saved = cv2.imdecode(np.frombuffer(files[0].read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        assert saved[:65].max() == 0 and saved[300].mean() > 20


def test_snapshot_ring(tmp_path):
    for i in range(33):
        free_rewards.save_pack_snapshot(tmp_path, np.full((100, 200, 3), i, np.uint8))
    paths = sorted((tmp_path/"pack_snapshots").glob("*.jpg"))
    assert len(paths) == 30
    assert [cv2.imdecode(np.frombuffer(p.read_bytes(), np.uint8), 1)[50, 50, 0] for p in paths] == list(range(3, 33))


def test_anchor_occlusion_and_host_prompt(tmp_path):
    frame = image(1280)
    cv2.circle(frame, (1200, 450), 28, (20, 20, 240), -1)
    assert not screen_probe.detect_anchor_float_occlusion(frame)
    cv2.circle(frame, (1160, 42), 28, (20, 20, 240), -1)
    res = AndroidHostSession(ROOT, tmp_path, capture_fn=lambda: frame).run_task("screen_probe")
    assert res.ok and screen_probe.FLOAT_WARNING in res.summary
    a, b = image(1280), image(1280)+80
    a[12:64, 10:62] = b[12:64, 10:62] = 140
    assert screen_probe.detect_anchor_float_occlusion([a, b]) == screen_probe.FLOAT_WARNING


def test_route_test_late_binding_and_first_hud_stop(tmp_path, monkeypatch):
    frame = image(1280)
    frame[53, (51, 71)] = 250
    for x in (1071, 1255):
        frame[(98, 127), x] = (95, 0, 245)
    tap = Mock()
    host = AndroidHostSession(ROOT, tmp_path, capture_fn=lambda: frame, tap_fn=tap)
    result = AndroidTaskResult(True, "route_test", "completed", "ok")
    def run(ctx, bundle, data, logs, opts):
        assert (ctx, bundle, data) == (host.context, ROOT, tmp_path)
        assert logs.parent == host.storage.debug_dir/"route_test" and logs.is_dir()
        assert opts["track"] == "A"
        host.port.capture()
        return result
    monkeypatch.setitem(sys.modules, "ma9_agent.route_direct_test", SimpleNamespace(run_in_race_route_test=run))
    assert host.run_task("route_test", {"track": "A"}) is result
    failed = host.run_task("route_test", {"track": "A", "verify_touchdrive_on_race": True})
    assert failed.status == "safety_stopped" and failed.summary == screen_probe.TOUCH_WARNING
    assert host.port.touch_check is None
    tap.assert_not_called()


@pytest.mark.parametrize("after,expected,estimated", [(None, 0, True), ((10, 4700), 3700, False),
                                                       ((10, 1000), 0, False)])
def test_native_loot_missing_result_uses_measured_net_first(tmp_path, after, expected, estimated):
    ledger = StartLedger(tmp_path/"starts.jsonl", time.time)
    job = SimpleNamespace(name="daily.loot")

    def run():
        permit = ledger.reserve(job.name, before=(10, 1000), session="one", price=0,
                                zero_ticket_verified=True, solo_start_sent=True)
        ledger.arm(permit)
        ledger.advance("finished", delivered=True)
        solo = SoloFinish("solo_result", None, "loot_hub", True, True, None, None, False)
        ledger.settle(Receipt(job.name, "one", permit.entry.id, None, after, solo=solo))
        return Outcome("finished", "round", "settle")

    job.run = run
    bounded = _BoundedJob(job, ledger, max_rounds=1, wait_when_parked=False, mirror=Mock(), stats_root=tmp_path)
    bounded.run()
    total = json.loads(get_stats_history_json(tmp_path))["total"]
    assert total["coins"] == expected and total["est"] is estimated
    assert ledger.unknown_coin_rounds() == 1 and bounded.booked_coins == 0


def test_hud_check_rearms_for_next_race():
    from ma9_agent.td_hud_reader import _MM_PLAYER_X_720P, _MM_PLAYER_Y_720P, _MM_RIM6_720P
    notify = Mock()
    check = screen_probe.RaceTouchCheck(ROOT, notify)
    frame = image(1280)
    check.inspect(frame)
    assert not check.checked
    frame[99:127, 35:184] = check.label
    frame[53, (51, 71)] = 255
    for dx, dy in _MM_RIM6_720P:
        frame[_MM_PLAYER_Y_720P+dy, _MM_PLAYER_X_720P+dx] = (0, 0, 240)
    for x in (1071, 1255):
        frame[(98, 127), x] = (100, 10, 220)
    lime = frame[101:128, 201:229]
    lime[5:7, 7:24] = lime[12:15, 5:23] = lime[16:24, 15:19] = (0, 240, 190)
    check.flight(True)
    check.inspect(frame)
    assert check.checked
    lime[:] = 0
    check.inspect(frame)
    check.flight(False)
    check.flight(True)
    with pytest.raises(RuntimeError, match=screen_probe.TOUCH_WARNING):
        check.inspect(frame)
    assert [call.args for call in notify.call_args_list] == [(True,), (False,), (True,)]
