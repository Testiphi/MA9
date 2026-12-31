"""Magic7 geometry, bounded MP transitions and a DevicePort garage replay."""
from types import SimpleNamespace as NS

import numpy as np
import pytest

from ma9_agent import mp_stats
from ma9_agent.account_memo import AccountMemoStore
from ma9_agent.currency_guard import top_bar_currency_rois
from ma9_agent.engine import account_memo as legacy, garage_scan as scan, mp_flow, mp_pages
from ma9_agent.engine.chart import Go, Wait, _state_handler
from ma9_agent.engine.evidence import Observation, PageSpec, Sighting
from ma9_agent.engine.loot_wallet import page_wallet
from ma9_agent.td_hud_ultrawide import ultrawide_shield_centers
from ma9_agent.viewport import capture_canvas, layout_of_frame


def image(width=1576):
    return capture_canvas(np.full((720, width, 3), 32, np.uint8),
                          safe_inset_left=79 if width > 1280 else 0)[0]


def word(text, x, y=30):
    return dict(text=text, box=[x-22, y-10, 44, 20], confidence=.98)


def icon(frame, anchor):
    x, y, w, h = top_bar_currency_rois(frame, anchor=anchor)["blue_token_icon"]
    frame[y:y+h, x:x+w] = (235, 160, 20)


@pytest.mark.parametrize("width,token,coin", [(1576, 905, 1189), (1280, 741, 917)])
def test_wallet_complete(width, token, coin):
    frame = image(width)
    icon(frame, "stretch" if width > 1280 else "right")
    rows = (word("123+", token), word("45,678", coin))
    expected = dict(blue_tokens=123, coins=45678)
    result = mp_stats.parse_top_bar_currencies(rows, frame=frame)
    assert result == expected
    if width > 1280:
        assert layout_of_frame(frame).safe_inset_left == 79
        right = mp_stats._scan_top_bar_for_anchor(rows, frame, "right")
        assert right == dict(blue_tokens=None, coins=45678)
        assert page_wallet(Observation(1, 0, frame, rows), right) == expected


def test_no_splicing_and_conflict():
    frame = image()
    for anchor in ("right", "stretch"):
        icon(frame, anchor)
    rows = (word("123+", 905), word("45,678", 1250))
    assert None in mp_stats.parse_top_bar_currencies(rows, frame=frame).values()
    rows += (word("333+", 1030), word("7,000", 1120))
    assert mp_stats.parse_top_bar_currencies(rows, frame=frame) == dict(blue_tokens=None, coins=None)
    obs = Observation(1, 0, frame, rows)
    assert page_wallet(obs, dict(blue_tokens=333, coins=45678)) == dict(blue_tokens=None, coins=None)


@pytest.mark.parametrize("title", ["世界系列赛", "经典系列赛", "典系列赛", ""])
def test_intro(title):
    rows = (word("我的评级分", 270, 335), word("1,680", 270, 305), word("奖励", 610, 655))
    if title:
        rows += (word(title, 220, 146),)
    assert mp_pages.lobby(Observation(1, 0, image(), rows)).facts["rating"] == 1680
    for veto in ("大师系列赛", "试驾挑战", "周末对决", "战利品"):
        assert not mp_pages.lobby(Observation(2, 0, image(), (*rows, word(veto, 240, 180))))


def test_weak_title_and_rating_alone():
    assert mp_pages.lobby(Observation(1, 0, image(), (word("世界系列赛", 220, 146), word("奖励", 610, 655))))
    assert not mp_pages.lobby(Observation(1, 0, image(), (word("我的评级分", 235, 333),)))


def test_missing_underline_does_not_invent_league():
    frame = image()
    rows = (word("车辆选择", 225, 103),)
    assert not mp_pages.garage(Observation(1, 0, frame, rows))
    for x in ultrawide_shield_centers(frame, layout_of_frame(frame)):
        top, bottom = 130, 167
        frame[top:bottom, x-9:x+9] = (120, 160, 190)
    read = mp_pages.garage(Observation(2, 0, frame, rows))
    assert read and read.facts["league"] is None


def test_covered_loot_garage_is_bounded():
    run = NS(memo=NS(lobby={"league": "黄金"}), inputs=1, last_input_at=0, clock=NS(monotonic=lambda: 1))
    spec = PageSpec("loot_garage", None, covers=frozenset({"menu"}))
    seen = Sighting(Observation(1, 1), "loot_garage", spec=spec)
    handler = _state_handler(mp_flow.STATES["lobby"], seen)
    assert handler(run, seen) == Wait("entering_garage")
    run.clock.monotonic = lambda: 4
    assert handler(run, seen) == Go("approach") and not run.memo.lobby


