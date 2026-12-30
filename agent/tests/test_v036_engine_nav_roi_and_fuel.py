"""Offline v0.3.6 regression tests. No device, queue or real clock required."""
from dataclasses import replace
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from engine_kit import VirtualClock
from ma9_agent import android_host, free_rewards, nav_index, navigation
from ma9_agent.engine import bridge
from ma9_agent.engine.car_picker.column_memory import EventColumnMemory
from ma9_agent.engine.common_pages import receipt, reveal
from ma9_agent.engine.evidence import Observation, PageCatalog, PageRead, PageSpec, Risk, assess_risk
from ma9_agent.engine.fast_roi_probe import probe_plan_for
from ma9_agent.engine.loot_pages import loot_hub
from ma9_agent.engine.menu_evidence import _two_buttons, positive_spend_modal
from ma9_agent.engine.nav import DEFAULT_NAV_GRAPH, EdgeKind
from ma9_agent.engine.observer import Observer
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, MODAL_GUARD_ROIS
from ma9_agent.engine.portal_pages import _shop_surface
from ma9_agent.screen_risk import store_grid
from ma9_agent.viewport import capture_canvas, layout_of_frame
from test_car_picker_column_memory import _cand
from test_v026_track3_viewport_nav import word
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]


def canvas():
    return np.full((720, 1280, 3), 90, np.uint8)


def test_pool_deadlines_and_legacy_timestamp(tmp_path):
    memory = EventColumnMemory(tmp_path / "bookmarks.json")
    with patch("time.time", return_value=1000):
        for grade in "SCBAD":
            memory.remember("cups", replace(_cand(grade, grade, 300, fuel=0), tier=grade), 0)
    assert memory.next_ready_at("cups", now=1001) == 1300
    assert memory.next_ready_at("cups", now=1500) == 1500
    assert memory.next_ready_at("other") is None
    doc = json.loads(memory.path.read_bytes())
    del doc["events"]["cups"][0]["updated_at"]
    memory.path.write_text(json.dumps(doc), encoding="utf8")
    with patch("time.time", return_value=1200):
        EventColumnMemory(memory.path)
    assert EventColumnMemory(memory.path).next_ready_at("cups", now=1300) == 1500


@pytest.mark.parametrize("recorded", [True, False])
def test_empty_bridge_uses_completed_races_and_pool_deadline(tmp_path, recorded):
    summary = bridge.BridgeSummary(True, "ok", "goal", 0, 0, 0, Mock())
    assert (summary.completed_runs, summary.fuel_exhausted, summary.next_fuel_ready_at) == (0, False, None)
    memory = EventColumnMemory()
    if recorded:
        with patch("time.time", return_value=1000):
            memory.remember("series.trial:gold:True", replace(_cand("a", "car", 300, fuel=0), tier="B"), 0)
        memory.tracked_keys("series.trial:gold:True")
    host = Mock(folder=tmp_path, local_android=True, _trial_memory=memory)
    host.ledger.entries, host.ledger.in_flight = {}, False
    bounded = SimpleNamespace(terminal_result="empty", terminal_facts={}, played_rounds=2,
                              booked_rounds=1, booked_coins=50, history=[])
    with (patch.object(bridge, "Host", return_value=host), patch.object(bridge, "Campaign"),
          patch.object(bridge, "_BoundedJob", return_value=bounded), patch.object(bridge, "Plan"),
          patch.object(bridge, "_build_mode_job", return_value=(SimpleNamespace(), Mock(), {})),
          patch.object(bridge, "map_bridge_stop_code", return_value=(True, "ok")),
          patch("ma9_agent.runtime_config.load_resolved_strategies"), patch("time.time", return_value=1100)):
        result = bridge.execute_bridged_job(SimpleNamespace(), tmp_path, mode_key="series.trial",
                                            module_label="试驾", preview=False)
    assert result.fuel_exhausted and result.completed_runs == 2
    assert result.next_fuel_ready_at == (2800 if recorded else 1400)


