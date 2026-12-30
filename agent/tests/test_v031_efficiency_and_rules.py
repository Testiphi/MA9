"""Virtual time, real ledger/pack files and isolated HTTPS responses."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from engine_kit import EPOCH, Rig, Screen, spec
from ma9_agent.engine.chart import Chart, Effect, Engine, Finish, Press, State
from ma9_agent.engine.dashboard_data import build_dashboard_snapshot
from ma9_agent.engine.gateway import Gateway
from ma9_agent.engine.ledger import StartBlocked
from ma9_agent.engine.recovery import day_start
from ma9_agent.engine.resource_pack import (HUNT_RULES, ROUTE_PATHS, ResourceResolver, build_override_pack,
                                            override_status, validate_resource_payload)
from ma9_agent.engine.resource_updater import (BACKUP_RULE_MANIFEST_URL as BACKUP, DEFAULT_RULE_MANIFEST_URL as MAIN,
                                               pull_online_override_pack, save_rule_update_url)


class TimingTests(TestCase):
    def test_navigation_cooldown(self):
        for effect, label, delay in ((Effect.OPEN, "进入", .24), (Effect.CONTINUE, "继续", .24),
                                     (Effect.DISMISS, "关闭", .24), (Effect.BACK, "返回", 0.5)):
            rig = Rig([spec("sample")], lambda: Screen("sample", buttons=(label,)))
            self.addCleanup(rig.close)
            sleeps = []
            rig.clock.on_sleep = lambda: sleeps.append(rig.clock.now)
            def handle(run, seen):
                return Finish("done") if rig.taps else Press(label, effect)
            state = State("s", {"sample": handle}, effects=frozenset({effect}), poll=.1)
            self.assertEqual(Engine(Chart("c", "s", {"s": state}), rig.gateway, rig.clock).run("test").result, "done")
            self.assertAlmostEqual(sleeps[1] - sleeps[0] - .12, delay)
            self.assertEqual(rig.taps, [label])

    def test_start_recheck_boundary_and_lock(self):
        self.assertEqual(Gateway.FRESH, .45)
        for delay, reads in ((.40, 1), (.46, 2)):
            rig = Rig([spec("sample")], lambda: Screen("sample", buttons=("开始",)))
            self.addCleanup(rig.close)
            rig.gateway.look()
            permit = rig.ledger.reserve("test")
            rig.clock.sleep(delay)
            self.assertTrue(rig.gateway.press("开始", Effect.START_RACE, permit).dispatched)
            self.assertEqual((rig.gateway.observer.ocr_calls, rig.taps), (reads, ["开始"]))
            with self.assertRaises(StartBlocked):
                rig.ledger.reserve("test")


class Sandbox(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)


class EarningsTests(Sandbox):
    def summary(self, events=(), races=(), old=(), now=1000):
        folder = self.root / "debug/engine"
        folder.mkdir(parents=True, exist_ok=True)
        base = day_start(EPOCH)
        for name, records in (("journal", events), ("journal.old", old)):
            rows = [dict(at=base+t, event=e, seconds=rest[0] if rest else None) for t, e, *rest in records]
            (folder / (name + ".jsonl")).write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        entries = [dict(id=i, opened=base+a, updated=base+b, phase=phase, facts=dict(net=coins))
                   for i, (a, b, phase, coins) in enumerate(races, 1)]
        (folder / "starts.jsonl").write_text("\n".join(map(json.dumps, entries)), encoding="utf-8")
        summary = build_dashboard_snapshot(self.root, now=base+now)["summary"]
        return tuple(summary[k] for k in ("active_run_s", "coins_per_min", "coins_per_hour"))

    def test_midnight_rotation_pause_and_open_job(self):
        old = [(-30, "job"), (20, "input_suspended")]
        events = [(40, "input_resumed"), (80, "end"), (90, "job_end"), (90, "idle", 900),
                  (950, "job"), (980, "input_suspended"), (1100, "input_resumed")]
        # 0..90 minus 20 suspended, plus 950..980. The overlapping race cannot re-add the pause.
        self.assertEqual(self.summary(events, [(10, 70, "booked", 500)], old), (100, 300, 18000))

    def test_gaps_overlap_zero_and_uncertain_starts(self):
        self.assertEqual(self.summary(), (0, 0, 0))
        races = [(10, 30, "booked", 50), (20, 40, "booked", 50), (800, 820, "booked", 100),
                 (50, 790, "cancelled", 0), (840, 990, "reserved", 0)]
        self.assertEqual(self.summary(races=races), (50, 240, 14400))
        self.assertEqual(self.summary([(0, "job"), (5, "idle", 10), (30, "job_end")]), (20, 0, 0))
        self.assertEqual(self.summary([(980, "job")], [(990, 1100, "entered", 0)]), (20, 0, 0))

    def test_campaign_gaps_and_malformed_tail(self):
        events = [(10, "job"), (30, "idle", 500), (530, "job"), (540, "end"), (940, "campaign_end")]
        self.assertEqual(self.summary(events, [(535, 540, "booked", 60)]), (30, 120, 7200))
        self.assertEqual(self.summary([(100, "job"), (105, "input_suspended")],
                                      [(101, 103, "booked", 10), (200, 1100, "booked", 500)]), (5, 120, 7200))
        folder = self.root / "debug/engine"
        with (folder / "journal.jsonl").open("ab") as stream:
            stream.write(b'\n{"event":"job_end","at":')
        summary = build_dashboard_snapshot(self.root, now=day_start(EPOCH)+1000)["summary"]
        self.assertEqual(summary["active_run_s"], 5)


class UpdatesTests(Sandbox):
    def test_hunt_schema_is_path_specific(self):
        self.assertIn(HUNT_RULES, ROUTE_PATHS)
        for payload in (b'{"cars":[]}', b'[{"cars":[]}]'):
            validate_resource_payload(HUNT_RULES, payload)
        for path, payload in ((HUNT_RULES, b'false'), (HUNT_RULES, b'[{"nested":{"exec":"x"}}]'),
                              ("data/generated/hunt_rules.json", b'[]'), ("data/sources/../hunt_rules.json", b'[]'),
                              ("data/sources/hunt_rules.py", b'{}')):
            with self.assertRaises(ValueError):
                validate_resource_payload(path, payload)

    def test_fallback_install_etag_and_custom_precedence(self):
        path = self.root / "sample.ma9p"
        raw = b'[{"cars":["a"]}]'
        build_override_pack({HUNT_RULES: raw}, path, pack_version="3")
        pack = path.read_bytes()
        url = "https://example.com/rules.ma9p"
        manifest = dict(schema_version=1, pack_version="3", pack_url=url,
                        pack_sha256=sha256(pack).hexdigest(), pack_size=len(pack))
        calls = []

        def fetch(source, *, etag, **kw):
            calls.append((source, etag))
            if source == MAIN:
                raise TimeoutError()
            if source == url:
                return 200, None, pack
            return (304, etag, b"") if etag else (200, "tag", json.dumps(manifest).encode())

        self.assertTrue(pull_online_override_pack(self.root, fetch_fn=fetch)["updated"])
        self.assertEqual(ResourceResolver(self.root, self.root).resolve_resource(HUNT_RULES).read_bytes(), raw)
        self.assertFalse(pull_online_override_pack(self.root, fetch_fn=fetch)["updated"])
        self.assertEqual(calls, [(MAIN, None), (BACKUP, None), (url, None), (MAIN, None), (BACKUP, "tag")])
        mirror = "https://example.com/custom.json"
        save_rule_update_url(self.root, mirror)
        calls.clear()
        self.assertTrue(pull_online_override_pack(self.root, fetch_fn=fetch)["ok"])
        self.assertEqual(calls, [(mirror, None)])
        save_rule_update_url(self.root, "")
        calls.clear()
        def primary(source, **kw):
            calls.append(source)
            return 200, None, json.dumps(manifest).encode()
        self.assertTrue(pull_online_override_pack(self.root, fetch_fn=primary)["ok"])
        self.assertEqual(calls, [MAIN])
        manifest.update(pack_version="4", pack_sha256="0"*64)
        self.assertFalse(pull_online_override_pack(self.root, fetch_fn=fetch)["ok"])
        self.assertEqual(override_status(self.root)["pack_version"], "3")

    def test_both_sources_reject_unsafe_responses(self):
        private = dict(schema_version=1, pack_version="1", pack_url="https://127.0.0.1/pack",
                       pack_sha256="0"*64, pack_size=500)
        for response in ((302, None, b""), (304, None, b""), (503, None, b""), (200, None, b"invalid"),
                         (200, None, json.dumps(private).encode())):
            calls = []
            result = pull_online_override_pack(self.root, fetch_fn=lambda u, **kw: calls.append(u) or response)
            self.assertEqual(calls, [MAIN, BACKUP])
            self.assertFalse(result["ok"] or result["updated"])
