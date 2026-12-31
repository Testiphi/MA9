"""Offline regressions for the external 0.3.2 audit."""
from functools import partial
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from ma9_agent import android_host_ext as host, ma9_pack
from ma9_agent.basic_cycle import BasicCycle
from ma9_agent.engine import ledger, overlay_pages, resource_pack, route_share
from ma9_agent.engine.car_picker.slot_ranges import _slot_identity_keys
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.recovery import Fault, FaultError
from ma9_agent.engine.route_recorder import LiveRouteActions, record_to_strategy_v2_share
from ma9_agent.resource_pack import ResourceResolver
from ma9_agent.runtime_config import load_resolved_strategies
from ma9_agent.td_race_adapter import _emit_recorder_event
from popup_fixtures import paint_close
from test_v026_track2_risk_overlay import word
from tools import build_rule_pack, publish_rule_pack
from tools.baseline_packager.constants import SHARED_DATA_FILES

ROOT = Path(__file__).resolve().parents[2]
ALL = route_share.STRATEGY_BUNDLE_RELS["all"]


class AuditTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_spending_veto_including_split_and_unlocated_ocr(self):
        frame = np.full((720, 1280, 3), 24, np.uint8)
        paint_close(frame, 1082, 246, size=64)
        rows = [word("九游推广", 250, 170)]
        def purchase(extra):
            return overlay_pages.purchase(Observation(1, 0., frame, tuple(rows + extra)))
        self.assertEqual(purchase([]).controls["X"].label, "X")
        for extra in ([dict(text="￥6", confidence=.01)], [word("售价", 520, 435)],
                      [word("费", 550, 420), word("花", 490, 420)], [word("确定", 545, 410)]):
            self.assertFalse(purchase(extra).controls)
        rows.clear()
        popup = SimpleNamespace(kind=overlay_pages.Kind.FORBIDDEN_PURCHASE, reason="offer",
                                action=overlay_pages.Action.CLICK_CLOSE_X, target=(1082, 246))
        with patch.object(overlay_pages, "_popup", return_value=popup):
            self.assertFalse(purchase([word("价格", 520, 435)]).controls)
            frame[:] = 24
            self.assertFalse(purchase([word("X", 1082, 246)]).controls)

    def test_cycle_clipping_does_not_rebase_or_count_as_income(self):
        cycle = BasicCycle(self.root, "once", "60m")
        cycle.check_wallet(5420, 300)
        self.assertFalse(cycle.check_wallet(420, 303))
        self.assertEqual(cycle.wallet, (5420, 300))
        self.assertFalse(cycle.input_locked)
        cycle.check_wallet(5420, 303)
        cycle.pending, cycle.delivered = "classic", True
        cycle.active_start = dict(blue=5420, coins=303)
        with self.assertRaisesRegex(RuntimeError, "blue_tokens_dropped"):
            cycle._credit("classic", "test", 1, (5419, 400), 97, 97)
        self.assertEqual(cycle.wallet, (5420, 303))
        self.assertTrue(cycle.input_locked)
        self.assertFalse(cycle.receipt_ledger.keys())
        self.assertEqual(cycle.total_settled(), 0)

    def test_confirmed_shorter_balance_even_without_coin_ocr(self):
        cycle = BasicCycle(self.root, "once", "60m")
        cycle.check_wallet(100, 50)
        cycle.check_wallet(99, None)
        with self.assertRaisesRegex(RuntimeError, "blue_tokens_dropped"):
            cycle.check_wallet(99, None)
        self.assertTrue(cycle.input_locked)

    def _finished(self, flag):
        book = ledger.StartLedger(self.root / flag, lambda: 1.)
        permit = book.reserve("race", session="s", before=(520, 100), **{flag: True})
        book.arm(permit)
        book.advance(ledger.PRESSED)
        book.advance(ledger.FINISHED)
        return book

    def test_result_debit_blocks_mp_season_and_legacy(self):
        for flag in ("mp_start_sent", "season_start_sent", "legacy"):
            book = self._finished(flag)
            with self.assertRaises(FaultError) as caught:
                book.settle(ledger.Receipt("race", "s", 1, 100, (519, 200)))
            self.assertEqual((caught.exception.fault, caught.exception.reason), (Fault.WALLET, "blue_tokens_dropped"))
            self.assertEqual(book.current.phase, ledger.FINISHED)
            self.assertFalse(book.income())
            with self.assertRaises(ledger.StartBlocked):
                book.reserve("race")

    def test_short_ocr_requires_recheck_before_booking(self):
        for flag, fresh in (("mp_start_sent", 520), ("season_start_sent", 20)):
            book = self._finished(flag)
            with self.assertRaisesRegex(ledger.StartBlocked, "recheck"):
                book.settle(ledger.Receipt("race", "s", 1, 100, (20, 200)))
            with self.assertRaisesRegex(ledger.StartBlocked, "recheck"):
                book.settle(ledger.Receipt("race", "s", 1, 100, None))
            receipt = ledger.Receipt("race", "s", 1, 100, (fresh, 200))
            if fresh == 520:
                self.assertEqual(book.settle(receipt).phase, ledger.BOOKED)
            else:
                with self.assertRaises(FaultError):
                    book.settle(receipt)

    def test_android_three_argument_recorder_preserves_overlapping_tap_and_hold(self):
        events = []
        def record(p, action, duration):
            events.append(dict(progress=p, action=action, duration_ms=duration, elapsed_ms=100*len(events)))
        ctx = SimpleNamespace()
        bridge = SimpleNamespace(onRaceStart=lambda *_: None, onRaceAction=record)
        host.bind_bridge_runtime_hooks(SimpleNamespace(context=ctx), bridge, "race", ())
        ctx.race_recorder_start("城市", "赛道")
        ctx.race_recorder_action(1, "", 0)
        live = LiveRouteActions(partial(_emit_recorder_event, ctx))
        live.record(200, 5, "D+")
        live.record(320, 6, "RT", (1279, 719))
        live.record(1050, 7, "D-")
        self.assertEqual([r["action"] for r in events], ["hold_drift", "tap"])
        raw = json.dumps([dict(action="", progress=0), *events])
        result = json.loads(host.encode_recorded_route_share_json("城市", "赛道", raw))
        actions = route_share.decode_share_code(result["code"]).payload["strategy"]["actions"]
        self.assertEqual(actions[0]["max_duration_ms"], 850)
        self.assertEqual(actions[1]["target"], [1279, 719])
        self.assertFalse(json.loads(host.encode_recorded_route_share_json("城市", "其他", raw))["ok"])

    def test_human_tap_and_drift_bounds(self):
        events = [dict(action="tap", target=[12, 34], source="human_sampled", progress=1),
                  dict(action="hold_drift", duration_ms=9100, source="human_sampled", progress=3)]
        code = record_to_strategy_v2_share("城市", "赛道", events)["code"]
        actions = route_share.decode_share_code(code).payload["strategy"]["actions"]
        self.assertEqual((actions[0]["target"], actions[1]["max_duration_ms"]), ([12, 34], 8000))
        with self.assertRaises(ValueError):
            record_to_strategy_v2_share("城市", "赛道", [dict(events[0], target=[1280, 720])])

    def test_hot_update_and_reset_after_legacy_full_import(self):
        bundle, data = self.root / "app", self.root / "user"
        path = bundle / ALL
        path.parent.mkdir(parents=True)
        def base(progress):
            tracks = {t: dict(city="城市", track=t, schema_version=2, nitro_policy={},
                              actions=[dict(progress_gte=progress, action="swipe_right")]) for t in ("甲", "乙")}
            return json.dumps(dict(schema_version=2, tracks={"城市": tracks})).encode()
        path.write_bytes(base(10))
        code = record_to_strategy_v2_share("城市", "甲", [dict(action="left", progress=12)])["code"]
        route_share.import_route_share(code, bundle, data)
        pack = self.root / "update.ma9p"
        resource_pack.build_override_pack({ALL: base(33)}, pack, pack_version="1")
        resource_pack.install_override_pack(pack, data)
        session = SimpleNamespace(context=SimpleNamespace(), storage=SimpleNamespace(bundle_root=bundle, data_root=data))
        for expected in (33, 10):
            if expected == 33:
                host.bind_bridge_runtime_hooks(session, object(), "race", ())
            else:
                ResourceResolver(bundle, data).resolve_resource(ALL)
            tracks = load_resolved_strategies(bundle, data).bundle["tracks"]["城市"]
            self.assertEqual(tracks["甲"]["actions"][0]["progress_gte"], 12)
            self.assertEqual(tracks["乙"]["actions"][0]["progress_gte"], expected)
            self.assertEqual(route_share.export_route_override(data, "城市/甲"), code)
            self.assertEqual(path.read_bytes(), base(10))
            if expected == 33:
                host.reset_rule_pack_json(data)

    def test_only_indexed_routes_survive_legacy_overlay_without_embedded_keys(self):
        bundle, data = self.root / "app", self.root / "user"
        path = bundle / ALL
        path.parent.mkdir(parents=True)
        def strategy(name):
            return dict(city="城市", track=name, schema_version=2, nitro_policy={}, actions=[])
        path.write_text(json.dumps(dict(schema_version=2, tracks={"城市": {"旧": strategy("旧")}})), "utf8")
        code = record_to_strategy_v2_share("城市", "甲", [dict(action="left", progress=12)])["code"]
        result = host.import_route_share(code, bundle, data)
        files = route_share._load_existing_overrides(data)
        old = json.loads(files[ALL])
        del old["local_route_keys"]
        route_share._commit_override_files(data, {ALL: json.dumps(old).encode()}, result["override"]["pack_version"])
        path.write_text(json.dumps(dict(schema_version=2, tracks={"城市": {"新": strategy("新")}})), "utf8")
        resolved = ResourceResolver(bundle, data).resolve_resource(ALL)
        self.assertEqual(set(json.loads(resolved.read_bytes())["tracks"]["城市"]), {"新", "甲"})

    def test_gzip_output_limit_includes_concatenated_members(self):
        raw = b"x"*60
        compressed = gzip.compress(raw)*2
        entry = ma9_pack.PackEntry(1, 0, 0, len(compressed), sha256(raw*2).digest()[:16])
        with patch.object(ma9_pack, "MAX_ENTRY_BYTES", 120):
            self.assertEqual(ma9_pack._read(compressed, 0, 1, entry), raw*2)
        with patch.object(ma9_pack, "MAX_ENTRY_BYTES", 119), self.assertRaisesRegex(ValueError, "size limit"):
            ma9_pack._read(compressed, 0, 1, entry)

    def test_chinese_slot_identity(self):
        for title, key in (("大蜥蜴", "大蜥蜴"), ("电牛", "电牛"), ("狼 王", "狼王"), ("狼王·ＧＴ-９", "狼王gt9")):
            self.assertEqual(_slot_identity_keys(SimpleNamespace(title=title, vehicle_id="")), ("name:" + key,))

    def test_remote_required_only_for_deploy_and_cli_wins(self):
        with patch.dict(os.environ, MA9_RULE_PACK_REMOTE=""):
            with self.assertRaisesRegex(ValueError, "MA9_RULE_PACK_REMOTE"):
                publish_rule_pack.publish(deploy=True)
        with patch.dict(os.environ, MA9_RULE_PACK_REMOTE="a:/rules"), patch.object(
                publish_rule_pack, "Remote", side_effect=RuntimeError("no network")) as remote:
            for dest in (None, "b:/rules"):
                with self.assertRaisesRegex(RuntimeError, "no network"):
                    publish_rule_pack.publish(deploy=True, destination=dest)
                self.assertEqual(remote.call_args.args[0], dest or "a:/rules")

    def test_semantics_build_without_vision_and_schema_errors_propagate(self):
        with patch.dict(sys.modules, {"cv2": None, "numpy": None}):
            for name in list(sys.modules):
                if name == "ma9_agent" or name.startswith("ma9_agent."):
                    del sys.modules[name]
            tools = runpy.run_path(str(ROOT / "tools/build_rule_pack.py"))
            rel = "data/sources/event_semantics.json"
            self.assertIn(rel, tools["collect_rule_payloads"](ROOT, files=[rel]))
            self.assertNotIn("ma9_agent.viewport", sys.modules)
        with self.assertRaises(ValueError):
            build_rule_pack._validate_strategy_v2_if_applicable(ALL, b"{}")

    def test_ci_and_baseline(self):
        self.assertIn("data/sources/mp_reward_pools.json", SHARED_DATA_FILES)
        workflows = ROOT / ".github/workflows"
        self.assertIn("PYTHONPATH: agent:tools:.", (workflows / "check.yml").read_text("utf8"))
        install = (workflows / "install.yml").read_text("utf8")
        self.assertIn('- "win-v*"', install)
        self.assertNotIn('- "v*"', install)