def test_scope_migration_and_quarantine(tmp_path):
    path = tmp_path / "memo.json"
    legacy.AccountMemoStore(path).record_owned_vehicle("old")
    assert AccountMemoStore(path).get_owned_vehicle_ids() == {"old"}
    a = AccountMemoStore(path, channel_package="com.aligames.kuang.kybc.huawei")
    b = AccountMemoStore(path, channel_package="com.xiaomi")
    assert not a.get_owned_vehicle_ids()
    a.observe_garage_total_cars(292)
    a.record_owned_vehicle("v")
    a.observe_garage_total_cars(293)
    assert a.get_owned_vehicle_ids() == {"v"} and not b.get_owned_vehicle_ids()
    assert not AccountMemoStore(path, channel_package=a.channel_package, account_anchor="b").get_owned_vehicle_ids()
    a.observe_garage_total_cars(19)
    assert not a.get_owned_vehicle_ids()
    archive, = tmp_path.glob("*.previous.*")
    assert AccountMemoStore(archive).get_owned_vehicle_ids() == {"v"}
    assert legacy.AccountMemoStore(path).get_owned_vehicle_ids() == {"old"}


class Port:
    def __init__(self, folder, owned=False):
        self.data_root = folder
        self.page = "home"
        self.owned = owned
        self.swipes = 0
        self.actions = []
        self.text = "车库"

    def capture(self):
        return image(1280)

    def ocr(self, frame, roi):
        return [word(self.text, 155)]

    def view(self, obs, root):
        return scan._View(obs, self.page, (150, 32) if self.page == "home" else (1188, 113),
                          "on" if self.owned else "off", 2, origin=True)

    def tap(self, x, y):
        self.actions.append((x, y))
        if self.page == "home":
            assert (x, y) == (150, 32)
            self.page = "list"
        elif self.page == "list":
            assert (x, y) == (1188, 113)
            self.page = "filter"
        elif (x, y) == scan._center(scan.controls.CHECKBOX_ROI, 0):
            self.owned = not self.owned
        else:
            assert (x, y) == scan._center(scan.controls.DONE_BUTTON_ROI, 0)
            self.page = "list"
        return True

    def swipe(self, *args):
        assert self.page == "list" and self.owned and args[0] > args[2]
        self.swipes += 1
        return True


@pytest.fixture
def replay(tmp_path, monkeypatch):
    port = Port(tmp_path)
    monkeypatch.setattr(scan._Scan, "wait", lambda self, s: self.check())
    monkeypatch.setattr(scan, "_identify", port.view)
    monkeypatch.setattr(scan.processing, "effective_catalog", lambda _: ({"vehicles": [
        dict(id=v, title=v, **{"class": "D"}) for v in ("a", "b", "c", "locked", "trial")]},))
    monkeypatch.setattr(scan.processing, "project_card", lambda c, cat: (c["vid"], "exact"))
    counter = iter(range(500))

    def read(*args, **kw):
        assert port.owned and kw["declared_owned_filter"]["state"] == "on"
        ids = ["a", "locked", "trial"]
        if port.swipes:
            ids.append("b")
        if next(counter) % 2:
            ids.append("c")
        return {"cards": [dict(vid=v, card=(90, 260, 400, 180), class_observation={}, stars=None,
                               owned="owned" if v != "locked" else "not_owned", performance=[1500],
                               explicit_state="key_required" if v == "trial" else "normal") for v in ids]}

    monkeypatch.setattr(scan.screen, "read_page", read)
    monkeypatch.setattr(scan.tail, "layout", lambda _: dict(
        r_marker_score=1, grid_candidate=port.swipes >= 1, placeholder_score=1,
        top=[[90, 260, 400, 180]], bottom=[], placeholder_box=[1], r_marker_box=[1]))
    return port


@pytest.mark.parametrize("owned", [True, False])
def test_full_pass_and_restore(replay, owned):
    replay.owned = owned
    progress = []
    def report(n, hint, complete):
        assert scan.run_android_garage_scan(replay)["status"] == "busy"
        progress.append((n, hint, complete))
    result = scan.run_android_garage_scan(replay, channel_package="nine", on_progress=report)
    assert result["status"] == "complete" and replay.swipes == 3
    assert replay.owned is owned and progress == [(1, 2, False), (2, 2, False), (2, 2, True)]
    memo = AccountMemoStore(scan.resolve_account_memo_path(replay.data_root), channel_package="nine")
    assert memo.get_owned_vehicle_ids() == {"a", "b"} and memo.scan_meta["whole_inventory_complete"]
    assert len(set(memo.export_snapshot()["owned_vehicles"]["a"]["frames"])) == 2


