"""Offline Classic garage and lobby transitions. No controller, Start input or persistent account data."""
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from ma9_agent import mp_car_selection as mp
from ma9_agent.engine.car_picker.column_memory import EventColumnMemory, probe_classic_detail
from ma9_agent.engine.car_picker.picker import favorite_control, favorite_heart
from ma9_agent.engine.classic_selection import choose_classic_car
from ma9_agent.engine.mp_flow import Choice
from ma9_agent.engine.recovery import Recovery, Step
from ma9_agent.models import League
from ma9_agent.mp_options import resolve_mp_loop_params
from ma9_agent.viewport import capture_canvas
from test_car_picker_column_memory import _cand
from test_mp_event_runtime import word
from test_mp_runtime import _make_detail_frame, _make_list_frame


@pytest.mark.parametrize("version", [1, 2])
def test_form_group_and_reset(version):
    nodes = {"多人_配置_运行模式": {"attach": {"mp_form_version": version}}}
    ctx = NS(get_node_data=nodes.get)
    for n in range(8):
        assert resolve_mp_loop_params(ctx, json.dumps({"favorite_group": n}))["favorite_group"] == n
        assert ctx.mp_favorite_group == n
    nodes["多人_配置_选车方案"] = {"attach": {"favorite_group": "3"}}
    assert resolve_mp_loop_params(ctx, '{"favorite_group": 7}')["favorite_group"] == 3
    nodes.pop("多人_配置_选车方案")
    assert resolve_mp_loop_params(ctx, "{}")["favorite_group"] == ctx.mp_favorite_group == 0
    for value in (-1, 8, True, False, 2.3, "3.0", "#4", None):
        with pytest.raises(ValueError):
            resolve_mp_loop_params(ctx, json.dumps({"favorite_group": value}))


def classic(mem, league):
    mem.classic(league, dict(status="selected_ready", league=league, page=2, owned_anchor=True,
                             performance=dict(model="ALPHA", rating=3500), card={}, detail=dict(fuel_cur=2)))


def test_invalidate_one_scope_even_after_another_host_saved(tmp_path):
    mem = EventColumnMemory(data_root=tmp_path)
    classic(mem, "黄金")
    other = EventColumnMemory(data_root=tmp_path)
    classic(other, "白银")
    other.remember("series.trial:test", _cand("a", "Alpha", 380), 3)
    mem.invalidate(scope_key="classic:黄金")
    assert not mem.classic("黄金")
    saved = EventColumnMemory(data_root=tmp_path)
    assert saved.classic("白银") and saved.get("series.trial:test").swipes_from_origin == 3
    saved.invalidate("series.trial:test")
    saved.invalidate("classic:黄金")
    assert set(EventColumnMemory(data_root=tmp_path).events) == {"classic:白银"}


CARD = mp.MPCardVisual(0, (410, 195, 454, 227), True, "HAS_OIL", 100, False, False, 3, 3, 3500,
                       (560, 330), vehicle_title="ALPHA", priority_index=0)
DETAIL_ROWS = [word("ALPHA", 270, 126), word("3,500", 950, 132), word("2/4", 540, 664)]
LOBBY = [word("经典系列赛", 170, 130), word("白银", 95, 318), word("1,140", 170, 309),
         word("我的评级分", 166, 340), word("排行榜", 185, 650), word("里程碑", 415, 650)]


class Garage:
    def __init__(self, root, monkeypatch, group=0):
        self.context, self.data_root = NS(), root
        self.clock = NS(sleep=lambda _: None)
        self.group, self.actions, self.reads = group, [], []
        self.page, self.cards = "garage", [CARD]
        self.frames = dict(garage=_make_list_frame(League.GOLD), detail=_make_detail_frame(play_lit=False),
                           lobby=np.zeros((720, 1280, 3), np.uint8))
        for frame in self.frames.values():
            frame[:48] = 245
            frame[:48, :58] = _make_detail_frame()[:48, :58]
        self.read_roi_batch = None
        self.chosen = Mock()
        monkeypatch.setattr(mp, "_tap", self.tap)
        monkeypatch.setattr(mp, "_same_ordered_card", lambda a, b, c: np.array_equal(a, b))
        monkeypatch.setattr(mp, "scan_mp_viewport", lambda *a, **kw: dict(cards=self.cards, dividers=[]))
        monkeypatch.setattr(mp, "_grid_swipe", lambda *a, **kw: pytest.fail("unexpected swipe"))
        monkeypatch.setattr(mp, "anchor_league_right_end", lambda *a, **kw: pytest.fail("unexpected anchor"))

    def tap(self, ctx, x, y):
        self.actions.append((x, y))
        if (x, y) == CARD.safe_target:
            self.page = "detail"
        elif x < 90 and y < 65:
            self.page = "garage" if self.page == "detail" else "lobby"
        else:
            assert self.group and (x, y) == (500 + self.group*75, 105)
            self.frames["garage"][80:130, x-25:x+25] = (95, 10, 230)
        return True

    def capture(self, ctx):
        return self.frames[self.page].copy()

    def read_area(self, ctx, frame, roi):
        self.reads.append(self.page)
        if self.page == "detail":
            return DETAIL_ROWS + ([word("开始", 1110, 650)] if frame[650, 1110, 1] == 250 else [])
        if self.page == "lobby":
            return LOBBY
        return [word(f"#{n}", 500+n*75, 105) for n in range(1, 8)] if self.group else []

    def choose(self, league, strategy):
        return choose_classic_car(self, league, strategy=strategy, ranks=[("ALPHA", 3500, 3)], options={})


