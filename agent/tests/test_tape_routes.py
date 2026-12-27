"""Recorded strategy export is offline, selective and contains no game or host identity."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.route_share import rs
from tools.tape_routes import Rejected, tape_routes
from ma9_agent.td_action_trace import compute_strategy_fingerprint


def record(plan):
    count = len(plan["actions"])
    stats = dict(status="finished_race", ticks=81, planned_actions=count, fired_actions=count,
                 missed_actions=0, fallback_takeover_triggered=False,
                 strategy_sha256_12=compute_strategy_fingerprint(plan))
    meta = dict(schema="ma9-local-training", version=3, cycle="completed", confirmed=True, complete=True,
                race=stats, rows=2, track=dict(city=plan["city"], track=plan["track"], matched=True),
                session="PRIVATE_SESSION", car=dict(nickname="PRIVATE_PLAYER"),
                before=dict(balance=9876543), settings=dict(path="PRIVATE_DIR"))
    return dict(meta=meta, strategy=plan, ticks=dict(tick=[4, 6], takeover=[False, False]),
                inputs=[[4, "down", 2, 1000, 0]], metrics={}, splits=[])


def strategy():
    return dict(schema_version=2, city="明珠港口", track="漫步南京路", event_id=41, status="verified_live",
                nitro_policy=dict(auto_sw=True), notes="PRIVATE_NOTE", aliases=["PRIVATE_NICK"],
                actions=[dict(id="n74_nanjing_left_30", action="swipe_left", progress_gte=30, note="PRIVATE_TAG"),
                         dict(id="PRIVATE_ID", action="nitro_blue", progress_gte=40)])


def loot(variant=False):
    route = json.loads((ROOT / rs.LOOT_RULES_REL).read_text("utf8"))["routes"]["45"]
    branch = route["variants"]["ktm_1738"] if variant else route
    return dict(city=route["city"], track=route["track"], event_id=45, status=route["route_id"],
                actions=branch["actions"], viewport=[1280, 720])


class TapeRoutesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.batch = self.root / "local.zip"

    def write(self, *races):
        with ZipFile(self.batch, "w") as z:
            for index, race in enumerate(races, 1):
                z.writestr(f"{index:032x}.json", json.dumps(race) if isinstance(race, dict) else race)
                z.writestr(f"{index:032x}.bin", b"PRIVATE_IMAGE")
        return self.batch

    def test_extract_recorded_actions_preserves_fork_but_does_not_promote_or_share_metadata(self):
        self.write(record(strategy()))
        before = self.batch.read_bytes()
        original = ZipFile.open

        def guard(z, item, *args, **kwargs):
            self.assertTrue(getattr(item, "filename", item).endswith(".json"))
            return original(z, item, *args, **kwargs)

        with patch.object(ZipFile, "open", guard):
            result = tape_routes(self.batch, ROOT, 1)
        decoded = rs.decode_share_code(result["code"])
        doc = decoded.payload["strategy"]
        self.assertEqual(doc["status"], "scouted")
        self.assertEqual(doc["actions"][0]["id"], "n74_nanjing_left_30")
        self.assertEqual(doc["actions"][1]["progress_gte"], 40)
        self.assertNotIn("PRIVATE", json.dumps(decoded.payload))
        self.assertNotIn("9876543", json.dumps(decoded.payload))
        self.assertEqual(self.batch.read_bytes(), before)
        self.assertEqual(result, tape_routes(self.batch, ROOT, 1))
        self.assertTrue(rs.import_route_share(result["code"], ROOT, self.root / "sandbox")["ok"])

    def test_two_loot_variants_share_the_recorded_status_but_not_the_vehicle_restrictions(self):
        self.write(record(loot()), record(loot(True)))
        index = tape_routes(self.batch, ROOT)
        self.assertEqual(index["eligible"], 2)
        self.assertNotIn("code", index["races"][0])
        self.assertNotIn("variant_key", index["races"][0])
        self.assertEqual(index["races"][1]["variant_key"], "ktm_1738")
        for i in (1, 2):
            code = tape_routes(self.batch, ROOT, i)["code"]
            self.assertEqual(rs.decode_share_code(code).payload["loot"]["actions"], loot(i == 2)["actions"])
            self.assertTrue(rs.import_route_share(code, ROOT, self.root / f"dry{i}")["ok"])
        unknown = loot(True)
        unknown["actions"][0]["ms"] += 1
        self.write(record(unknown))
        with self.assertRaisesRegex(Rejected, "unresolved_loot_variant"):
            tape_routes(self.batch, ROOT, 1)

    def test_bad_records_are_isolated_and_never_appear_as_routes(self):
        damaged = [record(strategy()) for _ in range(11)]
        damaged[0]["meta"]["complete"] = False
        damaged[1]["meta"]["race"]["fired_actions"] = 0
        damaged[2]["meta"]["race"]["fallback_takeover_triggered"] = True
        damaged[3]["meta"]["track"]["city"] = "PRIVATE_LOCATION"
        damaged[4]["ticks"]["takeover"][0] = True
        damaged[5]["strategy"]["actions"][0]["progress_gte"] = 32
        damaged[6]["inputs"] = []
        damaged[7]["meta"]["race"]["missed_actions"] = 1
        damaged[8]["ticks"]["tick"] = [6, 4]
        damaged[9]["strategy"]["__class__"] = "PRIVATE_COMMAND"
        damaged[10]["inputs"][0][1] = "PRIVATE_INVALID_ACTION"
        self.write(*damaged, '{"PRIVATE":1,"PRIVATE":2}', record(strategy()))
        result = tape_routes(self.batch, ROOT)
        self.assertEqual(result["eligible"], 1)
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertEqual(result["races"][-1]["race"], 13)
        for number in (0, 1, 6, 11, 12, 14):
            with self.subTest(number=number), self.assertRaises(Rejected):
                tape_routes(self.batch, ROOT, number)

    def test_reject_oversized_or_unexpected_members_without_writing_any_file(self):
        self.write(record(strategy()))
        with patch("tools.tape_routes._MAX_RACE", 12), self.assertRaisesRegex(Rejected, "oversized_race"):
            tape_routes(self.batch, ROOT)
        with ZipFile(self.batch, "a") as z:
            z.writestr("../PRIVATE.json", "{}")
        with self.assertRaisesRegex(Rejected, "invalid_batch_members"):
            tape_routes(self.batch, ROOT, 1)
        self.assertEqual(list(self.root.iterdir()), [self.batch])

    def test_cli_list_select_verify_and_never_overwrite(self):
        def run(*args):
            return subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT/"tools/route_share.py"), *args],
                                  cwd=self.root, text=True, encoding="utf8", capture_output=True, timeout=30)

        self.write(record(loot()), record(strategy()))
        command = ("extract", "--tape", str(self.batch))
        listing = run(*command, "--list")
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertEqual(json.loads(listing.stdout)["eligible"], 2)
        exported = run(*command, "--race", "2", "--out", "selected.txt")
        self.assertEqual(exported.returncode, 0, exported.stderr)
        self.assertTrue(exported.stdout.strip().startswith("MA9R1:"))
        verified = run("verify", "--code-file", "selected.txt", "--expected-event-id", "41", "--json")
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertTrue(json.loads(verified.stdout)["ok"])
        duplicate = run(*command, "--race", "1", "--out", "selected.txt")
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertEqual((self.root/"selected.txt").read_text().strip(), exported.stdout.strip())
        self.assertFalse((self.root/"overrides").exists())
