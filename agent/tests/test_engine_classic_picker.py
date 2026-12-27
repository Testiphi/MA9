"""Unit tests for Android basic_cycle daily_loot pure engine routing & Classic selection dedup."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from test_mp_runtime import _FakeContext, _FakeController, _make_detail_frame, _make_list_frame
from ma9_agent import mp_car_selection as car_selection
from ma9_agent.android_host import AndroidHostSession, AndroidTaskResult
from ma9_agent.basic_cycle import BasicCycle
from ma9_agent.engine.bridge import BridgeSummary, run_android_bridged_task
from ma9_agent.engine.campaign import Report
from ma9_agent.engine.classic_selection import choose_classic_car
from ma9_agent.engine.common_pages import offer, rewards
from ma9_agent.engine.evidence import Car, Observation, Risk
from ma9_agent.engine.host import Host
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.loot_cycle_bridge import format_android_loot_result, make_loot_cycle_hooks
from ma9_agent.models import League
from ma9_agent.mp_card_screen import MPCardVisual

from ma9_agent.mp_classic_screen import MP_DETAIL_PLAY_BTN_ROI_720P, MP_DETAIL_TD_ON_ROI_720P
from ma9_agent.viewport import layout_of_frame

ROOT = Path(__file__).resolve().parents[2]


def _make_y700_italic_fuel_frame(base: np.ndarray) -> tuple[np.ndarray, list[int]]:
    """Paint a realistic Y700 16:10 7/7 italic-slash fuel glyph + lit yellow fuel can."""
    f = base.copy()
    if f.shape[:2] != (802, 1280):
        f = np.zeros((802, 1280, 3), dtype=np.uint8)
    layout = layout_of_frame(f)
    px, py, pw, ph = layout.roi_xywh_to_canvas(MP_DETAIL_PLAY_BTN_ROI_720P, "right", v_anchor="bottom")
    f[py:py + ph, px:px + pw] = (20, 240, 175)
    tx, ty, tw, th = layout.roi_xywh_to_canvas(MP_DETAIL_TD_ON_ROI_720P, "right", v_anchor="bottom")
    f[ty:ty + th, tx:tx + tw] = (20, 240, 175)
    f[16:40, 648:672] = (235, 130, 20)  # top-bar blue token icon
    bx, by = 513, 732
    f[by - 2:by + 26, bx - 38:bx - 10] = (30, 200, 235)  # lit yellow fuel can
    # White numerator '7'
    f[by + 2:by + 6, bx + 2:bx + 12] = (240, 245, 250)
    f[by + 6:by + 22, bx + 8:bx + 12] = (240, 245, 250)
    # Right-slanted yellow '/' (top_x - bot_x >= 4px)
    for dy in range(22):
        sx = bx + 28 - int(round(dy * 0.45))
        f[by + 2 + dy, sx:sx + 3] = (40, 210, 245)
    # Yellow denominator '7'
    f[by + 2:by + 6, bx + 34:bx + 44] = (40, 210, 245)
    f[by + 6:by + 22, bx + 40:bx + 44] = (40, 210, 245)
    return f, [bx, by, 47, 25]


class AndroidBasicCycleLootEngineTests(unittest.TestCase):
    def test_basic_cycle_daily_loot_routes_to_new_engine_and_settles_two_rounds(self):
        with TemporaryDirectory() as tmp:
            data_root = Path(tmp)
            for rel in (
                "data/generated/vehicle_catalog.json",
                "data/generated/td_progress_digits.npz",
                "data/generated/all_261_strategies_v2.json",
                "data/sources/cn_max_rank_catalog.csv",
            ):
                p = data_root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.touch()

            t = [100.0]
            wall = [50000.0]
            cycle = BasicCycle(
                data_root, "regular", "30m", scope="loot_only",
                clock=lambda: t[0], now=lambda: wall[0],
            )
            task = json.loads(cycle.take_json())
            self.assertEqual(task["task_id"], "daily_loot")
            self.assertEqual(task["params"]["rounds"], 2)

            host_session = AndroidHostSession(
                data_root, data_root, capture_fn=lambda: None, ocr_fn=lambda *_: [],
                tap_fn=lambda *_: True, swipe_fn=lambda *_: True,
                touch_down_fn=lambda *_: True, touch_up_fn=lambda *_: True,
                supports_multitouch=True, input_backend_name="shizuku_multitouch",
            )
            host_session.context.basic_cycle = cycle

            ledger = StartLedger(data_root / "debug/engine/starts.jsonl", lambda: wall[0])
            dummy_host = SimpleNamespace(ledger=ledger, start_tap_wrapper=None)
            progress_events: list[tuple] = []

            def fake_execute(context, root, **kwargs):
                self.assertEqual(kwargs["mode_key"], "daily.loot")
                self.assertIs(kwargs["cycle"], cycle)
                self.assertEqual(kwargs["max_rounds"], 2)
                sid = "eng-loot-test-001"
                before_launch, on_settled, meta = make_loot_cycle_hooks(
                    cycle, dummy_host, session_id=sid,
                    on_progress=lambda *a: progress_events.append(a),
                )
                coins = 23891707
                for idx in range(2):
                    self.assertIsNone(before_launch({}, None, {}, (27941, coins)))
                    self.assertTrue(dummy_host.start_tap_wrapper(cycle.permit_tap))
                    coins_after = coins + 4200
                    on_settled({
                        "before": (27941, coins),
                        "after": (27941, coins_after),
                        "coins": 4200,
                        "coins_earned": 4200,
                        "selection": {"vehicle_title": "KTM X-BOW GTX"},
                    })
                    coins = coins_after
                return BridgeSummary(
                    ok=True, status_code="completed", terminal="round_limit",
                    booked_rounds=2, booked_coins=8400, starts_sent=2,
                    report=Report("finished", "goal", {"daily.loot": 2}, 10.0),
                    facts={"after": (27941, coins)}, engine_dir="debug/engine",
                    loot_meta=meta,
                )

            with patch("ma9_agent.daily_loot.run", side_effect=AssertionError("legacy daily_loot must not run")), \
                 patch("ma9_agent.engine.bridge.execute_bridged_job", side_effect=fake_execute):
                res = host_session.run_task("daily_loot", task["params"])

            self.assertTrue(res.ok, res.summary)
            self.assertEqual(res.status, "completed")
            self.assertEqual(res.report["engine"], "state_machine")
            self.assertEqual(res.report["rounds_settled"], 2)
            self.assertEqual(res.report["coins_earned"], 8400)
            self.assertEqual(res.report["balance_after"], [27941, 23900107])
            self.assertFalse(res.report["race_in_flight"])
            cycle.accept_json(res.to_json())
            self.assertEqual(cycle.counts["daily_loot"], 2)
            self.assertEqual(cycle.coins, 8400)
            self.assertEqual(cycle.wallet, (27941, 23900107))
            self.assertEqual(len(progress_events), 2)
            cycle.close()

    def test_117_rewards_and_triple_free_offer_pass_in_one_frame(self):
        frame = np.zeros((802, 1280, 3), dtype=np.uint8)
        rows_117 = (
            {"text": "第1", "confidence": 0.999, "box": [37, 45, 178, 113]},
            {"text": "比赛奖励", "confidence": 0.999, "box": [286, 54, 159, 51]},
            {"text": "00.00.000", "confidence": 0.524, "box": [351, 115, 134, 13]},
            {"text": "排名", "confidence": 0.998, "box": [70, 201, 108, 60]},
            {"text": "奖励", "confidence": 0.999, "box": [71, 285, 110, 60]},
            {"text": "4,200", "confidence": 0.992, "box": [105, 377, 101, 40]},
            {"text": "总金币", "confidence": 0.997, "box": [71, 572, 103, 41]},
            {"text": "继续", "confidence": 0.9999, "box": [1026, 718, 56, 32]},
        )
        pr_rew = rewards(Observation(1, 1.0, frame, rows_117))
        self.assertIsNotNone(pr_rew)
        self.assertIn("继续", pr_rew.controls)

        rows_offer = (
            {"text": "第1", "confidence": 0.999, "box": [37, 45, 178, 113]},
            {"text": "比赛奖励", "confidence": 0.999, "box": [286, 54, 159, 51]},
            {"text": "你的用时", "confidence": 0.99, "box": [240, 112, 100, 28]},
            {"text": "00:28:083", "confidence": 0.99, "box": [350, 112, 135, 28]},
            {"text": "4,200", "confidence": 0.992, "box": [105, 377, 101, 40]},
            {"text": "立刻获得三倍", "confidence": 0.99, "box": [500, 220, 240, 45]},
            {"text": "免费", "confidence": 0.99, "box": [1000, 560, 80, 40]},
            {"text": "错失机会", "confidence": 0.99, "box": [980, 715, 140, 40]},
        )
        pr_off = offer(Observation(2, 2.0, frame, rows_offer))
        self.assertIsNotNone(pr_off)
        self.assertIn("错失机会", pr_off.controls)
        self.assertIsNone(rewards(Observation(2, 2.0, frame, rows_offer)))


class ClassicSelectionDedupAndItalicFuelTests(unittest.TestCase):
    def test_rejected_car_zero_duplicate_click_across_fast_reuse_and_main_loop(self):
        list_frame = _make_list_frame(League.PLATINUM)
        det_bad = _make_detail_frame(play_lit=True, td_on=True)
        det_good = _make_detail_frame(play_lit=True, td_on=True)
        card_bad = MPCardVisual(
            0, (120, 195, 450, 227), True, "HAS_OIL", 1000, True, False, 6, 6,
            4456, (250, 300), vehicle_title="PAGANI IMOLA",
        )
        card_good = MPCardVisual(
            1, (620, 195, 450, 227), True, "HAS_OIL", 1000, True, False, 6, 6,
            4407, (750, 300), vehicle_title="MCLAREN SENNA",
        )
        state = {"screen": list_frame, "clicks": []}

        def on_action(kind, *args):
            if kind != "click":
                return
            x, y = args
            state["clicks"].append((x, y))
            if (x, y) == (250, 300):
                state["screen"] = det_bad
            elif (x, y) == (750, 300):
                state["screen"] = det_good
            elif (x, y) == (40, 30):
                state["screen"] = list_frame

        ctrl = _FakeController(on_action=on_action)
        ctx = _FakeContext(ctrl)

        def fake_ocr(_ctx, frame, _roi):
            if frame is det_bad:
                return [
                    {"text": "0/7", "confidence": 0.99, "box": [510, 650, 60, 28]},
                    {"text": "开始", "confidence": 0.99, "box": [1080, 640, 60, 30]},
                ]
            if frame is det_good:
                return [
                    {"text": "7/7", "confidence": 0.99, "box": [510, 650, 60, 28]},
                    {"text": "开始", "confidence": 0.99, "box": [1080, 640, 60, 30]},
                    {"text": "MCLAREN", "confidence": 0.99, "box": [172, 120, 90, 22]},
                    {"text": "SENNA", "confidence": 0.99, "box": [172, 144, 90, 28]},
                    {"text": "4,407", "confidence": 0.99, "box": [950, 120, 80, 24]},
                ]
            return []

        # Fast-reuse sees only card_bad; main loop sees both card_bad & card_good.
        scans = [
            {"cards": [card_bad], "dividers": []},
            {"cards": [card_bad, card_good], "dividers": []},
        ]
        with patch.object(car_selection, "scan_mp_viewport", side_effect=lambda *a, **kw: scans.pop(0) if scans else {"cards": [card_bad, card_good], "dividers": []}), \
             patch.object(car_selection, "anchor_league_right_end", return_value={"anchored": True, "via_next_tab": False}), \
             patch.object(car_selection, "_grid_swipe", return_value=True):
            out = car_selection.select_mp_car_smart(
                ctx, League.PLATINUM,
                rank_catalog=[("PAGANI IMOLA", 4564, 6), ("MCLAREN SENNA", 4407, 6)],
                ensure_owned_filter=False, require_verified_fuel=True,
                selection_strategy={"zero_swipe_fast_reuse": True, "allow_lower_league_fallback": False},
                capture_fn=lambda _: state["screen"], ocr_fn=fake_ocr, sleep=lambda _: None,
            )
        self.assertEqual(out["status"], "selected_ready")
        self.assertEqual(out["performance"]["model"], "MCLAREN SENNA")
        self.assertEqual(state["clicks"].count((250, 300)), 1)
        self.assertEqual(state["clicks"].count((750, 300)), 1)

    def test_3d_pixel_jitter_never_triggers_viewport_shifted_rescan(self):
        list_frame = _make_list_frame(League.PLATINUM)
        det_good = _make_detail_frame(play_lit=True, td_on=True)
        card_good = MPCardVisual(
            0, (420, 195, 450, 227), True, "HAS_OIL", 1000, True, False, 6, 6,
            4407, (550, 300), vehicle_title="MCLAREN SENNA",
        )
        state = {"detail": False, "scans": 0}
        ctrl = _FakeController(on_action=lambda *_: state.update(detail=True))
        ctx = _FakeContext(ctrl)

        def jitter_capture(_):
            if state["detail"]:
                return det_good
            f = list_frame.copy()
            # Mutate car-body region every single capture to simulate 3D animation shimmer
            f[260:380, 500:700] = np.random.default_rng(state["scans"] + 7).integers(20, 220, (120, 200, 3), dtype=np.uint8)
            return f

        def scan_once(*a, **kw):
            state["scans"] += 1
            return {"cards": [card_good], "dividers": []}

        def fake_ocr(_ctx, frame, _roi):
            if frame is det_good:
                return [
                    {"text": "7/7", "confidence": 0.99, "box": [510, 650, 60, 28]},
                    {"text": "开始", "confidence": 0.99, "box": [1080, 640, 60, 30]},
                    {"text": "MCLAREN", "confidence": 0.99, "box": [172, 120, 90, 22]},
                    {"text": "SENNA", "confidence": 0.99, "box": [172, 144, 90, 28]},
                    {"text": "4,407", "confidence": 0.99, "box": [950, 120, 80, 24]},
                ]
            return []

        with patch.object(car_selection, "scan_mp_viewport", side_effect=scan_once), \
             patch.object(car_selection, "anchor_league_right_end", return_value={"anchored": True, "via_next_tab": False}):
            out = car_selection.select_mp_car_smart(
                ctx, League.PLATINUM,
                rank_catalog=[("MCLAREN SENNA", 4407, 6)],
                ensure_owned_filter=False, require_verified_fuel=True,
                selection_strategy={"zero_swipe_fast_reuse": False, "allow_lower_league_fallback": False},
                capture_fn=jitter_capture, ocr_fn=fake_ocr, sleep=lambda _: None,
            )
        self.assertEqual(out["status"], "selected_ready")
        self.assertEqual(state["scans"], 1)

    def test_y700_717_italic_fuel_and_roi_batch_confirm_in_one_pass_and_reuse_in_chosen(self):
        list_frame = _make_list_frame(League.PLATINUM)
        det_frame, fuel_box = _make_y700_italic_fuel_frame(np.zeros((802, 1280, 3), dtype=np.uint8))
        card = MPCardVisual(
            0, (420, 195, 450, 227), True, "HAS_OIL", 1000, True, False, 6, 6,
            4456, (550, 300), vehicle_title="PAGANI IMOLA",
        )
        detail_roi_rows = [
            {"text": "27,941 +", "confidence": 0.97, "box": [700, 17, 100, 24]},
            {"text": "23,916,907+", "confidence": 0.97, "box": [861, 19, 130, 20]},
            {"text": "PAGANI", "confidence": 0.99, "box": [173, 120, 87, 21]},
            {"text": "IMOLA", "confidence": 0.99, "box": [171, 144, 91, 29]},
            {"text": "4,456/4,564", "confidence": 0.998, "box": [858, 140, 183, 28]},
            {"text": "最大速度", "confidence": 1.0, "box": [123, 275, 101, 29]},
            {"text": "378.5", "confidence": 0.999, "box": [342, 276, 77, 29]},
            {"text": "加速", "confidence": 1.0, "box": [124, 345, 53, 27]},
            {"text": "79.94", "confidence": 0.999, "box": [333, 344, 85, 28]},
            {"text": "操控性", "confidence": 1.0, "box": [123, 410, 79, 32]},
            {"text": "68.08", "confidence": 0.992, "box": [341, 411, 77, 29]},
            {"text": "氮气", "confidence": 1.0, "box": [123, 478, 56, 31]},
            {"text": "67.81", "confidence": 0.998, "box": [340, 479, 74, 29]},
            {"text": "717", "confidence": 0.92, "box": fuel_box},
            {"text": "TOUCHDRIVE", "confidence": 0.997, "box": [824, 700, 131, 21]},
            {"text": "开", "confidence": 1.0, "box": [840, 739, 29, 29]},
            {"text": "开始", "confidence": 0.999, "box": [1076, 713, 64, 38]},
        ]
        state = {"detail": False, "batch_calls": 0, "full_calls": 0, "local_fuel_calls": 0}
        ctrl = _FakeController(on_action=lambda *_: state.update(detail=True))
        ctx = _FakeContext(ctrl)

        def fake_batch(frame, rects):
            state["batch_calls"] += 1
            return list(detail_roi_rows)

        def fake_ocr(_ctx, frame, roi):
            if frame is det_frame:
                if roi == (0, 0, frame.shape[1], frame.shape[0]):
                    state["full_calls"] += 1
                else:
                    state["local_fuel_calls"] += 1
                return [{"text": "717", "confidence": 0.92, "box": fuel_box}]
            return []

        sink: dict = {}
        with patch.object(car_selection, "scan_mp_viewport", return_value={"cards": [card], "dividers": []}), \
             patch.object(car_selection, "anchor_league_right_end", return_value={"anchored": True, "via_next_tab": False}):
            out = car_selection.select_mp_car_smart(
                ctx, League.PLATINUM,
                rank_catalog=[("PAGANI IMOLA", 4564, 6)],
                ensure_owned_filter=False, require_verified_fuel=True,
                selection_strategy={"zero_swipe_fast_reuse": True, "allow_lower_league_fallback": False},
                capture_fn=lambda _: det_frame if state["detail"] else list_frame,
                ocr_fn=fake_ocr, sleep=lambda _: None,
                detail_sink=sink, read_detail_batch=fake_batch,
            )
        self.assertEqual(out["status"], "selected_ready")
        self.assertEqual(out["detail"]["fuel_cur"], 7)
        self.assertEqual(out["detail"]["fuel_max"], 7)
        self.assertEqual(state["batch_calls"], 1)
        self.assertEqual(state["full_calls"], 0)
        self.assertLessEqual(state["local_fuel_calls"], 2)
        self.assertIs(sink["frame"], det_frame)

        # Verify Host.chosen() reuses verified detail rows with 0 extra OCR calls & latches detail L1 ROI.
        with TemporaryDirectory() as tmp:
            host = Host(ctx, ROOT, folder=Path(tmp))
            host.shown = det_frame
            host.read_part = lambda _f, _r: []
            host.identify = lambda _f: (_ for _ in ()).throw(AssertionError("host.chosen must reuse verified detail!"))
            claim = Car(None, 4456, 7, 7)
            sel = host.chosen(claim, "selected_ready", {"league": "白金"}, verified=(sink["frame"], sink["rows"]))
            self.assertEqual(sel.choice.value, "ready")
            self.assertEqual(sel.car.score, 4456)
            self.assertEqual(sel.car.fuel, 7)
            self.assertEqual(sel.car.figures, ("378.5", "79.94", "68.08", "67.81"))
            self.assertEqual(host.observer._roi_hint, "detail")

    def test_red_event_ribbon_on_garage_never_triggers_race_conflict(self):
        from ma9_agent.engine import common_pages
        from ma9_agent.engine.evidence import Observation
        from ma9_agent.td_hud_reader import _MM_PLAYER_X_720P, _MM_PLAYER_Y_720P, _MM_RIM6_720P, is_race_hud_alive

        # Reproduce real garage card red event ribbon sitting on minimap rim pixels without pause/pink HUD.
        frame = np.zeros((802, 1280, 3), dtype=np.uint8)
        for dx, dy in _MM_RIM6_720P:
            frame[_MM_PLAYER_Y_720P + dy, _MM_PLAYER_X_720P + dx] = (45, 10, 230)
        hud = is_race_hud_alive(frame, bgr=True)
        self.assertTrue(hud.alive)
        self.assertFalse(hud.entry_signal)
        obs = Observation(1, 0.0, frame, ())
        self.assertFalse(common_pages._hud(obs))
        self.assertIsNone(common_pages.race(obs))

        # Real active race HUD (pause bars, no top-bar wallet) still triggers common_pages.race().
        race_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        race_frame[53, 51] = (240, 240, 240)
        race_frame[53, 71] = (240, 240, 240)
        race_frame[53, 60] = (20, 20, 20)
        race_obs = Observation(2, 0.0, race_frame, ())
        self.assertTrue(common_pages._hud(race_obs))
        self.assertIsNotNone(common_pages.race(race_obs))

        # Top-bar wallet currencies on menu/garage also block race even if pause pixels match.
        wallet_rows = (
            {"text": "15,514 +", "confidence": 0.99, "box": [700, 17, 100, 24]},
            {"text": "7,204,499+", "confidence": 0.99, "box": [861, 19, 130, 20]},
        )
        with patch.object(common_pages, "_wallet", return_value={"blue_tokens": 15514, "coins": 7204499}):
            self.assertFalse(common_pages._hud(Observation(3, 0.0, race_frame, wallet_rows)))

    def test_android_host_restart_without_maa_uses_daily_game_port_or_returns_false_cleanly(self):
        import sys
        from ma9_agent import game_client
        from ma9_agent.engine.host import Host

        with TemporaryDirectory() as tmp:
            # 1) Without daily_game_port and without maa/post_shell: returns False without calling desktop wake.
            ctx_no_port = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=object()))
            host = Host(ctx_no_port, ROOT, folder=Path(tmp))
            with patch.dict(sys.modules, {"maa": None, "maa.controller": None}), \
                 patch.object(game_client, "wake", side_effect=AssertionError("must not call desktop wake")):
                self.assertFalse(host.restart())

            # 2) With daily_game_port bound: restarts natively via Shizuku without importing maa.
            calls = []
            pkg = game_client.CLIENTS["应用宝"][0]
            ctx_port = SimpleNamespace(
                tasker=SimpleNamespace(stopping=False, controller=object()),
                daily_game_port=SimpleNamespace(
                    inspect=lambda: pkg,
                    close=lambda: calls.append("close") or True,
                    reopen=lambda: calls.append("reopen") or True,
                ),
            )
            host_port = Host(ctx_port, ROOT, folder=Path(tmp))
            host_port.clock.sleep = lambda _s: None
            with patch.dict(sys.modules, {"maa": None, "maa.controller": None}), \
                 patch("ma9_agent.mp_control.wait_or_stop"):
                self.assertTrue(host_port.restart())
            self.assertEqual(calls, ["close", "reopen"])

    def test_mp_flow_preview_allows_touchdrive_off_while_live_requires_td_on(self):
        from ma9_agent.engine.chart import Fail, Finish
        from ma9_agent.engine.evidence import Car
        from ma9_agent.engine.mp_flow import Choice, Selection, at_detail

        car_obj = Car(("495.5", "85.20", "55.00", "68.00"), 5033, 9, 9)
        base_facts = {
            "touchdrive": False, "fuel": 9, "tank": 9, "score": 5033,
            "figures": car_obj.figures, "playable": True,
            "blue_tokens": 15514, "coins": 7204499,
        }
        now = SimpleNamespace(facts=base_facts)

        def _make_run(preview: bool):
            memo = SimpleNamespace(
                preview=preview,
                lobby={"league": "传奇", "rating": 2432, "milestone": 34000},
                selection=Selection(Choice.READY, "selected_ready", 5033, {"vehicle_title": "VENOM F5"}, car=car_obj),
                before_launch=None,
                detail=None,
            )
            return SimpleNamespace(memo=memo, purse=SimpleNamespace(read=lambda _f: (15514, 7204499)))

        # Preview with TD=False & fuel=9 -> Finish("preview") recording touchdrive=False faithfully.
        res_prev = at_detail(_make_run(preview=True), now)
        self.assertIsInstance(res_prev, Finish)
        self.assertEqual(res_prev.result, "preview")
        self.assertIs(res_prev.facts["touchdrive"], False)

        # Preview with fuel=0 -> still Fail(car_not_ready).
        res_empty = at_detail(_make_run(preview=True), SimpleNamespace(facts={**base_facts, "fuel": 0}))
        self.assertIsInstance(res_empty, Fail)
        self.assertEqual(res_empty.reason, "car_not_ready")

        # Live with TD=False -> still strictly Fail(car_not_ready).
        res_live = at_detail(_make_run(preview=False), now)
        self.assertIsInstance(res_live, Fail)
        self.assertEqual(res_live.reason, "car_not_ready")

    def test_prepare_android_bundle_incremental_sync_preserves_mtime_and_prunes_stale(self):
        import os
        from tools import prepare_android_bundle as prep

        with TemporaryDirectory() as tmp:
            src_dir, dst_dir = Path(tmp) / "src", Path(tmp) / "dst"
            src_dir.mkdir()
            f_keep = src_dir / "keep.txt"
            f_keep.write_text("hello", encoding="utf-8")
            stale = dst_dir / "old" / "stale.py"
            stale.parent.mkdir(parents=True)
            stale.write_text("stale", encoding="utf-8")

            expected: set[Path] = set()
            stats = {"written": 0, "skipped": 0, "removed": 0}
            prep._sync_file(f_keep, dst_dir / "keep.txt", expected, stats)
            self.assertEqual((stats["written"], stats["skipped"]), (1, 0))
            os.utime(dst_dir / "keep.txt", (1_700_000_000, 1_700_000_000))

            # Second sync skips identical file without changing mtime, and prunes stale file + empty dir.
            expected2: set[Path] = set()
            stats2 = {"written": 0, "skipped": 0, "removed": 0}
            prep._sync_file(f_keep, dst_dir / "keep.txt", expected2, stats2)
            removed = prep._prune_extraneous(dst_dir, expected2)
            self.assertEqual((stats2["written"], stats2["skipped"], removed), (0, 1, 1))
            self.assertEqual(int((dst_dir / "keep.txt").stat().st_mtime), 1_700_000_000)
            self.assertFalse(stale.exists())
            self.assertFalse(stale.parent.exists())

    def test_build_campaign_classic_goal_uses_keyword_rank_and_mp_packs_include_daily_loot(self):
        from ma9_agent.engine.host import Host, build_campaign
        from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY

        cat = DEFAULT_REGISTRY.catalog_for(("classic",))
        self.assertTrue({"daily_gallery", "loot_hub", "loot_garage"}.issubset(cat.pages))

        with TemporaryDirectory() as tmp:
            ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=None))
            host = Host(ctx, ROOT, folder=Path(tmp), modes=("classic",))
            camp = build_campaign(host, classic={}, preview=True)
            goal = camp.plans[0].job.goal
            self.assertIsNone(goal.rank)
            self.assertEqual(goal.leagues, frozenset())
            self.assertFalse(goal.reached({"league": "白金", "rating": 1883, "milestone": 34000, "rank": 9391}))

    def test_hub_and_lobby_budget_and_post_tap_wait_prevent_spam_taps(self):
        from engine_kit import Rig, Screen, spec
        from ma9_agent.engine.chart import Chart, Engine, Finish, State
        from ma9_agent.engine.loot_flow import LOOT_STATES, LootRound
        from ma9_agent.engine.mp_flow import CLASSIC, STATES, Goal, Round

        self.assertGreaterEqual(LOOT_STATES["hub"].budget.inputs, 6)
        self.assertEqual(STATES["lobby"].budget.inputs, 6)

        # 1) Real Engine + VirtualClock loop on LOOT_STATES["hub"]: 3 consecutive taps strictly >= 2.2s apart.
        loot_taps: list[float] = []
        loot_done = State("choose", run=lambda _r: Finish("ok"))
        loot_chart = Chart("loot_hub_cooldown", "hub", {"hub": LOOT_STATES["hub"], "choose": loot_done})
        loot_wallet = {"blue_tokens": 27969, "coins": 24135251}
        rig1 = Rig(
            [spec("loot_hub"), spec("loot_garage"), spec("receipt"), spec("reveal"), spec("detail"), spec("menu")],
            lambda: Screen("loot_garage", loot_wallet) if len(loot_taps) >= 3 else Screen("loot_hub", loot_wallet, buttons=("比赛#选车",)),
        )
        self.addCleanup(rig1.close)
        rig1.gateway._tap = lambda _x, _y: loot_taps.append(rig1.clock.monotonic()) or True
        out1 = Engine(loot_chart, rig1.gateway, rig1.clock).run("daily.loot", LootRound(port=None))
        self.assertEqual(out1.result, "ok")
        self.assertEqual(len(loot_taps), 3)
        self.assertGreaterEqual(loot_taps[1] - loot_taps[0], 2.2)
        self.assertGreaterEqual(loot_taps[2] - loot_taps[1], 2.2)

        # 2) Real Engine + VirtualClock loop on STATES["lobby"]: 3 consecutive taps strictly >= 2.2s apart.
        mp_taps: list[float] = []
        mp_done = State("choose", run=lambda _r: Finish("ok"))
        mp_chart = Chart("mp_lobby_cooldown", "lobby", {"lobby": STATES["lobby"], "choose": mp_done})
        lobby_facts = {
            **loot_wallet, "series": CLASSIC, "league": "白金",
            "rating": 1883, "milestone": 34000, "rank": 9391,
        }
        rig2 = Rig(
            [spec("lobby"), spec("series"), spec("garage"), spec("detail"), spec("menu")],
            lambda: Screen("garage", loot_wallet) if len(mp_taps) >= 3 else Screen("lobby", lobby_facts, buttons=("开始#选车",)),
        )
        self.addCleanup(rig2.close)
        rig2.gateway._tap = lambda _x, _y: mp_taps.append(rig2.clock.monotonic()) or True
        out2 = Engine(mp_chart, rig2.gateway, rig2.clock).run("classic", Round(port=None, goal=Goal()))
        self.assertEqual(out2.result, "ok")
        self.assertEqual(len(mp_taps), 3)
        self.assertGreaterEqual(mp_taps[1] - mp_taps[0], 2.2)
        self.assertGreaterEqual(mp_taps[2] - mp_taps[1], 2.2)

    def test_promo_banner_exempted_without_visible_loot_tile_and_blocks_danger(self):
        from ma9_agent.engine.evidence import Observation, Risk, assess_risk
        from ma9_agent.engine.loot_pages import daily_gallery

        frame = np.full((802, 1280, 3), 120, dtype=np.uint8)
        frame[:48, :58] = 255
        for ax, ay in ((32, 28), (42, 16), (42, 40)):
            frame[ay:ay + 4, ax:ax + 4] = 0
        base_rows = (
            {"text": "每日赛事", "confidence": 0.99, "box": [70, 80, 120, 32]},
            {"text": "精选奖励", "confidence": 0.99, "box": [1144, 240, 93, 27]},
            {"text": "限时充值奖励", "confidence": 0.99, "box": [86, 212, 244, 42]},
            {"text": "充值赛事 赛事期间进行购买，领取稀有奖励。", "confidence": 0.99, "box": [92, 298, 540, 32]},
            {"text": "进入", "confidence": 0.99, "box": [146, 718, 60, 32]},
        )
        # Without any visible 0-ticket loot tile (root=None -> tiles=[]), promo copy is exempted so seek_gallery can swipe.
        read = daily_gallery(Observation(1, 0.0, frame, base_rows), root=None)
        self.assertIsNotNone(read)
        self.assertNotIn("战利品入口", read.controls)
        self.assertNotIn("战利品卡片", read.controls)
        kept = [r for r in base_rows if r not in read.explained]
        self.assertLessEqual(assess_risk(kept, frame).level, Risk.GLYPH)

        # Any price / confirmation danger word inside the page must NOT be exempted.
        danger_rows = (*base_rows, {"text": "确认购买¥30", "confidence": 0.99, "box": [520, 340, 160, 32]})
        bad_read = daily_gallery(Observation(2, 0.0, frame, danger_rows), root=None)
        self.assertIsNotNone(bad_read)
        self.assertEqual(bad_read.explained, ())
        self.assertGreaterEqual(assess_risk(danger_rows, frame).level, Risk.OFFER)

    def test_dimmed_claim_guide_recognized_via_ocr_fallback_and_blocks_risk(self):
        from ma9_agent.engine.evidence import Observation
        from ma9_agent.engine.loot_pages import daily_gallery

        for shape in ((720, 1280, 3), (720, 1600, 3)):
            h, w, _ = shape
            frame = np.full(shape, 32, dtype=np.uint8)  # Dimmed top bar mean < 65, no template image pasted.
            dx = (w - 1280) // 2
            rows = (
                {"text": "精选奖励", "confidence": 0.99, "box": [w - 140, 217, 93, 27]},
                {"text": "可领取", "confidence": 0.96, "box": [dx + 590, 400, 100, 34]},
                {"text": "领取", "confidence": 0.99, "box": [dx + 600, 650, 72, 34]},
            )
            read = daily_gallery(Observation(1, 0.0, frame, rows), root=None)
            self.assertIsNotNone(read, shape)
            self.assertTrue(read.facts.get("guide"))
            self.assertIn("关闭引导", read.controls)
            self.assertNotIn("战利品入口", read.controls)

            # Spending risk word blocks OCR fallback so paid modals are never misclassified as tutorial guide.
            risky = (*rows, {"text": "购买", "confidence": 0.98, "box": [dx + 560, 310, 64, 28]})
            self.assertIsNone(daily_gallery(Observation(2, 0.0, frame, risky), root=None))

    def test_campaign_restart_unavailable_halts_immediately_without_sleep(self):
        from engine_kit import Rig, spec
        from ma9_agent.engine.campaign import Campaign, Plan
        from ma9_agent.engine.chart import Outcome
        from ma9_agent.engine.recovery import Fault

        rig = Rig([spec("home")])
        self.addCleanup(rig.close)
        restarts = []
        t0 = rig.clock.monotonic()
        job = SimpleNamespace(
            name="daily.loot",
            run=lambda: Outcome("failed", "screen_unreadable", "approach", Fault.CLIENT),
        )
        camp = Campaign(
            [Plan(job)], rig.ledger, rig.clock, rig.folder / "board.json",
            restart=lambda: restarts.append(rig.clock.monotonic()) or False,
            journal=rig.journal,
        )
        report = camp.run(seconds=3600)
        self.assertEqual(report.status, "halted")
        self.assertEqual(report.reason, "client: restart_unavailable")
        self.assertEqual(len(restarts), 1)
        self.assertLess(rig.clock.monotonic() - t0, 30.0)

    def test_car_picker_confirm_detail_escalates_force_full_and_reports_diagnostics(self):
        from ma9_agent.engine.car_picker.picker import CarPicker
        from ma9_agent.engine.car_picker.types import CarCandidate, PickerStatus, ScanSummary
        from ma9_agent.engine.evidence import Risk
        from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER

        # 1) Verify detail_fuel L1 ROI starts at >= 502 (never slices yellow fuel can at x=478..501) and covers 2/7 & 10/10.
        y700 = np.zeros((802, 1280, 3), dtype=np.uint8)
        fuel_roi = next(r for r in DEFAULT_ROI_PROVIDER.rois_for("detail", y700) if r[1] >= 700 and r[0] < 650)
        self.assertGreaterEqual(fuel_roi[0], 502)
        self.assertLessEqual(fuel_roi[0], 504)
        self.assertGreaterEqual(fuel_roi[2], 586)

        # 2) Verify _confirm_detail_landing switches to force_full=True on attempt >= 3 and recovers fuel cleanly.
        look_flags: list[tuple[bool, bool]] = []
        tracker = SimpleNamespace(streak=0)

        def fake_look(*, force_ocr=False, force_full=False):
            look_flags.append((force_ocr, force_full))
            tracker.streak = 2 if force_full else 1
            return SimpleNamespace(
                page="detail",
                spec=SimpleNamespace(hazard=False),
                risk=SimpleNamespace(level=Risk.CLEAR),
                facts={
                    "touchdrive": True,
                    "fuel": 2 if force_full else None,
                    "tank": 7 if force_full else None,
                    "score": 4963,
                    "figures": ("468.4", "78.54", "47.88", "46.91"),
                },
            )

        gw = SimpleNamespace(look=fake_look, tracker=tracker, purse=SimpleNamespace(read=lambda _f: None))
        picker = CarPicker(gw, SimpleNamespace(sleep=lambda _s: None), None, None, None, tap_fn=lambda *_: True)
        cand = CarCandidate(
            vehicle_id="venom_gt", title="VENOM GT", score=4963, max_score=4963,
            fuel=2, capacity=7, stars=6, max_stars=6, box=(720, 200, 1080, 420),
            point=(900, 300), playable=True, uncertain=False,
        )
        summary = ScanSummary(swipes=0, at_left_edge=True, at_right_edge=False, swept_to_end=False, uncertain_count=0)
        res = picker._confirm_detail_landing(cand, summary)
        self.assertEqual(res.status, PickerStatus.READY)
        self.assertEqual(look_flags[:3], [(False, False)] * 3)
        self.assertEqual(look_flags[3], (True, True))

        # 3) When detail stays unconfirmed, reason & facts contain full diagnostic snapshot.
        def bad_look(*, force_ocr=False, force_full=False):
            tracker.streak = 1
            return SimpleNamespace(
                page="detail",
                spec=SimpleNamespace(hazard=False),
                risk=SimpleNamespace(level=Risk.CLEAR),
                facts={"touchdrive": True, "fuel": None, "tank": None, "score": 4963, "figures": None},
            )

        gw_bad = SimpleNamespace(look=bad_look, tracker=tracker, purse=SimpleNamespace(read=lambda _f: None))
        picker_bad = CarPicker(gw_bad, SimpleNamespace(sleep=lambda _s: None), None, None, None, tap_fn=lambda *_: True)
        bad_res = picker_bad._confirm_detail_landing(cand, summary)
        self.assertEqual(bad_res.status, PickerStatus.UNSURE)
        self.assertIn("detail_not_confirmed:", bad_res.reason)
        self.assertIn("fuel=None/None", bad_res.reason)
        self.assertEqual((bad_res.facts["page"], bad_res.facts["score"], bad_res.facts["has_figures"]),
                         ("detail", 4963, False))

    def test_detail_italic_recheck_prefers_tight_roi_avoiding_fuel_can_collapse(self):
        from ma9_agent.detail_fuel_italic import _ITALIC_RECHECK_ROI, detail_italic_fuel_rows
        from ma9_agent.mp_classic_screen import FUEL_READ_ROI

        frame, fuel_box = _make_y700_italic_fuel_frame(np.zeros((802, 1280, 3), dtype=np.uint8))
        layout = layout_of_frame(frame)
        tight_roi = layout.roi_xywh_to_canvas(_ITALIC_RECHECK_ROI, "center", v_anchor="bottom")
        wide_roi = layout.roi_xywh_to_canvas(FUEL_READ_ROI, "center", v_anchor="bottom")
        seen = SimpleNamespace(
            blocked_reason=None, fuel_cur=None, touchdrive_on=True,
            play_button_lit=True, play_button_text="开始",
        )
        rows = (
            {"text": "01小时44分后补充", "confidence": 0.96, "box": [470, 688, 128, 26]},
            {"text": "217", "confidence": 0.980, "box": fuel_box},
            {"text": "开始", "confidence": 0.999, "box": [1076, 713, 64, 38]},
        )

        # 1) Wide FUEL_READ_ROI includes the yellow fuel can and collapses to '21' (0.798),
        #    while tight _ITALIC_RECHECK_ROI cleanly reads '217' (0.974) in 1 call.
        called: list[tuple[int, int, int, int]] = []

        def fake_read_roi(roi):
            called.append(roi)
            if roi == tight_roi:
                return [{"text": "217", "confidence": 0.974, "box": fuel_box}]
            if roi == wide_roi:
                return [{"text": "21", "confidence": 0.798, "box": fuel_box}]
            return []

        out = detail_italic_fuel_rows(frame, rows, seen, fake_read_roi)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["text"], "2/7")
        self.assertEqual(called, [tight_roi])

        # 2) If tight ROI misses on extreme left-shifted layout, falls back cleanly to FUEL_READ_ROI.
        called.clear()

        def fallback_read_roi(roi):
            called.append(roi)
            if roi == tight_roi:
                return [{"text": "17", "confidence": 0.80, "box": fuel_box}]
            if roi == wide_roi:
                return [{"text": "217", "confidence": 0.96, "box": fuel_box}]
            return []

        out_fb = detail_italic_fuel_rows(frame, rows, seen, fallback_read_roi)
        self.assertEqual(len(out_fb), 1)
        self.assertEqual(out_fb[0]["text"], "2/7")
        self.assertEqual(called, [tight_roi, wide_roi])

        # 3) Any spending risk word in tight ROI rejects immediately without falling back.
        called.clear()

        def risky_read_roi(roi):
            called.append(roi)
            if roi == tight_roi:
                return [{"text": "购买", "confidence": 0.95, "box": fuel_box}]
            return [{"text": "217", "confidence": 0.99, "box": fuel_box}]

        self.assertEqual(detail_italic_fuel_rows(frame, rows, seen, risky_read_roi), [])
        self.assertEqual(called, [tight_roi])

    def test_race_host_reads_track_strategy_from_shown_loading_banner_before_capture(self):
        from ma9_agent.engine.host import RaceHost
        from ma9_agent.engine.mp_flow import Drive
        from ma9_agent.race_strategy_schema import load_race_strategies

        # Synthesize a 16:10 Y700 loading frame with aligned white city/track + pink lap strips.
        banner = np.zeros((802, 1280, 3), dtype=np.uint8)
        banner[40:72, 123:245] = 245
        banner[76:118, 123:295] = 245
        banner[124:152, 123:224] = (80, 10, 234)
        blank = np.zeros((802, 1280, 3), dtype=np.uint8)

        catalog = load_race_strategies(ROOT / "data/generated/all_261_strategies_v2.json")
        doc = catalog.get("花都疾驰", "铁塔飞跃", allowed_statuses=None, allow_leaf_fallback=False)
        self.assertIsNotNone(doc)
        events: list[tuple[str, dict]] = []
        host = SimpleNamespace(
            root=ROOT,
            data_root=ROOT,
            context=SimpleNamespace(),
            clock=SimpleNamespace(sleep=lambda _s: None),
            shown=banner,
            capture=lambda: blank,
            read_area=lambda _ctx, img, _roi: (
                [{"text": "花都疾驰", "confidence": 0.99, "box": [123, 40, 122, 32]},
                 {"text": "铁塔飞跃", "confidence": 0.99, "box": [123, 76, 172, 42]}]
                if img is banner else []
            ),
            journal=lambda ev, **kw: events.append((ev, kw)),
        )
        race_host = RaceHost(host=host, catalog=catalog)
        seen_docs: list = []

        def fake_drive(_ctx, passed_doc, **_kw):
            seen_docs.append(passed_doc)
            return SimpleNamespace(
                status="finished_race", stop_reason="screen:result", accepted_progress=99,
                strategy_track="花都疾驰/铁塔飞跃", fired_actions=12, fallback_takeover_triggered=False,
            )

        with patch("ma9_agent.td_race_adapter.run_td_strategy_race", side_effect=fake_drive), \
             patch("ma9_agent.track_recognizer.recognize_mp_track_before_race",
                   side_effect=AssertionError("must not miss shown loading banner")):
            outcome = race_host.drive(lambda: None, joining=False)

        self.assertEqual(outcome, Drive.FINISHED)
        self.assertEqual(seen_docs, [doc])
        track_ev = next(kw for ev, kw in events if ev == "track")
        self.assertEqual((track_ev["key"], track_ev["decision"]), ("花都疾驰/铁塔飞跃", "matched"))
        race_ev = next(kw for ev, kw in events if ev == "race")
        self.assertEqual((race_ev["strategy"], race_ev["fired"], race_ev["takeover"]),
                         ("花都疾驰/铁塔飞跃", 12, False))

    def test_y700_daily_gallery_promo_zero_review_and_visits_cap(self):
        from ma9_agent.engine.evidence import Observation
        from ma9_agent.engine.loot_flow import LOOT_CHART
        from ma9_agent.engine import loot_pages
        from ma9_agent.engine.loot_pages import daily_gallery

        # 1) LOOT_CHART visits must exceed gallery_sweeps limit (10) so sweeps end cleanly as missing.
        self.assertGreaterEqual(LOOT_CHART.visits, 14)

        frame = np.full((802, 1280, 3), 120, dtype=np.uint8)
        frame[10:42, 14:46] = 250  # bright top bar & back icon area
        base_rows = (
            {"text": "116,909+", "confidence": 0.98, "box": [688, 17, 112, 23]},
            {"text": "908,413+", "confidence": 0.98, "box": [889, 14, 104, 25]},
            {"text": "限时充值奖励", "confidence": 0.99, "box": [86, 200, 220, 44]},
            {"text": "充值赛事 赛事期间进行购买，领取稀有奖励。", "confidence": 0.98, "box": [86, 286, 520, 32]},
            {"text": "精选奖励", "confidence": 0.99, "box": [1144, 258, 93, 27]},
        )

        # 2) Both Y700 16:10 disputed labels ("40江" & "40正") beside the promo banner pass via
        #    promo-deducted rest_rows -> loot_zero_review -> read_loot_zero(english_v4).
        for cost_text, expect_split in (("40江", True), ("40正", False)):
            with self.subTest(cost_text=cost_text):
                review_calls: list[tuple] = []
                line_models: list[str] = []

                def fake_locate(_f, _r, _d, *, diag=None):
                    if isinstance(diag, dict):
                        diag.update(centers=6, card_hit=1, zero_badge=1, cost_text=cost_text)
                    return []

                def fake_review(_f, rest_rows, _d, cost):
                    review_calls.append((list(rest_rows), cost))
                    # Promo rows must already be stripped before loot_zero_review runs.
                    self.assertFalse(any("购买" in str(r.get("text", "")) or "充值" in str(r.get("text", ""))
                                         for r in rest_rows))
                    return (420, 660), (470, 540, 54, 28)

                def fake_read_zero(_f, box, line_cb, *, split_edge=False):
                    self.assertEqual(box, (470, 540, 54, 28))
                    self.assertEqual(split_edge, expect_split)
                    res = line_cb((498, 541, 19, 24))
                    return len(res) == 1 and res[0]["text"] == "0"

                def fake_read_line(_f, roi, *, model=""):
                    line_models.append(model)
                    return [{"text": "0", "confidence": 0.99, "box": list(roi)}]

                rows = (*base_rows, {"text": cost_text, "confidence": 0.72, "box": [472, 540, 54, 28]})
                with patch.object(loot_pages, "gallery", return_value=(1050, 120)), \
                     patch.object(loot_pages, "_back", return_value={"返回": loot_pages._icon("返回", (36, 30))}), \
                     patch.object(loot_pages, "gallery_reward_caption", return_value=None), \
                     patch.object(loot_pages, "locate_loot_tile_points", side_effect=fake_locate), \
                     patch.object(loot_pages, "loot_zero_review", side_effect=fake_review), \
                     patch.object(loot_pages, "read_loot_zero", side_effect=fake_read_zero):
                    obs = Observation(1, 0.0, frame, rows)
                    read = daily_gallery(obs, root=ROOT, read_line=fake_read_line)
                    self.assertNotIn("战利品卡片", read.controls)  # No artwork on this flat frame.
                    self.assertFalse(line_models)
                    point, diag = loot_pages._resolve_loot_tile(obs, ROOT / "assets/resource/image",
                                                               list(read.explained), fake_read_line)

                self.assertIsNotNone(read)
                self.assertEqual(point, (420, 660))
                self.assertEqual(line_models, ["english_v4"])
                self.assertEqual(diag["cost_text"], cost_text)
                self.assertTrue(diag["zero_review"])

        # 3) Forged non-zero ticket costs ("42", "1") are strictly rejected even with promo banner present.
        for bad_cost in ("42", "1"):
            with self.subTest(bad_cost=bad_cost):
                def fake_locate_bad(_f, _r, _d, *, diag=None):
                    if isinstance(diag, dict):
                        diag.update(centers=6, card_hit=1, zero_badge=1, cost_text=bad_cost)
                    return []

                rows = (*base_rows, {"text": bad_cost, "confidence": 0.95, "box": [472, 540, 54, 28]})
                with patch.object(loot_pages, "gallery", return_value=(1050, 120)), \
                     patch.object(loot_pages, "_back", return_value={"返回": loot_pages._icon("返回", (36, 30))}), \
                     patch.object(loot_pages, "gallery_reward_caption", return_value=None), \
                     patch.object(loot_pages, "locate_loot_tile_points", side_effect=fake_locate_bad):
                    read = daily_gallery(
                        Observation(2, 0.0, frame, rows), root=ROOT,
                        read_line=lambda _f, _r, **_: [{"text": "0", "confidence": 0.99, "box": list(_r)}],
                    )
                self.assertIsNotNone(read)
                self.assertNotIn("战利品卡片", read.controls)

    def test_rewards_trims_yellow_coin_icon_bleed_and_offer_preserves_rewards_coins(self):
        from ma9_agent.engine.evidence import Observation
        from ma9_agent.engine.mp_flow import RESULTS
        from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER

        # 1) _RESULT_COINS_ROI covers Y700 16:10 total coins (75..285, 620..682) with 0 clipping and ratio <= 0.255.
        frame = np.zeros((802, 1280, 3), dtype=np.uint8)
        self.assertLessEqual(DEFAULT_ROI_PROVIDER.pixel_ratio("rewards", frame), 0.255)
        self.assertLessEqual(DEFAULT_ROI_PROVIDER.pixel_ratio("rewards", np.zeros((720, 1280, 3), dtype=np.uint8)), 0.255)
        coins_roi = next(r for r in DEFAULT_ROI_PROVIDER.rois_for("rewards", frame) if r[0] < 100 and r[1] > 400)
        self.assertLessEqual(coins_roi[0], 75)
        self.assertGreaterEqual(coins_roi[2], 285)
        self.assertGreaterEqual(coins_roi[3], 685)

        # 2) Paint yellow coin icon at x=75..108 bleeding into OCR box [105, 622, 140, 55] ("14,200").
        frame[630:664, 75:109] = (30, 195, 245)
        rows = (
            {"text": "第1", "confidence": 0.999, "box": [37, 45, 178, 113]},
            {"text": "比赛奖励", "confidence": 0.999, "box": [286, 54, 159, 51]},
            {"text": "总金币", "confidence": 0.997, "box": [71, 572, 103, 41]},
            {"text": "14,200", "confidence": 0.88, "box": [105, 622, 140, 55]},
            {"text": "继续", "confidence": 0.999, "box": [1026, 718, 56, 32]},
        )
        line_calls: list[tuple[tuple, str]] = []

        def fake_line(_f, roi, *, model=""):
            line_calls.append((roi, model))
            return [{"text": "4,200", "confidence": 0.9993, "box": list(roi)}]

        pr = rewards(Observation(1, 1.0, frame, rows), read_line=fake_line)
        self.assertIsNotNone(pr)
        self.assertEqual(pr.facts["coins_earned"], 4200)
        self.assertEqual(len(line_calls), 1)
        self.assertGreaterEqual(line_calls[0][0][0], 110)
        self.assertEqual(line_calls[0][1], "english_v4")

        # 3) Declining triple-offer must not overwrite coins_earned already captured on rewards.
        memo = SimpleNamespace(result={"coins_earned": 4200})
        run = SimpleNamespace(race=object(), memo=memo, saw=lambda *_: None)
        RESULTS["offer"](run, SimpleNamespace(facts={"coins_earned": 12600, "finish_rank": 1}))
        self.assertEqual(memo.result["coins_earned"], 4200)
        self.assertEqual(memo.result["finish_rank"], 1)

    def test_loot_cycle_bridge_vetoes_launch_when_previous_start_uncredited(self):
        from ma9_agent.engine.cycle_bridge import format_android_mp_result, make_cycle_hooks

        with TemporaryDirectory() as tmp:
            ledger = StartLedger(Path(tmp) / "starts.jsonl", lambda: 100.0)
            dummy_host = SimpleNamespace(ledger=ledger, start_tap_wrapper=None)
            cycle = SimpleNamespace(
                emergency_reason=None,
                active_start={"wallet": (116909, 910813), "index": 1},
                suspected_start=False,
                expired=lambda: False,
                authorize_loot=lambda *_: (_ for _ in ()).throw(AssertionError("must not authorize over active_start")),
                authorize_mp=lambda *_: (_ for _ in ()).throw(AssertionError("must not authorize_mp over active_start")),
            )
            before_launch, _, meta = make_loot_cycle_hooks(cycle, dummy_host, session_id="s-1")
            self.assertEqual(before_launch({}, None, {}, (116909, 915013)), "cycle_unsettled_start")
            mp_before, _ = make_cycle_hooks(cycle, dummy_host, "trial")
            self.assertEqual(mp_before({}, SimpleNamespace(facts={}), {}, (116909, 915013)), "cycle_unsettled_start")

            # Formatting cycle_unsettled_start must safety-stop (ok=False), NEVER clean-skip.
            sess = SimpleNamespace(storage=SimpleNamespace(data_root=Path(tmp)), _emit_log=lambda *_: None)
            summary = BridgeSummary(
                ok=False, status_code="cycle_withheld", terminal="cycle_withheld",
                booked_rounds=0, booked_coins=0, starts_sent=0,
                report=Report("finished", "cycle_withheld", {}, 1.0),
                facts={"phase": "cycle_unsettled_start"}, engine_dir="debug/engine", loot_meta=meta,
            )
            res_loot = format_android_loot_result(
                sess, "车辆战利品", live=True, rounds=2, started=0.0,
                summary=summary, result_cls=AndroidTaskResult,
            )
            self.assertFalse(res_loot.ok)
            self.assertEqual((res_loot.status, res_loot.stop_reason), ("safety_stopped", "cycle_unsettled_start"))
            self.assertTrue(res_loot.report.get("suspected_start"))

            res_mp = format_android_mp_result(
                sess, "trial", "多人中", live=True, started=0.0, summary=summary,
                port_error={}, cycle=cycle, pilot=None, evidence_fn=lambda *_: {}, result_cls=AndroidTaskResult,
            )
            self.assertFalse(res_mp.ok)
            self.assertEqual((res_mp.status, res_mp.stop_reason), ("safety_stopped", "cycle_unsettled_start"))
            self.assertTrue(res_mp.report.get("suspected_start"))

    def test_daily_gallery_ticket_band_and_observer_series_no_menu_pingpong(self):
        from ma9_agent.engine.common_pages import build_common_page_pack
        from ma9_agent.engine.gateway import Observer
        from ma9_agent.engine.mp_pages import build_multiplayer_page_pack
        from ma9_agent.engine.page_pack import compose_page_packs
        from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER
        from ma9_agent.mp_event_pool import Event
        from engine_kit import VirtualClock
        from test_mp_event_runtime import intro

        # 1) daily_gallery L1 ROI covers Y700 16:10 ticket bar (y=534..597) and series ROI widens rating/tabs.
        y700 = np.zeros((802, 1280, 3), dtype=np.uint8)
        g_rects = DEFAULT_ROI_PROVIDER.rois_for("daily_gallery", y700)
        self.assertTrue(any(l <= 20 and r >= 1260 and t <= 537 and b >= 567 for l, t, r, b in g_rects), g_rects)
        s_rects = DEFAULT_ROI_PROVIDER.rois_for("series", y700)
        self.assertTrue(any(l <= 56 and t <= 272 and b >= 354 for l, t, r, b in s_rects), s_rects)
        self.assertTrue(any(r >= 750 and b >= 760 for l, t, r, b in s_rects), s_rects)
        self.assertLessEqual(DEFAULT_ROI_PROVIDER.pixel_ratio("series", np.zeros((720, 1280, 3), dtype=np.uint8)), 0.32)

        # 2) Hinted concrete page 'series' degrading to covered fallback 'menu' on L1 must immediately escalate to L2.
        s_frame, s_rows = intro(Event.TRIAL, 40, True)
        s_frame = s_frame.copy()
        s_frame[:48, :58] = 255  # top-left back arrow so menu fallback matches when series title drops
        for ax, ay in ((32, 28), (42, 16), (42, 40)):
            s_frame[ay:ay + 4, ax:ax + 4] = 0
        cat = compose_page_packs(build_common_page_pack(), build_multiplayer_page_pack())
        clock = VirtualClock()
        obs = Observer(
            lambda: s_frame,
            lambda _f: list(s_rows),  # L2 full-frame sees real 'series'
            cat, clock, lambda: False,
            # L1 ROI simulates missing series title so only generic 'menu' matches on L1.
            roi=lambda _f, _roi: [{"text": "116,909+", "confidence": 0.99, "box": [700, 18, 92, 24]}],
            roi_provider=DEFAULT_ROI_PROVIDER,
        )
        obs.hint_page("series")
        seen = obs.look()
        self.assertEqual((seen.page, obs.last_roi_mode, obs.full_ocr_calls), ("series", "full", 1))


if __name__ == "__main__":
    unittest.main()