@pytest.mark.parametrize("group", range(8))
def test_form_to_classic_single_screen(tmp_path, monkeypatch, group):
    host = Garage(tmp_path, monkeypatch, group)
    classic(EventColumnMemory(data_root=tmp_path), "黄金")
    resolve_mp_loop_params(host.context, json.dumps({"favorite_group": group}))
    host.frames["detail"] = _make_detail_frame()
    found = mp.select_mp_car_smart(host.context, League.GOLD, capture_fn=host.capture, ocr_fn=host.read_area,
                                   sleep=host.clock.sleep, require_verified_fuel=True)
    assert found["status"] == "selected_ready" and not found["starts_race"]
    assert host.actions == ([(500+group*75, 105)] if group else []) + [CARD.safe_target]
    assert EventColumnMemory(data_root=tmp_path).classic("黄金")["page"] == 2


@pytest.mark.parametrize("cards", [[], [replace(CARD, fuel_status="NO_OIL")]])
def test_empty_or_dry_group_is_terminal(tmp_path, monkeypatch, capsys, cards):
    host = Garage(tmp_path, monkeypatch, 5)
    host.cards = cards
    picked, info = host.choose("黄金", {"favorite_group": 5, "allow_lower_league_fallback": False})
    assert picked.choice is Choice.EMPTY and host.actions == [(875, 105)]
    expected = "爱心车组 #5 当前无符合本段位的有油车辆，请在游戏内向该车组添加车辆或将助手车组切回「不限」"
    assert info["raw"]["message"] == expected and expected in capsys.readouterr().out


def test_no_blind_switch_or_unconfirmed_group(tmp_path, monkeypatch):
    host = Garage(tmp_path, monkeypatch, 3)
    frame = host.capture(None)
    assert favorite_control(frame, [word("#3", 740, 400)], 3)[0] is None
    assert favorite_control(frame, [word("#3", 740, 400), word("购买", 745, 460)], 3, expanded=True)[0] is None
    assert favorite_control(frame, [word("#3", 740, 112), word("#3", 860, 112)], 3)[0] is None
    monkeypatch.setattr(mp, "_tap", Mock(return_value=True))
    _, info = host.choose("黄金", {"favorite_group": 3})
    assert info["raw"]["status"] == "favorite_group_unconfirmed"
    mp._tap.assert_called_once_with(host.context, 725, 105)


def test_real_heart_and_expanded_number():
    path = Path(__file__).resolve().parents[4]/"v026_dual_qa_20261229/w3_mumu/47_mid_garage.png"
    frame, _ = capture_canvas(cv2.imread(str(path)))
    assert favorite_heart(frame) == (1313, 154)
    assert favorite_control(frame, [word("＃７", 1030, 301)], 7, expanded=True)[0] == (1030, 301)


def test_expand_once_then_confirm_empty_group_without_underlined_league(tmp_path, monkeypatch):
    host = Garage(tmp_path, monkeypatch, 7)
    monkeypatch.setattr(mp, "favorite_heart", lambda f: (1060, 107))
    taps = []

    def tap(ctx, x, y):
        taps.append((x, y))
        if len(taps) == 2:
            host.frames["garage"][128:136] = 0
        return True

    def read(ctx, frame, roi):
        if not taps:
            return []
        if len(taps) == 1:
            return [word("#7", 1030, 301)]
        return [word("#7", 1060, 107), word("暂无车辆", 630, 355)]

    monkeypatch.setattr(mp, "_tap", tap)
    host.read_area = read
    picked, info = host.choose("黄金", {"favorite_group": 7})
    assert picked.choice is Choice.EMPTY and "爱心车组 #7" in info["raw"]["message"]
    assert taps == [(1060, 107), (1030, 301)]


