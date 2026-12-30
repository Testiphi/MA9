"""Offline, no ADB. Exercise the guarded series path and projected control pixels."""
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ma9_agent import gauntlet_bo5, mp_hub, mp_interruptions, mp_promotion_cards, mp_result_screen
from ma9_agent.duel_attack_lineup import AttackSlotRunner, LineupBlocked
from ma9_agent.engine.chart import Wait
from ma9_agent.engine.evidence import Control, Observation, PageRead, Sighting
from ma9_agent.engine.mp_flow import Choice
from ma9_agent.engine.start_button_readiness import stable_start
from ma9_agent.gauntlet_ranked_defense import _matching_ticket
from ma9_agent.mp_event_pool import Event
from ma9_agent.mp_event_runtime import EventSession
from ma9_agent.season_reward import season_claim
from ma9_agent.viewport import bind_capture, capture_canvas, full_frame_roi, snapshot_canvas
from tools import codex_gate, prepare_android_bundle as bundle
from engine_kit import Rig, car, spec
from test_engine_series import Table
from test_gauntlet_ranked_defense import overview
import test_mp_reliability
from test_season_reward import page


@pytest.fixture(params=[(1280, 720), (1600, 720), (1680, 720), (1280, 800), (1280, 802), (735, 720)])
def canvas(request):
    w, h = request.param
    return capture_canvas(np.zeros((h, w, 3), np.uint8))[0]


def shift(row, dx, dy):
    x, y, w, h = row["box"]
    return dict(row, box=[x+dx, y+dy, w, h])


def test_mp_center_and_bottom(canvas):
    h, w = canvas.shape[:2]
    dx, dy = (w-1280)//2, (h-720)//2
    notice, words = test_mp_reliability.Reliability.queue_notice(h)
    canvas[:, dx:dx+1280] = notice
    rows = [shift(r, dx, 0) for r in words]
    assert mp_interruptions.empty_queue_notice(canvas, rows, settled=True)
    assert not mp_interruptions.empty_queue_notice(canvas, rows+[dict(rows[0], text="购买")])
    canvas[:] = 0
    canvas[-90:-35, 690+dx:810+dx] = (210, 249, 255)
    canvas[-118:-109, 694+dx:835+dx] = (77, 25, 249)
    canvas[501+dy:553+dy, 797+dx:1053+dx] = (119, 25, 110)
    canvas[506+dy:548+dy, 808+dx:1042+dx] = (8, 217, 255)
    assert mp_hub._hub_sweep(canvas) is True
    marks = [(x+dx, 504+dy, x+dx, 517+dy, "40") for x in (357, 640)]
    read = lambda _, roi: [dict(text="40", confidence=.99, box=roi)]
    assert mp_promotion_cards.review_amounts(canvas, marks, read) is not None


def test_reward_and_loss(canvas):
    h, w = canvas.shape[:2]
    dx, dy = (w-1280)//2, (h-720)//2
    image, words = page()
    canvas[dy+64:dy+640, dx:dx+1280] = image[64:640]
    canvas[:64, -1280:] = image[:64]
    rows = [shift(r, w-1280, 0) if r["box"][1] < 64 else shift(r, dx, dy) for r in words]
    assert season_claim(canvas, rows)[0] == (639+dx, 524+dy)
    canvas[:] = 0
    canvas[-110:-40, -370:-100] = (20, 245, 190)
    canvas[-147:-128, 335:351, 2] = mp_result_screen._LOSS_MASKS[0] * 185
    rows = [dict(text=t, confidence=.99, box=[x, h-y, width, 32]) for t, x, y, width in (
        ("你的排名", 42, 154, 120), ("评级分：1,611￥35", 172, 154, 217),
        ("你的用时", 280, 105, 92), ("01:16.332", 281, 79, 160), ("继续", w-248, 89, 57))]
    assert mp_result_screen._verified_loss_result(canvas, rows, 1646)[1:] == (1611, 35)
    assert not mp_result_screen._verified_loss_result(canvas, rows+[dict(rows[0], text="￥6")], 1646)


def test_gauntlet(canvas):
    h, w = canvas.shape[:2]
    ticket = overview().frame
    canvas[:140, -1280:], canvas[-90:, -1280:] = ticket[:140], ticket[-90:]
    assert _matching_ticket(canvas)
    canvas[:] = 0
    for x in (w//2-144, w//2-71):
        tile = canvas[-86:-45, x-20:x+21]
        cv2.fillConvexPoly(tile, np.array([[0,20],[20,0],[40,20],[20,40]]), (0,250,190))
        cv2.line(tile, (20,10), (20,31), 0, 2)
        cv2.polylines(tile, [np.array([[11,19],[20,10],[29,19]])], False, 0, 2)
    assert gauntlet_bo5.winning_prefix(canvas, 2)
    assert not gauntlet_bo5.winning_prefix(canvas, 3)
    ocr = Mock(return_value=[dict(text="0/5", confidence=.99, box=[w-380, 90, 50, 22])])
    runner = AttackSlotRunner(None, catalog=[], owned=set(), scan_fn=None, capture_fn=lambda _: canvas,
                              ocr_fn=ocr, sleep=lambda _: None, max_pages=1, evidence_dir=None)
    with pytest.raises(LineupBlocked, match="no_tickets"):
        runner.capture()
    ocr.assert_called_once_with(None, canvas, full_frame_roi(canvas))


def test_gate_probes_target_and_uses_repo_models(tmp_path):
    models = tmp_path/"assets/resource/model/ocr"
    models.mkdir(parents=True)
    with patch.object(codex_gate.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=b"OK")) as run:
        codex_gate.replay(tmp_path, "python -m pytest")
    probe, replay = run.call_args_list
    assert probe.args[0][0] == "python" and "import onnxruntime" in probe.args[0][-1]
    assert replay.kwargs["env"]["MA9_OCR_MODELS"] == str(models)