def test_cancel_keeps_confirmations_and_old_cars(replay):
    replay.page = "list"
    replay.owned = True
    memo = AccountMemoStore(scan.resolve_account_memo_path(replay.data_root))
    memo.record_owned_vehicle("previous")
    done = []
    result = scan.run_android_garage_scan(replay, should_stop=lambda: bool(done),
                                          on_progress=lambda *args: done.append(args))
    assert result["status"] == "cancelled" and replay.swipes == 0
    assert memo.get_owned_vehicle_ids() == {"previous", "a"}
    assert not memo.scan_meta["whole_inventory_complete"]
    assert memo.scan_meta["scanned_count"] == 1


def test_refuse_unsafe_inputs(replay):
    replay.text = "购买"
    assert scan.run_android_garage_scan(replay)["status"] == "risk_veto"
    assert scan.run_android_garage_scan(replay, max_seconds=0)["status"] == "timeout"
    replay.ledger = NS(in_flight=True)
    assert scan.run_android_garage_scan(replay)["status"] == "start_pending"
    assert not replay.actions and not replay.swipes


def test_cached_image_is_not_a_second_capture(replay, monkeypatch):
    frame = image(1280)
    monkeypatch.setattr(replay, "capture", lambda: frame)
    assert scan.run_android_garage_scan(replay)["status"] == "reused_frame"
    assert not replay.actions


def test_unprefixed_partial_list_is_not_a_total(tmp_path):
    path = tmp_path / "memo.json"
    legacy.AccountMemoStore(path).record_owned_vehicle("known")
    memo = AccountMemoStore(path)
    memo.observe_garage_total_cars(295)
    memo.scan_update("s", 0, 295)
    assert memo.get_owned_vehicle_ids() == {"known"}
    memo.observe_garage_total_cars(9)
    with pytest.raises(ValueError):
        memo.scan_update("s", 1, 295, car={"id": "other"}, frames=("s:1", "s:2"))
    assert not memo.get_owned_vehicle_ids()


def test_probe_numeric_home_entry():
    frame = image(1280)
    obs = Observation(1, 0, frame, (word("295", 133),))
    assert not scan._car_icon(obs, 295)
    # A solid white rectangle beside a count is not a car.
    x, y, w, h = 60, 14, 50, 30
    frame[y:y+h, x:x+w] = 255
    assert not scan._car_icon(obs, 295)


@pytest.mark.parametrize("elapsed,pending", [(111., False), (121., True)])
def test_timeout_after_positive_update(replay, monkeypatch, elapsed, pending):
    clock = NS(t=0.)
    monkeypatch.setattr(scan, "time", NS(monotonic=lambda: clock.t))
    result = scan.run_android_garage_scan(replay, on_progress=lambda *_: setattr(clock, "t", elapsed))
    assert result["status"] == "timeout" and result["filter_restore_pending"] is pending
    assert replay.owned is pending and replay.page == "list"
    memo = AccountMemoStore(scan.resolve_account_memo_path(replay.data_root))
    assert memo.get_owned_vehicle_ids() == {"a"}
    assert not memo.scan_meta["whole_inventory_complete"]


def test_failed_swipe_is_not_a_tail_receipt(replay, monkeypatch):
    monkeypatch.setattr(replay, "swipe", lambda *args: False)
    result = scan.run_android_garage_scan(replay)
    assert result["status"] == "input_unconfirmed" and not result["whole_inventory_complete"]


def test_duplicate_native_frame_id_and_overlay_veto(replay, monkeypatch):
    replay.frame_id = 17
    assert scan.run_android_garage_scan(replay)["status"] == "reused_frame"
    monkeypatch.setattr(scan, "capture_overlay", lambda _: (35, 50, 80, 98))
    assert scan.run_android_garage_scan(replay)["status"] == "obstructed"
    assert not replay.actions


def test_single_field_requested_without_mixing():
    frame = image()
    icon(frame, "right")
    rows = (word("100+", 1040), word("45,678", 1120))
    assert mp_stats.parse_top_bar_currencies(rows, frame=frame, required="coins") == dict(
        blue_tokens=None, coins=45678)
    assert mp_stats.parse_top_bar_currencies(rows, frame=frame, required="blue_tokens") == dict(
        blue_tokens=100, coins=None)
