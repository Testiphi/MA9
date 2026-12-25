import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np

from test_td_race_adapter import FakeClock, FakeContext, FakeController, _render_progress_frame
import test_td_race_adapter as adapter
from ma9_agent.td_race_adapter import run_td_strategy_race
from ma9_agent.training_tape import TrainingTape, SAMPLE_BYTES, read_batch


class TrainingTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.ctx = FakeContext(FakeController())
        self.row = dict(round=1, entered=True, race_finished=True, result_confirmed=True,
                        settled=True, returned=True, status="completed", tape_id="v2-link",
                        selection={"card": {"vehicle_id": "test_id", "private": "secret"}},
                        lobby={"rating": 1050, "private": "secret"},
                        settlement_rewards={"finish_rank": 2, "race_time": "01:10.555"})

    def replay(self, trace):
        frames = [_render_progress_frame(p) for p in (2, 6, 10, 14, 18, 21, 24, None)]
        controller = FakeController(frames)
        context = FakeContext(controller, recognition_hits={7: "多人结算_成绩继续"})
        clock = FakeClock()
        result = run_td_strategy_race(
            context, adapter.TDRaceAdapterLoopTest()._sample_strategy(), tick_interval_s=0,
            monotonic=clock.monotonic, sleep=clock.sleep, training_tape=trace,
            wait_for_icons=True, smart_drive_fallback=True)
        return result.to_dict(), controller.events, controller.frame_idx, clock.sleeps

    def save(self, trace):
        return trace.save(self.ctx, self.base, "session", "mp_trial", self.row)

    def test_control_equivalence_and_round_trip(self):
        trace = TrainingTape(None)
        baseline = self.replay(None)
        self.assertEqual(self.replay(trace), baseline)
        self.assertEqual(len(trace.rows), 7)
        self.assertEqual(list(self.base.iterdir()), [])
        self.assertTrue(any(r["drift_after"] for r in trace.rows))
        self.assertFalse(trace.rows[0]["drift_before"])
        self.assertNotEqual(trace.rows[0]["touches"], trace.rows[-1]["touches"])
        old = self.base / "mp_tapes.jsonl"
        old.write_bytes(b"old")
        first = self.base / self.save(trace)
        before = next(read_batch(first))
        self.row["returned"] = False
        second = self.base / self.save(trace)
        self.assertEqual(first, second)
        one, two = read_batch(first)
        self.assertEqual(one, before)
        self.assertEqual(old.read_bytes(), b"old")
        with ZipFile(first) as z:
            self.assertIsNone(z.testzip())
            self.assertNotIn(b"secret", z.read(one["member"]))
            self.assertTrue(all(n.endswith(".json") for n in z.namelist()))
            meta = one["meta"]
            self.assertTrue(meta["complete"])
            self.assertTrue(meta["program"]["recognizer"])
            self.assertTrue(meta["program"]["version"])
            self.assertTrue(meta["program"]["driver_sha256_16"])
            self.assertEqual(meta["revision"], 1)
            self.assertTrue(one["inputs"])
            self.assertEqual(meta["car"]["vehicle_id"], "test_id")
            self.assertEqual(meta["tape_id"], "v2-link")
            ticks = one["ticks"]
            self.assertEqual(len(ticks), 7)
            self.assertEqual(ticks[0]["ms"], 0)
            self.assertEqual(ticks[0]["raw"]["raw_progress"], 2)
            self.assertIn("route_cmd", ticks[0]["command"])
        self.assertFalse(two["meta"]["complete"])

    def test_pixels_detached_limited_and_timed(self):
        tape = TrainingTape(None)
        frame = np.zeros((720, 1280, 3), np.uint8)
        frame[:, :, :] = 172
        reading = SimpleNamespace(hud_liveness=SimpleNamespace(alive=True),
            progress_result=SimpleNamespace(raw_progress=42), accepted_progress=42,
            progress_accepted_now=True, progress_for_controller=42, hud_snapshot=None,
            icons=[], minimap=None, nitro=SimpleNamespace(debug_info={}))
        with patch("ma9_agent.training_tape.MAX_TICKS", 4), patch("ma9_agent.training_tape.MAX_SAMPLES", 2):
            for i, ms in enumerate((0, 249, 250, 500, 750)):
                tape.record(i, ms, reading, None, False, False, {}, frame, 1, 2, 3, False)
        frame.fill(0)
        self.assertEqual(tape.samples, [bytes([172])*SAMPLE_BYTES]*2)
        self.assertEqual([r["sample"] for r in tape.rows], [0, None, 1, None])
        self.assertEqual(tape.dropped, 1)
        self.assertFalse(tape.metadata("s", "classic_mp", self.row)["complete"])

    def test_disk_stop_and_failed_serialization_never_publish_partial_archive(self):
        trace = TrainingTape(None)
        self.replay(trace)
        with patch("ma9_agent.training_tape.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            self.assertEqual(self.save(trace), "low_disk_space")
        with patch("ma9_agent.training_tape.stopping", side_effect=[False, False, True]):
            self.assertEqual(self.save(trace), "stopped")
        trace.strategy = object()
        with self.assertRaises(TypeError):
            self.save(trace)
        self.assertFalse(any(p.is_file() for p in self.base.rglob("*")))

    def test_optional_sensor_failure_is_nonfatal(self):
        tape = TrainingTape(None)
        tape.record(1, 0, None, None, False, False, {}, None, 1, 2, 3, False)
        self.assertTrue(self.save(tape).startswith("collector_error:"))
        self.assertEqual(self.replay(tape), self.replay(None))

    def test_mp_integration_unconfirmed_return_is_not_a_positive_label(self):
        from ma9_agent.engine.cycle_bridge import bridged_batch_report

        tape = TrainingTape(None)
        self.replay(tape)
        summary = SimpleNamespace(
            ok=False,
            status_code="settlement_timeout",
            terminal="fault",
            booked_rounds=0,
            booked_coins=0,
            starts_sent=1,
            facts={"title": "世界系列赛", "league": "青铜"},
        )
        report = bridged_batch_report(summary, max_rounds=1)
        row = dict(
            report["rounds"][0],
            tape_id="v2-unconfirmed",
            selection={"card": {"vehicle_id": "test_id"}},
        )
        self.assertEqual(report["status"], "settlement_timeout")
        archive = self.base / tape.save(self.ctx, self.base, "session", "classic_mp", row)
        for race in read_batch(archive):
            meta = race["meta"]
            self.assertFalse(meta["complete"])
            self.assertFalse(meta["confirmed"])
            self.assertEqual(meta["tape_id"], row["tape_id"])
            self.assertEqual(meta["car"]["vehicle_id"], "test_id")
            self.assertEqual(meta["rows"], 7)

    @patch("ma9_agent.training_tape.BATCH_SIZE", 1)
    def test_quota_oldest_first_only_owned_v3(self):
        import os
        tape = TrainingTape(None)
        self.replay(tape)
        first = self.base / self.save(tape)
        os.utime(first, (100, 100))
        old = first.with_name("original.zip")
        old.write_bytes(b"legacy")
        second = self.base / self.save(tape)
        with patch("ma9_agent.training_tape.QUOTA", second.stat().st_size * 2 + 100):
            third = self.base / self.save(tape)
        self.assertFalse(first.exists())
        self.assertTrue(second.exists() and third.exists())
        self.assertEqual(old.read_bytes(), b"legacy")
        with patch("ma9_agent.training_tape.QUOTA", 1):
            self.assertEqual(self.save(tape), "quota")
        self.assertTrue(second.exists() and third.exists())

    def test_digits_and_sparse_pixels(self):
        from ma9_agent.training_hud import decode, _GLYPHS
        frame = np.zeros((720, 1280, 3), np.uint8)
        def draw(text, left, top, scale, channel):
            for digit in text:
                block = _GLYPHS[int(digit)].repeat(scale, 0).repeat(scale, 1)
                height = 56 if scale == 2 else 20 if channel == 2 else 24
                import cv2
                frame[top:top+height, left:left+16*scale, channel] = cv2.resize(255*block, (16*scale, height))
                left += 20*scale
        draw("262", 1120, 24, 2, 1)
        draw("0120265", 1099, 102, 1, 1)
        draw("2", 195, 21, 1, 2)
        from ma9_agent.training_tape import REGIONS
        pixels = b"".join(frame[y:y+h:d, x:x+w:d, 2 if k == "position_progress" else 1].tobytes()
                          for k, (x, y, w, h, d) in REGIONS.items())
        self.assertTrue(all(v is None for v in decode(bytes(SAMPLE_BYTES)).values()))
        tape = TrainingTape(None)
        tape.keep_images = True
        tape.rows = [dict(ms=i*300, tick=i, sample=i, accepted=i, accepted_now=True) for i in range(9)]
        tape.samples = [pixels]*9
        path = self.base / self.save(tape)
        race = next(read_batch(path))
        with ZipFile(path) as archive:
            self.assertEqual(len(archive.read(race["member"][:-5]+".bin")), 2*SAMPLE_BYTES)
            points = race["metrics"]["points"]
            self.assertEqual(len(points), 9)
            self.assertEqual(points[0]["game_ms"], 80265)
            self.assertEqual(points[0]["position"], 2)
            self.assertEqual(points[0]["kmh"], 262)
            for key in ("kmh_q", "position_q", "game_ms_q"):
                self.assertTrue(0 < points[0][key] <= 100)

    def test_splits(self):
        from ma9_agent.training_hud import summarize
        points = [dict(ms=t, game_ms=t, progress=p, kmh=250) for t,p in
                  [(9000,9), (10000,11), (20000,19), (21000,21), (30000,32)]]
        result = summarize(points)
        self.assertEqual(result["splits"], [[0,10,9500], [10,20,11000]])
        self.assertEqual(len(result["speed_curve"]), 5)

    def test_batch_rotation_and_lossless_rows(self):
        tape = TrainingTape({"策略": [None, 0, "blue"]})
        tape.rows = [dict(tick=i, sample=None, icons=[{"x": 0.999}] if i else [],
                          nested={"a": i, "b": {}} if i else None) for i in range(4)]
        with patch("ma9_agent.training_tape.BATCH_SIZE", 2):
            paths = [self.base / self.save(tape) for _ in range(5)]
        self.assertEqual(len(set(paths)), 3)
        races = [r for p in set(paths) for r in read_batch(p)]
        self.assertEqual(len(races), 5)
        for race in races:
            self.assertEqual(race["ticks"], tape.rows)
            self.assertEqual(race["strategy"], tape.strategy)
        with patch.dict("os.environ", MA9_TRAINING_IMAGES="1"):
            self.assertTrue(TrainingTape(None).keep_images)

    def test_append_failure_leaves_previous_readable(self):
        tape = TrainingTape(None)
        self.replay(tape)
        first = self.base / self.save(tape)
        before = first.read_bytes()
        with patch("ma9_agent.training_tape.os.replace", side_effect=OSError):
            with self.assertRaises(OSError):
                self.save(tape)
        self.assertEqual(first.read_bytes(), before)
        self.assertEqual(len(list(read_batch(first))), 1)

    def test_sharing_violation_starts_new_batch_for_new_race_only(self):
        tape = TrainingTape(None)
        self.replay(tape)
        first = self.base / self.save(tape)
        before = first.read_bytes()
        failure = PermissionError("reader holds file")
        failure.winerror = 5
        with patch("ma9_agent.training_tape.os.replace", side_effect=failure):
            second = self.base / self.save(tape)
        self.assertNotEqual(first,second)
        self.assertEqual(first.read_bytes(),before)
        self.assertEqual(len(list(read_batch(first))),1)
        self.assertEqual(len(list(read_batch(second))),1)
        self.assertNotEqual(next(read_batch(first))["member"],next(read_batch(second))["member"])

    def test_submission_clock_and_contacts(self):
        from ma9_agent.td_race_adapter import MaaTDTouchActuator, TDControlCommand
        tape = TrainingTape(None)
        tape.origin_ns = 1000000
        tape.tick = 3
        act = MaaTDTouchActuator(FakeController(), sleep=lambda _: None)
        act.trace_inputs(tape)
        with patch("ma9_agent.training_tape.time.perf_counter_ns",
                   side_effect=[2000000, 71000000, 74000000, 155000000]):
            act.apply(TDControlCommand(drift_cmd="double_tap_360", nitro_cmd="double_tap"))
        events = tape._inputs(None)
        self.assertEqual(events[0], [3, "click", 1, 1000, None])
        self.assertEqual([e[-1] for e in events], [None, 69000, None, 81000])
        self.assertEqual(tape.input_config["double_gap_us"], 60000)
        self.assertEqual(tape.input_config["backend"], "post")

    def test_move_submissions(self):
        from ma9_agent.td_race_adapter import MaaTDTouchActuator, TDControlCommand
        controller = FakeController()
        controller.post_touch_move = controller.post_touch_down
        act = MaaTDTouchActuator(controller, context=FakeContext(controller),
                                 sleep=lambda _: None, swipe_duration_ms=32)
        tape = TrainingTape(None)
        act.trace_inputs(tape)
        act.apply(TDControlCommand(route_cmd="swipe_left"))
        self.assertEqual(tape.input_config["backend"], "touch_move")
        self.assertEqual([e[1] for e in tape.events], ["down", "move", "move", "up"])

    def test_legacy_v3_and_bad_clock(self):
        from ma9_agent.training_hud import summarize
        old = self.base / "old.zip"
        with ZipFile(old, "w") as z:
            z.writestr("old.json", json.dumps(dict(meta={"version":3}, ticks=[], metrics=[], splits=[])))
        self.assertEqual(next(read_batch(old))["inputs"], [])
        points = [dict(ms=i, game_ms=100, kmh=200, progress=1, game_ms_q=80) for i in range(2)]
        summarize(points)
        self.assertIsNone(points[1]["game_ms_q"])