def test_android_prunes_stale_desktop_tests(tmp_path):
    src, dst = tmp_path/"agent/ma9_agent", tmp_path/"main"
    src.mkdir(parents=True)
    old = dst/"python/ma9_agent"
    old.mkdir(parents=True)
    (src/"runtime.py").touch()
    for name in ("duel_slot_test.py", "duel_lineup_maps_test.py", "vehicle_location_test.py",
                 "duel_slot_verify.py", "duel_zone_session.py"):
        (src/name).touch()
        (old/name).touch()
    with patch.multiple(bundle, REQUIRED_OCR_FILES=(), PHASE2_DATA_FILES=()), patch.object(
            bundle.runpy, "run_path", side_effect=[
                dict(ENGLISH_OCR_PINS={}, verified_ocr_models=lambda _: {}),
                dict(compile_rules=lambda _: dict(nodes=[], images=[]), FILENAME="rules.json"),
                dict(contents=lambda _: {})]):
        assert bundle.stage_android_bundle(tmp_path, dst, full_data=True)["python_modules"] == 1
    assert list(old.iterdir()) == [old/"runtime.py"]


def test_no_symbolic_launch():
    handler = Mock()
    memo = SimpleNamespace(preview=True, selection=object())
    run = SimpleNamespace(permit=None, launched=False, memo=memo)
    for frame in (None, SimpleNamespace(page="detail"), np.zeros((720, 1280, 3), np.uint8)):
        read = PageRead(facts=dict(playable=True, start_lit=True, price=0), controls={"发车": Control("开始",(1110,650))})
        assert isinstance(stable_start(handler)(run, Sighting(Observation(1, 0., frame), "detail", read)), Wait)
    handler.assert_not_called()


def test_snapshot_invalidated_by_mutation_or_overlay(canvas):
    saved = snapshot_canvas(canvas)
    assert EventSession._identical(saved, canvas)
    canvas[1, 1] = 1
    assert not EventSession._identical(saved, canvas)
    canvas[1, 1] = 0
    bind_capture(canvas, overlay=(10, 20, 40, 50))
    assert not EventSession._identical(saved, canvas)


class Weekend(TestCase):
    def test_scripted_preview_requires_two_real_lit_frames(self):
        page = car((1000, 2000), buttons=("开始#发车",))
        rig = Rig([spec("detail")], lambda: page)
        self.addCleanup(rig.close)
        run = SimpleNamespace(permit=None, launched=False, arrived=0, entered=0,
                              memo=SimpleNamespace(preview=True, selection=SimpleNamespace(car="test")))
        probe = stable_start(lambda *_: "ready")
        self.assertIsInstance(probe(run, rig.gateway.look()), Wait)
        rig.clock.sleep(.2)
        self.assertEqual(probe(run, rig.gateway.look()), "ready")

    def test_weekend_still_books_once_through_gateway(self):
        from ma9_agent.engine.ledger import BOOKED
        table = Table(self, Event.WEEKEND)
        with patch.object(table.host.gateway, "press", wraps=table.host.gateway.press) as press:
            outcome = table.run()
        self.assertEqual((outcome.kind, outcome.result), ("finished", "round"), table.events[-6:])
        self.assertTrue(any(c.args and c.args[0] == "发车" for c in press.call_args_list))
        self.assertEqual(table.phases, [BOOKED])
        self.assertEqual([p for p, _ in table.taps].count("detail"), 1)

    def test_new_offer_invalidates_detail(self):
        table = Table(self, Event.WEEKEND)
        host = table.host
        read = host.read_area
        def changed(ctx, image, roi):
            result = read(ctx, image, roi)
            if table.page == "detail" and roi == full_frame_roi(image):
                frame, rows = table.boards["detail"]
                frame[321, 324] = (255, 0, 0)
                rows.append(dict(text="购买", confidence=.99, box=[300, 320, 60, 20]))
            return result
        with patch.object(host, "read_area", changed):
            self.assertNotEqual(table.port.choose("").choice, Choice.READY)
        self.assertFalse(host.ledger.entries)
        self.assertNotIn("detail", [p for p, _ in table.taps])


    def test_selection_reuses_rows_without_launching(self):
        table = Table(self, Event.WEEKEND)
        host = table.host
        reads = []
        original = host.read_area
        def count(ctx, frame, roi):
            if roi == full_frame_roi(frame):
                reads.append(table.page)
            return original(ctx, frame, roi)
        with patch.object(host, "read_area", count), patch.object(host, "identify", wraps=host.identify) as fallback:
            result = table.port.choose("")
        self.assertEqual(result.choice, Choice.READY, result)
        self.assertEqual(reads, ["intro", "intro", "list", "list", "detail"])
        fallback.assert_not_called()
        self.assertLess(table.clock.monotonic(), 5.)
        self.assertEqual([name for name, _ in table.taps], ["intro", "list"])
        self.assertFalse(host.ledger.entries)