def test_gallery_shared_by_storage_until_expiry(tmp_path):
    with patch.dict(android_host._SHARED_GALLERY_ORDER, clear=True):
        session = android_host.AndroidHostSession(ROOT, tmp_path)
        session.context._gallery_order.positions["loot"] = 7
        session._checked_task = Mock(return_value=android_host.AndroidTaskResult(True, "daily_loot", "completed", "ok"))
        session._save_run_report = Mock()
        session._execute_task("daily_loot", {}, 0., None)
        assert android_host.AndroidHostSession(ROOT, tmp_path).context._gallery_order.positions == {"loot": 7}
        assert not android_host.AndroidHostSession(ROOT, tmp_path/"other").context._gallery_order.positions
        with patch("time.monotonic", return_value=10**12):
            assert not android_host.AndroidHostSession(ROOT, tmp_path).context._gallery_order.positions


@pytest.mark.parametrize("veto", [True, False])
def test_shop_replans_after_veto_or_no_effect(tmp_path, veto):
    port, frame = Mock(), canvas()
    port.stopping.return_value = False
    explorer = nav_index.NavExplorer(port, tmp_path, bundle_root=ROOT)
    shop = nav_index.ScreenObservation("shop.packs", has_home_icon=True, has_back_arrow=True,
                                       layout=layout_of_frame(frame))
    home = nav_index.ScreenObservation("home.daily")
    taps = []
    port.tap.side_effect = lambda x, y, **kwargs: taps.append((x, y)) or True
    # The right corner has a price just below it. The opposite corner is clear.
    rows = [word("¥30", 1220, 140)] if veto else []
    explorer.observe = lambda **kwargs: (frame, rows, home if (38, 28) in taps else shop)
    with patch.object(nav_index, "control_allowed", wraps=nav_index.control_allowed) as guard:
        assert explorer.navigate_to("home.*").is_home
    assert guard.call_count == 4
    assert taps == ([(38, 28)] if veto else [(1255, 34), (38, 28)])


def test_foreground_can_take_four_seconds():
    exp, frame, clock = Mock(floor_balances=None, total_edges_executed=0, max_total_edges=8), canvas(), VirtualClock()
    exp.stop_check.return_value = False
    exp.sleep.side_effect = clock.sleep
    exp.observe.side_effect = lambda: (frame, [], nav_index.ScreenObservation(
        "unknown" if clock.now < 4 else "home.daily"))
    exp.navigate_to.return_value = nav_index.ScreenObservation("home.daily")
    with patch("time.monotonic", clock.monotonic), patch("ma9_agent.webhook_notifier.RoutineSessionSnapshot.load"):
        report = free_rewards.FreeRewardsSession(exp, targets=()).run()
    assert report.status == "completed" and clock.now == 4


def _handoff(tmp_path, status, frame, rows, current):
    session = android_host.AndroidHostSession(ROOT, tmp_path)
    report = free_rewards.FreeRewardsReport("claim", status=status)
    exp = Mock()
    exp.observe.return_value = frame, rows, current
    with (patch.object(android_host, "NavExplorer", return_value=exp),
          patch("ma9_agent.engine.host.Host") as host, patch("ma9_agent.engine.nav.navigator.reset_portal") as reset,
          patch.object(free_rewards.FreeRewardsSession, "run_verified", return_value=report)):
        host.return_value.ledger.in_flight = False
        result = session._run_free_rewards({}, 0.)
    reset.assert_called_once_with(host.return_value)
    assert result.report["navigation_status"] == status
    return result


@pytest.mark.parametrize("status", ["nav_stalled", "step_limit_stopped"])
@pytest.mark.parametrize("label", ["", "确认购买", "¥30"])
def test_queue_handoff_rechecks_live_risk(tmp_path, status, label):
    rows = [word(label, 640, 340)] if label else []
    result = _handoff(tmp_path, status, canvas(), rows, nav_index.ScreenObservation("home.daily"))
    assert result.ok == (not label)
    assert result.status == ("safety_stopped" if label else "completed")
    if not label:
        assert "安全跳过" in result.summary == result.report["summary"]