def test_filter_lost_before_card_tap(tmp_path, monkeypatch):
    host = Garage(tmp_path, monkeypatch, 4)
    read = host.read_area

    def disappearing(ctx, frame, roi):
        return read(ctx, frame, roi) if len(host.reads) < 3 else []

    host.read_area = disappearing
    picked, _ = host.choose("黄金", {"favorite_group": 4})
    assert picked.reason == "favorite_group_unconfirmed" and host.actions == [(800, 105)]


@pytest.mark.parametrize("ordered", [False, True])
def test_missing_start_invalidates_and_rechecks_league_before_reselection(tmp_path, monkeypatch, ordered):
    host = Garage(tmp_path, monkeypatch)
    mem = EventColumnMemory(data_root=tmp_path)
    classic(mem, "黄金")
    strategy = dict(cross_page_priority=ordered, leagues={"黄金": ["ALPHA"]}, _position_hint=mem.classic("黄金"))
    picked, info = host.choose("黄金", strategy)
    assert picked.reason == "classic_league_recheck" and picked.choice is Choice.UNSURE
    assert not EventColumnMemory(data_root=tmp_path).classic("黄金") and "_position_hint" not in strategy
    assert host.actions[0] == CARD.safe_target and len(host.actions) == 3
    assert all(x < 90 and y < 65 for x, y in host.actions[1:])
    assert host.reads.count("detail") >= 3 and host.reads[-2:] == ["lobby", "lobby"]
    assert info["raw"]["league"] == "白银" and not info["raw"]["starts_race"]
    assert Recovery().plan("classic", picked.fault, 10000, navigation_only=True, retry_safe=True).step is Step.RETRY
    host.frames.update(garage=_make_list_frame(League.SILVER), detail=_make_detail_frame())
    host.page = "garage"
    host.choose(info["raw"]["league"], {"zero_swipe_fast_reuse": True})
    host.chosen.assert_called_once()
    assert host.chosen.call_args.args[2]["league"] == "白银"


def test_direct_lobby_return_does_not_back_out_again(tmp_path, monkeypatch):
    host = Garage(tmp_path, monkeypatch)
    classic(EventColumnMemory(data_root=tmp_path), "黄金")

    def direct(ctx, x, y):
        host.tap(ctx, x, y)
        if x < 90:
            host.page = "lobby"
        return True

    monkeypatch.setattr(mp, "_tap", direct)
    picked, info = host.choose("黄金", {})
    assert picked.reason == "classic_league_recheck" and info["raw"]["league"] == "白银"
    assert len(host.actions) == 2 and host.page == "lobby"


def test_return_failure_never_taps_through(tmp_path, monkeypatch):
    host = Garage(tmp_path, monkeypatch)
    classic(EventColumnMemory(data_root=tmp_path), "黄金")
    monkeypatch.setattr(mp, "_return_to_list", lambda *a, **kw: False)
    picked, _ = host.choose("黄金", {})
    assert picked.reason == "detail_back_failed" and host.actions == [CARD.safe_target]
    assert not EventColumnMemory(data_root=tmp_path).classic("黄金")


def test_saved_offset_probe_clears_only_the_old_league(tmp_path, monkeypatch):
    host = Garage(tmp_path, monkeypatch)
    mem = EventColumnMemory(data_root=tmp_path)
    for league in ("黄金", "白银"):
        classic(mem, league)
    monkeypatch.setattr(mp, "anchor_league_right_end", lambda *a, **kw: dict(anchored=True, via_next_tab=True))
    swipe = Mock(return_value=True)
    monkeypatch.setattr(mp, "_grid_swipe", swipe)
    picked, info = host.choose("黄金", {"zero_swipe_fast_reuse": False})
    assert picked.reason == "classic_league_recheck" and info["raw"]["league"] == "白银"
    assert swipe.call_count == 2
    assert list(EventColumnMemory(data_root=tmp_path).events) == ["classic:白银"]


@pytest.mark.parametrize("label", ["0/4", "购买", "解锁", "缺少图纸", "开始", "升星", "补充燃油"])
def test_non_stale_or_interrupted_detail_is_not_proof(label):
    frame = _make_detail_frame(play_lit=False)
    frame[:48, 58:] = 245
    first = mp.read_mp_detail_status(frame, DETAIL_ROWS, require_verified_fuel=True)
    other = DETAIL_ROWS[:-1] + [word("0/4", 540, 664)] if label == "0/4" else DETAIL_ROWS + [word(label, 1110, 650)]
    stale, _, _, _ = probe_classic_detail(frame, DETAIL_ROWS, first, 3500, capture=lambda: frame,
                                          read=lambda f: other, sleep=lambda _: None, stopping=lambda: False)
    assert not stale
