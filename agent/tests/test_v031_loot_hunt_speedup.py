"""Offline timing, input safety and overlap checks for the solo fast paths."""
from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ma9_agent.engine import hunt_sweep as sweep
from ma9_agent.engine.car_picker import CarPicker, EventColumnMemory, LootCarPolicy
from ma9_agent.engine.chart import Go, Wait
from ma9_agent.engine.evidence import Control, PageRead, Risk, RiskReport
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.hunt_objectives import HuntObjective, HuntView
from ma9_agent.engine.loot_flow import LOOT_STATES
from ma9_agent.td_race_adapter import run_td_strategy_race
from ma9_agent.viewport import capture_canvas
from test_car_picker_column_memory import _cand, _garage_sighting
from test_td_race_adapter import FakeContext, FakeController, TDHudReader, _render_progress_frame


class SoloTiming(unittest.TestCase):
    def test_only_clean_hub_can_transition_without_input(self):
        state = LOOT_STATES["approach"]
        self.assertEqual((state.frames, state.probe_pages), (1, ("loot_hub", "daily_gallery", "loot_garage", "receipt", "reveal", "home")))
        self.assertNotIn(Effect.START_RACE, state.effects)
        self.assertEqual(LOOT_STATES["launch"].frames, 2)
        run = NS(streak=1, launched=False, permit=None)
        hub = replace(_garage_sighting(1, "loot_hub"),
                      read=PageRead(facts=dict(ticket_cost=0, ready=True), controls={"选车": Mock()}))
        handle = state.on["loot_hub"]
        self.assertEqual(handle(run, hub), Go("hub"))
        for facts in (dict(ticket_cost=1), dict(ticket_cost=False), dict(price=99), dict(reward_tabs=True),
                      dict(cost_unconfirmed=True), dict(ticket_cost=None)):
            self.assertIsInstance(handle(run, replace(hub, read=replace(hub.read, facts=dict(hub.facts, **facts)))), Wait)
        for bad in (replace(hub, raw=RiskReport(Risk.OFFER)), replace(hub, spec=replace(hub.spec, modal=True)),
                    replace(hub, obs=replace(hub.obs, ocr_reused=True)), replace(hub, read=replace(hub.read, provisional=True))):
            self.assertIsInstance(handle(run, bad), Wait)
        for page, handler in state.on.items():
            if page != "loot_hub":
                self.assertIsInstance(handler(run, replace(hub, page=page)), Wait)
        run.launched = True
        self.assertIsInstance(handle(run, hub), Wait)

    def test_bookmark_requires_a_fresh_matching_card(self):
        seen = _garage_sighting(1, "loot_garage")
        target = _cand("ktm", "KTM", 450, score=1738)
        for changed, moving in ((False, False), (True, False), (True, True)):
            gw, clock, reader, scroll, tap = Mock(), Mock(), Mock(), Mock(), Mock()
            scroll.garage_pages = {seen.page}
            gw.observer.glance.return_value = replace(seen.obs, seq=2, at=1.1, frame=seen.obs.frame + int(moving))
            gw.look.return_value = seen
            reader.read_visible.side_effect = [(target,), (replace(target, fuel=0) if changed else target,)]
            memory = EventColumnMemory()
            memory.remember("loot", target, 0)
            picker = CarPicker(gw, clock, reader, scroll, LootCarPolicy(priority_ids=()), tap_fn=tap,
                               column_memory=memory, event_key="loot")
            with patch.object(picker, "_confirm_detail_landing") as landing:
                picker._try_column_memory(None, seen)
            self.assertEqual(reader.read_visible.call_args.kwargs["recheck"], target)
            self.assertEqual((tap.call_count, landing.call_count), (int(not changed),)*2)
            self.assertEqual(clock.sleep.call_args_list, [call(.18)] if moving else [])
            self.assertEqual(gw.look.call_count, int(moving))

    def test_detail_waits_and_purchase_veto(self):
        gw, clock = Mock(), Mock()
        danger = _garage_sighting(2, "purchase")
        gw.look.side_effect = [replace(danger, page=None), replace(danger, spec=replace(danger.spec, hazard=True))]
        picker = CarPicker(gw, clock, Mock(), Mock(), LootCarPolicy(), tap_fn=Mock())
        result = picker._confirm_detail_landing(Mock(), Mock())
        self.assertEqual(clock.sleep.call_args_list, [call(.28), call(.18)])
        self.assertEqual(result.reason, "detail_hazard:purchase")

    def test_finish_probes_require_identical_receipts_and_progress_is_read_only(self):
        blank = _render_progress_frame(None)
        base = TDHudReader().read_frame(blank, 0, bgr=True)
        for end in (97, 98, 100):
            ctrl = FakeController([blank])
            ctx, reader = FakeContext(ctrl), Mock()
            pulses, probes = [], []
            ctx.race_recorder_action = lambda *args: pulses.append((ctrl.frame_idx, args))
            progress = [1, 2, 3, 3, end, end]
            reader.read_frame.side_effect = [
                replace(base, accepted_progress=p, progress_accepted_now=True, progress_for_controller=p)
                for p in progress] + [base]*32
            def probe(_):
                probes.append(ctrl.frame_idx-len(progress))
                return (None, "receipt:a", "receipt:b", "receipt:b")[len(probes)-1]

            summary = run_td_strategy_race(ctx, hud_reader=reader, tick_interval_s=0, verify_settlement=True,
                                           on_hud_gap=probe, monotonic=lambda: ctrl.frame_idx/8, max_duration_s=4)
            self.assertEqual(summary.status, "finished_race")
            self.assertEqual(probes, [2, 4, 6, 8] if end >= 98 else [4, 13, 15, 17])
            self.assertEqual(pulses, [])  # Progress alone is not a recorded action.
            self.assertGreaterEqual(reader.read_frame.call_count, len(progress))
            self.assertFalse(summary.control_events or ctrl.events)

    def test_wide_clear_strip_and_single_card_fallback(self):
        for width in (1280, 1600):
            frame, layout = capture_canvas(np.zeros((720, width, 3), np.uint8), safe_inset_left=width//16)
            seen = _garage_sighting(1, "daily_hunt_hub", frame=frame)
            w = layout.canvas_height // 3
            xs = [layout.canvas_width//2 - w//2 + i*(w+w//10) for i in (-1, 0, 1)]
            cards = tuple(HuntObjective("finish", reward="blueprint", cx=x+w//2, box=(x, w, w, w+w//5)) for x in xs)
            view = HuntView("car", cards, False, False)
            single = replace(view, cards=cards[1:2])
            for direction in (1, -1):
                start, end = sweep._plan(seen, view, layout, direction)
                self.assertEqual((start[0]-end[0])*direction, int(1.6*w))
                anchor = cards[-1] if direction == 1 else cards[0]
                self.assertTrue(sweep._still_visible(anchor, end[0]-start[0], layout))
                locked = replace(view, cards=tuple(replace(c, locked=i == 1) for i, c in enumerate(cards)))
                for small in (single, locked):
                    a, b = sweep._plan(seen, small, layout, direction)
                    self.assertAlmostEqual(abs(a[0]-b[0]), .78*w, delta=1)
            # A bright button between cards vetoes wide drags even if both endpoints are dark.
            for x in xs[1:]:
                frame[:, x-w//10:x] = 255
            a, b = sweep._plan(seen, view, layout, 1)
            self.assertLess(abs(a[0]-b[0]), w)
            frame.fill(255)
            with self.assertRaisesRegex(sweep._Incomplete, "obstructed_lane"):
                sweep._plan(seen, view, layout, 1)

    def test_ultrawide_right_edge_sweeps_back_inside_scroll_view(self):
        frame, layout = capture_canvas(np.zeros((720, 1570, 3), np.uint8))
        seen = _garage_sighting(1, "daily_hunt_hub", frame=frame)
        boxes = ((8, 257, 269, 316), (298, 257, 270, 315), (590, 257, 269, 315),
                 (880, 257, 271, 316), (1236, 257, 271, 316))
        rewards = ("pack", "pack", "pack", "blueprint", "key")
        cards = tuple(HuntObjective("finish", reward=reward, cx=box[0]+box[2]//2, box=box, locked=reward == "key")
                      for box, reward in zip(boxes, rewards))
        view = HuntView("car", cards, False, True)
        start, end = sweep._plan(seen, view, layout, -1)
        self.assertGreaterEqual(start[0], 120)
        self.assertTrue(590 < start[0] < 859 and 880 < end[0] < 1151)
        self.assertEqual((start[1], end[1]), (558, 558))
        # The completed blueprint in second.png is bright. Use the next central pair.
        frame[257:573, 880:1151] = 255
        start, end = sweep._plan(seen, view, layout, -1)
        self.assertTrue(298 < start[0] < 568 and 590 < end[0] < 859)
        start, end = sweep._plan(seen, replace(view, cards=cards[:2]), layout, -1)
        self.assertTrue(298 < start[0] < end[0] < 568)
        with self.assertRaisesRegex(sweep._Incomplete, "obstructed_lane"):
            sweep._plan(seen, replace(view, cards=cards[:1]), layout, -1)
        # Both single and paired packs must refuse the otherwise clear upper lane.
        frame[550:566] = 255
        for subset in (cards[1:2], cards[1:3]):
            with self.assertRaisesRegex(sweep._Incomplete, "obstructed_lane"):
                sweep._plan(seen, replace(view, cards=subset), layout, -1)

    def test_hud_edges_include_drag_padding_in_both_directions(self):
        frame, layout = capture_canvas(np.zeros((720, 1570, 3), np.uint8))
        seen = _garage_sighting(1, "daily_hunt_hub", frame=frame)
        controls = {"返回": Control("返回", (86, 36)), "主页": Control("主页", (1484, 36))}
        hud = replace(seen, read=replace(seen.read, controls=controls))
        for x, direction in ((122, -1), (1178, 1)):
            card = HuntObjective("finish", reward="blueprint", cx=x+135, box=(x, 257, 270, 316))
            view = HuntView("car", (card,), False, True)
            sweep._plan(seen, view, layout, direction)
            with self.assertRaisesRegex(sweep._Incomplete, "obstructed_lane"):
                sweep._plan(hud, view, layout, direction)

    def test_drag_keeps_ledger_and_overlap_guards(self):
        frame, layout = capture_canvas(np.zeros((720, 1280, 3), np.uint8))
        seen = _garage_sighting(1, "daily_hunt_hub", frame=frame)
        port = Mock()
        host = port.host
        host.clock.monotonic.return_value = seen.obs.at
        host.gateway.STALE = 2
        host.ledger.current = None
        host.ledger.veto.side_effect = [True, False]
        task = sweep._Sweep(port, "car", layout)
        points = ((500, 400), (310, 400))
        with self.assertRaisesRegex(sweep._Incomplete, "stale_input"):
            task.drag(seen, None, 1, planner=Mock(return_value=points))
        port._swipe_canvas.assert_not_called()
        with patch.object(task, "settled"):
            task.drag(seen, None, 1, planner=Mock(return_value=points))
        port._swipe_canvas.assert_called_once_with(*points, 380)
        host.clock.sleep.assert_called_once_with(.30)
        card = HuntObjective("finish", locked=True, cx=500)
        view = HuntView("car", (card,), True, False)
        with self.assertRaisesRegex(sweep._Incomplete, "uncertain_overlap"):
            sweep._overlap(view, replace(view, left_edge=False), 1, layout)