def test_onnx_m124_pack_shelf_allows_exit_and_handoff(tmp_path):
    capture = "codex_pipeline/runs/v036_wave1/m124_stall1.png"
    path = next((p for p in (ROOT / "debug" / capture, ROOT.parent.parent / capture) if p.is_file()), None)
    if path is None: pytest.skip("missing m124_stall1.png")  # codex_gate rejects skipped replays
    frame = capture_canvas(cv2.imread(str(path)))[0]
    models = (r / "assets/resource/model/ocr" for r in (ROOT, ROOT.parent.parent.parent))
    ocr = AndroidReplayOcr(os.getenv("MA9_OCR_MODELS") or next(p for p in models if (p / "det.onnx").is_file()))
    rows = tuple(ocr(frame))
    obs = Observation(1, 0., frame, rows)
    current = nav_index.identify_screen(frame, rows, root=ROOT)
    assert current.node_id == "shop.packs" and store_grid(rows, frame=frame)
    assert _two_buttons(frame, layout_of_frame(frame))
    assert not positive_spend_modal(obs, exit_only=True) and not positive_spend_modal(obs)
    explained = _shop_surface(obs)
    assert explained and assess_risk(rows, frame).level >= Risk.OFFER
    assert assess_risk(rows, frame, explained=explained).level == Risk.CLEAR
    assert nav_index.control_allowed(frame, rows, (38, 28), shop_exit=True)
    result = _handoff(tmp_path, "nav_stalled", frame, rows, current)
    assert result.ok and result.status == "completed" and "安全跳过" in result.summary

    # The same price label can only be explained inside a proven shelf.
    for y, safe in ((580, True), (40, False)):
        extra = (*rows, word("售价", 1020, y))
        result = _handoff(tmp_path, "step_limit_stopped", frame, extra, current)
        assert result.ok == safe
        assert result.status == ("completed" if safe else "safety_stopped")
    for cue in ("确认", "确定", "取消", "是否购买", "花费"):
        prompt = replace(obs, rows=(*rows, word(cue, 640, 340)))
        assert positive_spend_modal(prompt, exit_only=True), cue
        assert not nav_index.control_allowed(frame, prompt.rows, (38, 28), shop_exit=True), cue
    with patch("ma9_agent.popup_vision.modal_close_evidence", return_value=SimpleNamespace(candidate=True)):
        assert positive_spend_modal(Observation(2, 0., frame, rows), exit_only=True)


@pytest.mark.parametrize("caption", ["确认购买", "取消", "花费", ""])
def test_shop_rail_never_overrides_a_centered_purchase_dialog(tmp_path, caption):
    frame = canvas()
    frame[460:524, 300:585] = 245
    frame[460:524, 695:980] = (15, 230, 180)
    rows = [word(label, 110, 130+i*100) for i, label in enumerate(("卡牌包", "传奇商店", "货币"))]
    rows.append(word("￥65", 640, 330))
    if caption:
        rows.append(word(caption, 450, 490))
    obs = Observation(1, 0., frame, tuple(rows))
    assert store_grid(rows, frame=frame) and _two_buttons(frame, layout_of_frame(frame))
    assert positive_spend_modal(obs, exit_only=True) and positive_spend_modal(obs)
    assert not _shop_surface(obs)
    assert not nav_index.control_allowed(frame, rows, (38, 28), shop_exit=True)
    result = _handoff(tmp_path, "nav_stalled", frame, rows, nav_index.ScreenObservation("shop.packs"))
    assert not result.ok and result.status == "safety_stopped"


@pytest.mark.parametrize("source", ["car.detail", "mp.classic_lobby"])
def test_shortcuts_require_present_controls(source):
    plan = DEFAULT_NAV_GRAPH.plan_route
    assert plan(source, "home.daily", available_controls={"返回", "主页", "每日"})[0].control == "每日"
    assert plan(source, "home.*", available_controls={"返回", "主页"})[0].kind is EdgeKind.HOME_ICON
    assert plan(source, "home.*", available_controls={"返回"})[0].kind is EdgeKind.BACK_STACK


