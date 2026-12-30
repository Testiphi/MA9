"""Offline BO5 receipt, personal telemetry and advisory recommendation tests."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from ma9_agent.engine import gauntlet_telemetry as tm
from ma9_agent.gauntlet_drive_resume import record_result
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.gauntlet_lineup_plan import preview_attack_lineup
from ma9_agent.gauntlet_mobile_ranked import MobileRankedRun


TRACK = "上海/外滩"
CARS = [dict(id="fast", rating=4900), dict(id="safe", rating=4300)]


def run(car, ms, **fields):
    return dict(track_id=TRACK, vehicle_id=car, race_time_ms=ms, **fields)


def history():
    return ([run("fast", t) for t in (28000, 28500, 29000, 60000)]
            + [run("fast", None, status=status) for status in ("dnf", "timeout", "wreck")]
            + [run("safe", t, won=False) for t in (30000, 31000, 32000, 33000)])


class RecommendationTests(TestCase):
    def test_personal_consistency_over_peak(self):
        stable, fast = tm.recommend_gauntlet_cars(("上海", "外滩"), CARS, history())
        self.assertEqual(stable["vehicle_id"], "safe")
        self.assertEqual((stable["median_ms"], stable["p75_ms"]), (31500, 32250))
        self.assertEqual(stable["consistency_rate"], 1)
        self.assertEqual((fast["median_ms"], fast["wreck_rate"], fast["consistency_rate"]),
                         (28500, 4/7, 3/7))
        self.assertIn("翻车率", fast["reason"])
        self.assertIn("P75", stable["reason"])

    def test_cold_sparse_unrelated_and_clean_speed(self):
        for rows in ([], history()[:2], [dict(r, track_id="其他/外滩") for r in history()]):
            first = tm.recommend_gauntlet_cars(TRACK, reversed(CARS), rows)[0]
            self.assertEqual(first["vehicle_id"], "fast")
            self.assertIn("样本不足", first["reason"])
        rows = [run("safe", 23000), run("fast", 34000)] * 8
        self.assertEqual(tm.recommend_gauntlet_cars(TRACK, CARS, rows)[0]["vehicle_id"], "safe")
        self.assertEqual(tm.recommend_gauntlet_cars(TRACK, [], rows), [])

    def test_optional_preview_is_advisory_and_only_available_cars(self):
        tracks = [TRACK.split("/")] + [["上海", str(i)] for i in range(4)]
        obs = NS(attack_snapshot=dict(tracks=tracks, round_used_cars=["used"]), selected_zone="五区")
        ids = ["fast", "a", "b", "c", "d", "safe", "used", "not_owned"]
        catalog = [{"id": k, "class": "A", "score": 4400} for k in ids]
        slots = [dict(slot=i, vehicle_id=k, track=dict(big=t[0], small=t[1]))
                 for i, (k, t) in enumerate(zip(ids, tracks), 1)]
        planner = Mock()
        planner.plan_td_auto_first.return_value = {"plans": [{"slots": slots}]}
        args = dict(planner=planner, vehicle_catalog=catalog, owned_ids=set(ids)-{"not_owned"})
        default = preview_attack_lineup(obs, **args)
        store = Mock()
        store.read.return_value = history()
        preview = preview_attack_lineup(obs, **args, telemetry_store=store)
        self.assertIsNone(preview["failed_reason"])
        self.assertEqual([r["vehicle_id"] for r in preview["targets"]], ids[:5])
        first = preview["targets"][0]
        self.assertEqual([r["vehicle_id"] for r in first["recommendations"]], ["safe", "fast"])
        self.assertIn("出分率", first["recommendation_summary"])
        self.assertNotIn("recommendations", default["targets"][0])
        store.read.side_effect = PermissionError()
        self.assertEqual(preview_attack_lineup(obs, **args, telemetry_store=store), default)


class TelemetryTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(tm._jobs.join)
        self.root = Path(directory.name)
        self.store = tm.GauntletTelemetryStore(self.root / "data/runs.jsonl", max_records=4)
        self.board = dict(tickets=2, tracks=[TRACK]*5, states=["pending"]*5, times=[35000]*5)
        self.page = NS(screen=NS(value="bo5_race_result"), bo5_race_kind="attack",
                       bo5_race_index=1, bo5_race_won=True)
        self.sample = NS(frame=None, words=[], blue=10, coins=20)
        self.io = Mock()
        self.io.context.storage = NS(bundle_root=self.root, data_root=self.root)
        self.io.read.return_value = self.sample
        self.receipt = dict(city="上海", track="外滩", race_time="00:30.123", opponent_time="00:35.000",
                            car_words=[dict(text=text, confidence=.99, box=[0, y, 40, 15])
                                       for y, text in enumerate(("Test Speed", "4,709"))])
        catalog = self.root / "data/generated/vehicle_catalog.json"
        catalog.parent.mkdir(parents=True)
        catalog.write_text(json.dumps(dict(vehicles=[dict(id="fast", title="Test Speed")])), encoding="utf8")
        self.ledger = NS(session="offline", settled=[], pending_race=1, last_wallet=(10, 20), race_result=Mock())
        self.mobile = MobileRankedRun(self.ledger)
        self.mobile.board = self.board
        self.enter_patch("gauntlet_drive_resume.attack_receipt", return_value=self.receipt)
        self.enter_patch("gauntlet_mobile_ranked.require_clear")

    def enter_patch(self, target, **kwargs):
        p = patch("ma9_agent." + target, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def settle(self, page=None):
        self.mobile.verify_race(self.io, self.sample, self.page, "20261230", lambda _: page or self.page)

    def test_numbered_receipt_uses_local_vehicle_and_clock(self):
        from ma9_agent.gauntlet_bo5 import attack_receipt

        def word(text, x, y):
            return dict(text=text, box=[x-15, y-7, 30, 14], confidence=.99)

        self.sample.words = [word("上海", 120, 118), word("外滩", 350, 118),
                             word("00:35.000", 410, 230), word("00:30.123", 760, 230),
                             word("Other Car", 320, 175), word("Test Speed", 940, 175),
                             word("4,709", 1080, 175)]
        self.mobile.telemetry_store = self.store
        with patch("ma9_agent.gauntlet_drive_resume.attack_receipt", attack_receipt):
            self.settle()
        tm._jobs.join()
        row, = self.store.read()
        self.assertEqual((row["vehicle_id"], row["performance_score"], row["race_time_ms"]), ("fast", 4709, 30123))

    def test_verified_mobile_once_and_no_resume_replay(self):
        self.settle()
        self.ledger.race_result.assert_called_once()
        proof = record_result(self.board, self.page, [], "20261230", telemetry_store=self.store)
        self.assertEqual(proof["own"], 30123)
        tm._jobs.join()
        self.assertEqual(self.store.read(), [])
        mobile = tm.GauntletTelemetryStore(self.root / "debug/gauntlet/telemetry.jsonl")
        row, = mobile.read()
        self.assertEqual((row["track_id"], row["vehicle_id"], row["performance_score"]), (TRACK, "fast", 4709))
        self.assertEqual(row["race_time_ms"], proof["own"])
        self.assertTrue(row["won"] and row["valid_score"])
        self.assertFalse(row["wreck_or_outlier"])
        self.io.tap.assert_not_called()

    def test_disagreement_and_rejected_ledger_never_collected(self):
        self.mobile.telemetry_store = self.store
        with self.assertRaises(Halt):
            self.settle(NS(**dict(vars(self.page), bo5_race_won=False)))
        self.ledger.race_result.assert_not_called()
        self.ledger.race_result.side_effect = Halt("not verified")
        with self.assertRaises(Halt):
            self.settle()
        tm._jobs.join()
        self.assertEqual(self.store.read(), [])

    def test_qualification_receipt_and_dry_recheck(self):
        self.page.bo5_race_kind, self.page.bo5_race_won = "qualification", None
        self.board["times"] = []
        self.enter_patch("gauntlet_drive_resume.qualification_receipt", return_value=self.receipt)
        for board in (None, self.board, self.board):
            proof = record_result(board, self.page, [], "20261230", telemetry_store=self.store)
            self.assertEqual(proof["own"], 30123)
        tm._jobs.join()
        row, = self.store.read()
        self.assertIsNone(row["won"])
        self.assertTrue(row["valid_score"])

    def test_explicit_dnf_is_not_a_ledger_receipt(self):
        self.receipt["race_time"] = None
        self.page.bo5_race_won = False
        for rows in ([], [dict(text="退赛", confidence=.99)]):
            self.assertIsNone(record_result(self.board, self.page, rows, "20261230", telemetry_store=self.store))
        tm._jobs.join()
        row, = self.store.read()
        self.assertTrue(row["wreck_or_outlier"])
        self.assertFalse(row["valid_score"])

    def test_ranked_timeout_never_advances_the_ledger(self):
        self.page.bo5_race_won = False
        self.receipt["race_time"] = None
        self.mobile.telemetry_store = self.store
        self.sample.words = [dict(text="超时", confidence=.98)]
        with self.assertRaises(Halt):
            self.settle()
        tm._jobs.join()
        row, = self.store.read()
        self.assertEqual((row["status"], row["valid_score"], row["wreck_or_outlier"]), ("timeout", False, True))
        self.ledger.race_result.assert_not_called()
        self.io.tap.assert_not_called()

    def test_fifth_summary_does_not_invent_car_or_use_opponent(self):
        self.ledger.pending_race = 5
        self.ledger.results = []
        self.mobile.telemetry_store = self.store
        self.page.screen.value = "attack_result_summary"
        proof = dict(day="20261230", index=5, track=TRACK, own=39000, other=35000,
                     outcome="loss", kind="attack", board=self.board)
        self.enter_patch("gauntlet_mobile_ranked._final_attack_receipt", side_effect=lambda *args: dict(proof))
        self.settle()
        tm._jobs.join()
        row, = self.store.read()
        self.assertEqual((row["vehicle_id"], row["race_time_ms"], row["won"]), (None, 39000, False))
        self.assertTrue(row["valid_score"])
        self.assertFalse(any(r["samples"] for r in tm.recommend_gauntlet_cars(TRACK, CARS, [row])))

    def test_slow_failing_writer_cannot_delay_or_repeat_settlement(self):
        started, release = Event(), Event()

        def stalled(row):
            started.set()
            release.wait(3)
            raise OSError("full")

        self.mobile.telemetry_store = Mock(append=Mock(side_effect=stalled))
        try:
            self.settle()
            self.assertTrue(started.wait(2))
            self.assertEqual(tm._jobs.unfinished_tasks, 1)
            self.ledger.race_result.assert_called_once()
            self.io.tap.assert_not_called()
        finally:
            release.set()
        tm._jobs.join()
        with patch.object(tm, "enqueue", side_effect=RuntimeError("no thread")):
            proof = record_result(self.board, self.page, [], "20261230", telemetry_store=self.store)
        self.assertEqual(proof["outcome"], "win")

    def test_bounded_bad_lines_and_slow_outlier(self):
        for ms in (30000, 31000, 32000):
            self.store.append(run("fast", ms))
        with self.store.path.open("ab") as out:
            out.write(b'\xff\n{"broken"\nnull\n[]\n{}\n{"race_time_ms":true}\n')
        self.assertEqual(len(self.store.read()), 3)
        self.store.append(run("fast", 50000))
        self.assertTrue(self.store.read()[-1]["wreck_or_outlier"])
        self.store.append(run("safe", None, status="timeout"))
        rows = self.store.read()
        self.assertEqual(len(self.store.path.read_bytes().splitlines()), 4)
        self.assertEqual(rows[0]["race_time_ms"], 31000)
        self.assertTrue(rows[-1]["wreck_or_outlier"])
        self.assertFalse(rows[-1]["valid_score"])
