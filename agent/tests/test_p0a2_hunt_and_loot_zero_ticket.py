"""Replay both physical hunt captures and exercise the free race's independent ticket policy."""
from dataclasses import replace
import os
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

import cv2
import numpy as np

from ma9_agent import daily_event_screen
from ma9_agent.engine import hunt_sweep as sweep
from ma9_agent.engine.chart import Fail, Go, Press, Wait
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.gateway import Effect, Verdict
from ma9_agent.engine.hunt_session import HuntSession
from ma9_agent.engine.loot_flow import LOOT_INTERRUPTS, LootRound, at_loot_hub
from ma9_agent.engine.loot_ticket_policy import picker_popup
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.viewport import action_layout, bind_capture, capture_canvas
from test_event_ticket_panel import panel, row
from test_loot_degraded_gallery import _fixture
from test_v026_w4b_loot_1606 import launch
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT.parents[1] / "v026_dual_qa_20261229/v4_mumu_9064a738/repro_samples/hunt_unstable_strip"


class HuntReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr")))
        cls.host = NS(read_line=lambda f, r, *, model="": ocr(f, r, only_rec=True, model=model),
                      read_part=ocr, ledger=NS(current=None, veto=lambda: False), observer=Mock(),
                      clock=Mock(), gateway=Mock(STALE=2), input_guard=Mock(), journal=Mock())
        cls.port = NS(host=cls.host, _vehicles=daily_event_screen.catalog(ROOT), mode_key="daily.hunt",
                      preview=True, _swipe_canvas=Mock(return_value=True))
        cls.cat = DEFAULT_REGISTRY.catalog_for(("daily.hunt",), root=ROOT, read_line=cls.host.read_line, read_part=ocr)
        cls.frames = []
        for seq, name in enumerate(("h_26.png", "hunt_end.png"), 1):
            raw = cv2.imdecode(np.fromfile(SAMPLES / name, np.uint8), cv2.IMREAD_COLOR)
            frame, _ = capture_canvas(raw)
            cls.frames.append(cls.cat.read(Observation(seq, float(seq), frame, tuple(ocr(frame)))))
        cls.title = cls.frames[0].facts["car_title"]

    def settled(self, frames):
        self.host.gateway.look.side_effect = frames
        return sweep._Sweep(self.port, self.title).settled()

    def test_physical_pair_and_simulated_return_pass(self):
        seen, view = self.settled(self.frames)
        self.assertTrue(view.left_edge)
        self.assertFalse(view.right_edge)
        self.assertEqual([(c.done, c.total) for c in view.cards if c.reward == "blueprint"],
                         [(0, 8), (0, 8), (1, 8)])
        # Simulate the missing right endpoint by scrolling only the strip and extending
        # the last pack's clipped border with the corresponding edge of its neighbour.
        obs = seen.obs
        layout = action_layout(obs.frame)
        x, y, w, h = view.cards[-1].box
        pitch = x-view.cards[-2].box[0]
        shift = view.cards[0].box[0]+round(.08*w)
        frame = bind_capture(obs.frame.copy(), layout=layout)
        band = frame[y-4:y+h+4]
        band[:, :layout.canvas_width-shift] = band[:, shift:].copy()
        end = x+w+pitch-shift
        self.assertGreater(layout.canvas_width-end, 8)
        band[:, end-12:end+8] = obs.frame[y-4:y+h+4, x+w-12:x+w+8]
        band[:, end+8:] = band[:, end+7:end+8]
        rows = []
        for r in obs.rows:
            a, b, width, height = r["box"]
            if y <= b <= y+h:
                if a < shift or r["text"] == "M9":
                    continue
                r = dict(r, box=[a-shift, b, width, height])
            rows.append(r)
        right = [self.cat.read(Observation(i, float(i), frame, tuple(rows))) for i in (3, 4)]
        back = [replace(s, obs=replace(s.obs, seq=i, at=float(i))) for i, s in enumerate(self.frames, 5)]
        self.host.gateway.look.side_effect = self.frames + right + back
        self.host.clock.monotonic.side_effect = [2., 4.]
        session = HuntSession(False, self.title)
        self.assertEqual(session.prepare(self.port), Go("hub"), self.host.journal.call_args_list)
        self.assertEqual(len(session.cards), len(view.cards)+1)
        self.assertEqual([a[0][0] > a[1][0] for a, _ in self.port._swipe_canvas.call_args_list], [True, False])

    def test_wallet_overlay_toast_wraps_and_clipped_neighbour(self):
        original = self.frames[-1].obs
        frame = original.frame
        height, width = frame.shape[:2]
        for pos, amount, cut in ((.17, "1234", 5), (.52, "123,456", 12), (.84, "12,345,678", 18)):
            with self.subTest(pos=pos):
                x, y = round(.97*width), round(pos*height)
                radius = round(height*.04)
                canvas, layout = capture_canvas(frame.copy(), safe_inset_left=round(.05*width))
                bind_capture(canvas, layout=layout, overlay=(x-radius, y-radius, x+radius, y+radius))
                lines = [r for r in original.rows if "VENCER" in r["text"] or "32.750" in r["text"]]
                caption = "".join(r["text"] for r in lines)
                rows = [r for r in original.rows if r not in lines and r["text"] != "M9"
                        and not (r["box"][0] > width*.8 and "用时" in r["text"])]
                rows = [dict(r, text=amount+"+") if r["text"].count(",") > 1 else r for r in rows]
                rows += [dict(lines[0], text=caption[:cut]), dict(lines[1], text=caption[cut:]),
                         row("M9", x, y), row("任务已完成", width//2, round(height*.96))]
                changed = self.cat.read(Observation(2, 2., canvas, tuple(rows)))
                first = self.cat.read(Observation(1, 1., canvas, original.rows))
                # Moving over the meter invalidates the first ticket reading. Wait for a new pair.
                fresh = self.cat.read(Observation(3, 3., canvas, tuple(rows)))
                seen, view = self.settled([first, changed, fresh])
                if pos > .3:
                    self.assertEqual(seen.obs.seq, 2)
                self.assertEqual(view.cards[1].target_ms, 32750)
                start, end = sweep._plan(seen, view, layout, 1)
                self.assertGreater(start[0], end[0])

    def test_icon_cannot_hide_different_progress(self):
        obs = self.frames[-1].obs
        rows = tuple(dict(r, text="V2/8") if "1/8" in r["text"] else r for r in obs.rows)
        view = sweep._read_view(self.port, self.title, replace(obs, rows=rows))
        self.assertIsNone(view.cards[2].done)


class LootTickets(unittest.TestCase):
    def test_empty_header_meter_and_independent_hub_cost(self):
        catalog = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)
        for paid in (False, True):
            frame, rows, _ = _fixture((1584, 720, 71), "hub", paid=paid)
            layout = action_layout(frame)
            rows.append(row("0/10", round(.88*layout.canvas_width), round(.15*layout.canvas_height)))
            seen = catalog.read(Observation(1, 1., frame, tuple(rows)))
            self.assertEqual(seen.page, "loot_hub")
            run = NS(memo=LootRound(NS()), clock=Mock(), purse=Mock(), streak=3, inputs=0, last_input_at=0.)
            if paid:
                self.assertEqual(at_loot_hub(run, seen).reason, "loot_ticket_not_free")
            else:
                self.assertEqual(seen.facts["ticket_cost"], 0)
                self.assertEqual(at_loot_hub(run, seen).control, "选车")

    def test_empty_meter_does_not_pay_for_or_block_a_verified_start(self):
        facts = dict(blue_tokens=4321, coins=1234567, tickets=0, insufficient_tickets=True,
                     price=None, zero_ticket_verified=True, playable=True, touchdrive=True,
                     fuel=5, tank=5, score=3200)
        start = launch(NS(facts=facts))
        self.assertEqual((start.effect, start.facts["price"]), (Effect.START_RACE, 0))
        self.assertIsInstance(launch(NS(facts=dict(facts, zero_ticket_verified=False))), Wait)
        for field in ("price", "ticket_cost"):
            for price in (1, 12, "35蓝币", "￥6", "观看广告"):
                self.assertIsInstance(launch(NS(facts={**facts, field: price})), Fail)

    def test_refill_only_dismisses_once_then_requires_fresh_detail(self):
        catalog = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)
        for left in ("35", "99", "￥6"):
            frame, rows, _ = panel(left=left, right="ad", tickets="0/10")
            seen = catalog.read(Observation(1, 1., frame, tuple(rows)))
            self.assertEqual(seen.page, "purchase")
            dismiss = LOOT_INTERRUPTS["purchase"].handle
            self.assertEqual(dismiss(None, seen), Press("X", Effect.DISMISS))
            gateway = Mock()
            gateway.press.return_value.verdict = Verdict.SENT
            fuel = Mock()
            handle = picker_popup(gateway, fuel)
            for _ in range(2):
                handle(None, seen)
            gateway.press.assert_called_once_with("X", Effect.DISMISS)
            fuel.assert_not_called()
            x, y = seen.read.controls["X"].point
            bad = replace(seen.obs, rows=tuple(rows + [row("购买", x, y)]))
            self.assertIsInstance(dismiss(None, replace(seen, obs=bad)), Wait)
            fake = replace(seen.read.controls["X"], point=(x//2, y*2))
            self.assertIsInstance(dismiss(None, replace(seen, read=replace(seen.read, controls={"X": fake}))), Wait)