def test_settlement_plan_and_modal_guards():
    frame = canvas()
    pages, _ = probe_plan_for(("loot_hub",), frame, DEFAULT_ROI_PROVIDER)
    assert set(pages) == {"reveal", "receipt", "loot_hub"}
    for page in (*pages, "shop_packs", "pass_rewards", "club_hub", "duel_lobby"):
        rects = DEFAULT_ROI_PROVIDER.rois_for(page, frame)
        for guard in MODAL_GUARD_ROIS:
            l, t, r, b = guard.project(layout_of_frame(frame), frame.shape)
            assert any(x <= l and y <= t and right >= r and bottom >= b for x, y, right, bottom in rects)


@pytest.mark.parametrize("page", ["reveal", "receipt", "loot_hub"])
def test_roi_stays_local_until_offer(page):
    frame = canvas()
    rows = {"reveal": [word("点击任意位置跳过", 640, 660, 224)],
            "receipt": [word("恭喜", 640, 115), word("继续", 1100, 660)],
            "loot_hub": [word("每日车辆战利品", 240, 140), word("单人奖励", 930, 192),
                         word("比赛", 1056, 645), word("兑换", 230, 565)]}[page]
    if page == "receipt":
        frame[625:690, 980:1205] = 240
    catalog = PageCatalog([PageSpec("reveal", reveal, covers=frozenset({"receipt"})),
                           PageSpec("receipt", receipt),
                           PageSpec("loot_hub", loot_hub)])

    def local(image, rects):
        return [row for row in rows if any(l <= row["box"][0] < r and t <= row["box"][1] < b
                                           for l, t, r, b in rects)]

    reader = Observer(lambda: frame, lambda _: rows, catalog, VirtualClock(), lambda: False,
                      batch_roi=local, roi_provider=DEFAULT_ROI_PROVIDER)
    reader.set_probe_pages(("loot_hub",))
    for _ in range(3):
        seen = reader.look()
        assert seen.page == reader._roi_hint == page
        if page != "loot_hub":
            assert seen.read.controls
    assert reader.roi_ocr_calls == 3 and not reader.full_ocr_calls
    if page == "loot_hub":
        rows.append(word("兑换", 630, 550))
        reader.look()
        assert reader.last_roi_mode == "full" and reader._roi_hint is None
        rows.pop()
        assert reader.look().page == "loot_hub"
    before = reader.full_ocr_calls
    rows.append(word("购买", 630, 340))
    assert reader.look().raw.level >= Risk.OFFER
    assert reader.full_ocr_calls == before + 1 and reader._roi_hint is None


@pytest.mark.parametrize("paid", [True, False])
def test_menu_recovery_preserves_settlement_vetoes(paid):
    from test_mp_entry import _FakeContext, _FakeController, hub, reward

    ctrl = _FakeController()
    frame, labels = reward()
    if paid:
        labels.append(word("确认购买", 640, 370))
    pages = [(frame, labels), hub()]
    with patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
        ok = navigation.recover_navigation(_FakeContext(ctrl), ROOT, "classic", menu_only=True,
                                           capture=lambda _: pages[bool(ctrl.actions)][0],
                                           ocr=lambda *_: pages[bool(ctrl.actions)][1], sleep=lambda _: None)
    assert ok == (not paid)
    assert ctrl.actions == ([] if paid else [("click", 1052, 651)])


def test_deep_menu_shortcuts_use_live_template_and_tab_evidence():
    import cv2

    frame = canvas()
    frame[7:53, 1226:1273] = cv2.imread(str(ROOT / "assets/resource/image/navigation/home.png"))
    rows = [word("每日赛事", 545, 666), word("多人", 770, 666), word("俱乐部", 955, 666),
            word("赛季赛事", 315, 666)]

    class Reader:
        root = ROOT

        def read(self, frame):
            return rows

    reader = Observer(lambda: frame, Reader().read, PageCatalog([PageSpec("lobby", lambda obs: PageRead())]),
                      VirtualClock(), lambda: False)
    assert {"主页", "每日"} <= reader.look().read.controls.keys()
    rows.append(word("确认购买", 640, 350))
    assert not reader.look().read.controls
