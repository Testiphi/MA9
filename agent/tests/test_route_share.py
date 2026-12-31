"""Comprehensive offline unit, security, override, and CLI tests for MA9 route share codes."""
from __future__ import annotations

import base64
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import types
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[2]
AGENT_DIR = ROOT / "agent"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


def _ensure_bare_py310_imports() -> None:
    """Allow running the full test suite in Android Python 3.10 without cv2/numpy/maa."""
    try:
        import ma9_agent.engine.route_share  # noqa: F401
    except ModuleNotFoundError:
        pkg = types.ModuleType("ma9_agent")
        pkg.__path__ = [str(AGENT_DIR / "ma9_agent")]  # type: ignore[attr-defined]
        sys.modules["ma9_agent"] = pkg


_ensure_bare_py310_imports()

from ma9_agent.engine import route_share as rs
from ma9_agent.engine.resource_pack import ResourceResolver, override_status
from ma9_agent.loot_replay import daily_replay, load_loot_rules
from ma9_agent.race_strategy_schema import validate_strategy_bundle_v2
from ma9_agent.runtime_config import load_resolved_strategies

_WIRE_HEADER = struct.Struct(">4sBBI32s")


def _pack_raw_wire(raw_bytes: bytes, *, magic: bytes = b"MA9R", version: int = 1, codec: int = 1,
                   declared_len: int | None = None, digest: bytes | None = None,
                   compressed: bytes | None = None, suffix: bytes = b"") -> str:
    body = zlib.compress(raw_bytes, level=9) if compressed is None else compressed
    hdr = _WIRE_HEADER.pack(
        magic,
        version,
        codec,
        len(raw_bytes) if declared_len is None else declared_len,
        sha256(raw_bytes).digest() if digest is None else digest,
    )
    return rs.SHARE_PREFIX + base64.urlsafe_b64encode(hdr + body + suffix).decode("ascii").rstrip("=")


def _sample_strategy_payload() -> dict:
    return {
        "format": rs.SHARE_FORMAT,
        "version": 1,
        "kind": rs.KIND_STRATEGY_V2,
        "event_id": 530,
        "city": "冰火岛",
        "track": "地心之外",
        "meta": {"title": "测试路线", "author": "ma9_tester", "summary": "纯数据分享码验证"},
        "strategy": {
            "status": "verified_live",
            "aliases": ["OUT_OF_CENTER_TEST"],
            "nitro_policy": {
                "auto_sw": True,
                "auto_perfect_blue": True,
                "sw_suppress_ranges": [[20, 28]],
                "blue_suppress_ranges": [[60, 70]],
                "fallback_nitro_interval_ms": 4500,
                "min_nitro_for_fallback": 0.4,
            },
            "actions": [
                {"id": "fork_1", "progress_gte": 5, "not_after": 9, "action": "swipe_left", "note": "左瓶"},
                {"id": "tap_1", "progress_gte": 22, "not_after": 28, "action": "tap", "target": [640, 360], "once": True},
                {"id": "drift_1", "progress_gte": 40, "until_progress_gte": 46, "max_duration_ms": 1800,
                 "action": "hold_drift", "exit_nitro": "sw"},
                {"id": "sw_1", "progress_gte": 75, "not_after": 82, "action": "nitro_sw", "require_sw": True},
            ],
        },
    }


def _sample_loot_payload(*, event_id: int = 61, city: str = "沙漠迷雾", track: str = "国王的复兴",
                         route_id: str = "daily_ktm_king_share_v1") -> dict:
    return {
        "format": rs.SHARE_FORMAT,
        "version": 1,
        "kind": rs.KIND_DAILY_LOOT,
        "event_id": event_id,
        "city": city,
        "track": track,
        "meta": {"author": "ma9_tester", "summary": "周五战利品自研路线"},
        "loot": {
            "route_id": route_id,
            "reason_prefix": "king",
            "independent_drift": False,
            "ktm_only": True,
            "allow_ds_unrated_verified": False,
            "requires_loading_ocr": True,
            "actions": [
                {"op": "swipe_right", "progress": 8, "ms": 2400.0, "xy": [640, 340], "end": [900, 310],
                 "duration_ms": 120.0, "anchor_ms": 2300.0},
                {"op": "nitro", "progress": 12, "ms": 3100.0, "xy": [1070, 538]},
                {"op": "hold", "progress": 30, "ms": 7800.0, "xy": [220, 520], "duration_ms": 1500.0, "anchor_ms": 7650.0},
                {"op": "tap_cut", "progress": 52, "ms": 12600.0, "xy": [240, 500], "duration_ms": 95.0},
                {"op": "swipe_left", "progress": 70, "ms": 16800.0, "xy": [680, 320], "end": [340, 290], "duration_ms": 110.0},
            ],
        },
    }


class RouteShareCodecAndSchemaTests(unittest.TestCase):
    def test_roundtrip_all_261_real_strategies_and_all_daily_loot_routes(self):
        # 1. All 261 tracks in all_261_strategies_v2.json encode deterministically and verify cleanly.
        bundle = json.loads((ROOT / rs.STRATEGY_BUNDLE_RELS["all"]).read_text("utf-8"))
        count = 0
        no_eid_seen = 0
        for city, city_map in bundle["tracks"].items():
            for track, doc in city_map.items():
                payload = rs.build_strategy_share_payload(doc)
                code1 = rs.encode_share_code(payload)
                code2 = rs.encode_share_code(payload)
                self.assertEqual(code1, code2)
                self.assertTrue(code1.startswith(rs.SHARE_PREFIX))
                decoded = rs.decode_share_code(code1)
                self.assertEqual((decoded.version, decoded.kind, decoded.city, decoded.track),
                                 (1, rs.KIND_STRATEGY_V2, city, track))
                self.assertEqual(decoded.action_count, len(doc["actions"]))
                self.assertEqual(rs.encode_share_code(decoded.payload), code1)
                if decoded.event_id is None:
                    no_eid_seen += 1
                count += 1
        self.assertEqual(count, 261)
        self.assertEqual(no_eid_seen, 1)

        # 2. All base routes + variants in daily_loot_rules.json round-trip cleanly.
        loot_doc = json.loads((ROOT / rs.LOOT_RULES_REL).read_text("utf-8"))
        for eid_str, route in loot_doc["routes"].items():
            base_payload = rs.build_loot_share_payload(route)
            base_code = rs.encode_share_code(base_payload)
            dec = rs.decode_share_code(base_code)
            self.assertEqual((dec.kind, dec.event_id, dec.route_id, dec.variant_key),
                             (rs.KIND_DAILY_LOOT, int(eid_str), route["route_id"], None))
            self.assertEqual(dec.action_count, len(route["actions"]))
            for v_key, v_spec in (route.get("variants") or {}).items():
                v_payload = rs.build_loot_share_payload(route, variant_key=v_key)
                v_code = rs.encode_share_code(v_payload)
                v_dec = rs.decode_share_code(v_code)
                self.assertEqual((v_dec.event_id, v_dec.variant_key, v_dec.route_id),
                                 (int(eid_str), v_key, v_spec["route_id"]))
                self.assertEqual(v_dec.action_count, len(v_spec["actions"]))

    def test_wire_tamper_framing_zip_bomb_and_json_hardening_rejected(self):
        valid_code = rs.encode_share_code(_sample_loot_payload())
        ver_ok = rs.verify_share_code(f"  \n{valid_code}\n  ")
        self.assertTrue(ver_ok["ok"])
        self.assertEqual(len(ver_ok["sha256"]), 64)

        # Prefix, alphabet, length, non-canonical trailing base64url bits
        for bad in (
            "",
            "   ",
            "MA9R2:" + valid_code[6:],
            "MA9P:" + valid_code[6:],
            rs.SHARE_PREFIX + "!!!invalid!!!",
            rs.SHARE_PREFIX + "abcde",  # len % 4 == 1
            rs.SHARE_PREFIX + valid_code[6:] + "=",  # padding rejected
            rs.SHARE_PREFIX + "A" * (rs.MAX_SHARE_CODE_CHARS + 1),
        ):
            with self.subTest(bad=bad[:24]):
                self.assertFalse(rs.verify_share_code(bad)["ok"])

        # Non-canonical trailing bits in last base64url char of a 1-byte wire
        non_canon = rs.SHARE_PREFIX + "AB"  # 0x00 with non-zero trailing pad bits
        self.assertFalse(rs.verify_share_code(non_canon)["ok"])

        # Bit-flip anywhere inside valid wire (header, SHA-256 digest, compressed stream)
        raw_body = valid_code[len(rs.SHARE_PREFIX):]
        wire = bytearray(base64.urlsafe_b64decode(raw_body + "=" * ((-len(raw_body)) % 4)))
        for idx in (0, 4, 5, 10, 25, len(wire) - 1):
            tampered = bytearray(wire)
            tampered[idx] ^= 0x01
            bad_code = rs.SHARE_PREFIX + base64.urlsafe_b64encode(bytes(tampered)).decode("ascii").rstrip("=")
            self.assertFalse(rs.verify_share_code(bad_code)["ok"], f"bit flip at {idx} must fail")

        # Valid JSON with forged wrong SHA-256, wrong magic/version/codec, trailing garbage, wrong raw_len
        canon_bytes = json.dumps(_sample_loot_payload(), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.assertFalse(rs.verify_share_code(_pack_raw_wire(canon_bytes, digest=b"\x00" * 32))["ok"])
        self.assertFalse(rs.verify_share_code(_pack_raw_wire(canon_bytes, magic=b"NOPE"))["ok"])
        self.assertFalse(rs.verify_share_code(_pack_raw_wire(canon_bytes, version=2))["ok"])
        self.assertFalse(rs.verify_share_code(_pack_raw_wire(canon_bytes, codec=0))["ok"])
        self.assertFalse(rs.verify_share_code(_pack_raw_wire(canon_bytes, declared_len=len(canon_bytes) + 1))["ok"])
        self.assertFalse(rs.verify_share_code(_pack_raw_wire(canon_bytes, suffix=b"extra"))["ok"])

        # Zip bomb defense (both huge declared_len and forged small declared_len)
        bomb_raw = b"0" * (rs.MAX_PAYLOAD_BYTES + 4096)
        bomb_comp = zlib.compress(bomb_raw, level=9)
        self.assertFalse(rs.verify_share_code(_pack_raw_wire(bomb_raw, compressed=bomb_comp))["ok"])
        self.assertFalse(rs.verify_share_code(
            _pack_raw_wire(b"{}", declared_len=128, digest=sha256(bomb_raw).digest(), compressed=bomb_comp)
        )["ok"])

        # Duplicate JSON keys & NaN/Infinity packed with valid SHA-256 must fail
        dup_json = b'{"format":"ma9_route_share","version":1,"kind":"daily_loot","kind":"daily_loot","event_id":2,"city":"a","track":"b"}'
        self.assertFalse(rs.verify_share_code(_pack_raw_wire(dup_json))["ok"])
        nan_json = canon_bytes.replace(b"2400.0", b"NaN")
        self.assertFalse(rs.verify_share_code(_pack_raw_wire(nan_json))["ok"])
        inf_json = canon_bytes.replace(b"2400.0", b"Infinity")
        self.assertFalse(rs.verify_share_code(_pack_raw_wire(inf_json))["ok"])

    def test_rejects_executable_fields_and_unknown_keys(self):
        dangerous_keys = (
            "exec", "eval", "python", "subprocess", "command_line", "shell_cmd",
            "script", "code", "hook", "__class__", "__proto__", "__import__",
            "lambda", "system", "adb", "EXEC",
        )
        for bad_key in dangerous_keys:
            # 1. Rejected at top-level and nested inside actions on encode
            p_top = _sample_strategy_payload()
            p_top[bad_key] = "calc"
            with self.assertRaises(ValueError, msg=f"top-level {bad_key}"):
                rs.encode_share_code(p_top)

            p_act = _sample_loot_payload()
            p_act["loot"]["actions"][0][bad_key] = "rm -rf /"
            with self.assertRaises(ValueError, msg=f"nested {bad_key}"):
                rs.encode_share_code(p_act)

            # 2. Even if attacker packs valid SHA-256 wire payload directly, decode rejects it!
            forged_wire = _pack_raw_wire(json.dumps(p_act, ensure_ascii=False).encode("utf-8"))
            res = rs.verify_share_code(forged_wire)
            self.assertFalse(res["ok"], f"forged wire with {bad_key} must be rejected")

        # Unknown non-executable fields also rejected in canonical payload & builders
        p_extra = _sample_strategy_payload()
        p_extra["strategy"]["custom_unlisted"] = 123
        with self.assertRaises(ValueError):
            rs.encode_share_code(p_extra)

        with self.assertRaises(ValueError):
            rs.build_strategy_share_payload({
                "schema_version": 2, "city": "A", "track": "B",
                "nitro_policy": {}, "actions": [{"progress_gte": 10, "action": "nitro_sw"}],
                "unexpected_key": True,
            })

    def test_strategy_v2_strict_schema_boundaries(self):
        base = _sample_strategy_payload()

        def must_reject(mutator, label: str) -> None:
            doc = deepcopy(base)
            mutator(doc)
            with self.subTest(case=label):
                with self.assertRaises(ValueError):
                    rs.encode_share_code(doc)

        must_reject(lambda d: d["strategy"].__setitem__("actions", []), "empty_actions")
        must_reject(lambda d: d["strategy"].__setitem__("actions", [{"progress_gte": i % 101, "action": "nitro_sw"} for i in range(rs.MAX_ACTIONS + 1)]), "too_many_actions")
        must_reject(lambda d: d["strategy"]["actions"][0].__setitem__("action", "teleport"), "illegal_action")
        must_reject(lambda d: d["strategy"]["actions"][0].__setitem__("progress_gte", -1), "neg_progress")
        must_reject(lambda d: d["strategy"]["actions"][0].__setitem__("progress_gte", 101), "over_100_progress")
        must_reject(lambda d: d["strategy"]["actions"][0].__setitem__("progress_gte", True), "bool_progress")
        must_reject(lambda d: d["strategy"]["actions"][1].__setitem__("progress_gte", 2), "decreasing_progress")
        must_reject(lambda d: d["strategy"]["actions"][0].__setitem__("not_after", 4), "not_after_lt_progress")
        must_reject(lambda d: d["strategy"]["actions"][1].pop("target"), "tap_without_target")
        must_reject(lambda d: d["strategy"]["actions"][1].__setitem__("target", [1280, 100]), "target_x_oob")
        must_reject(lambda d: d["strategy"]["actions"][1].__setitem__("target", [100, 720]), "target_y_oob")
        must_reject(lambda d: d["strategy"]["actions"][2].__setitem__("max_duration_ms", 8001), "max_duration_oob")
        must_reject(lambda d: d["strategy"]["actions"][2].__setitem__("exit_nitro", "plasma"), "illegal_exit_nitro")
        must_reject(lambda d: d["strategy"]["actions"][0].__setitem__("id", "../escape"), "illegal_action_id")
        must_reject(lambda d: d["strategy"]["nitro_policy"].__setitem__("sw_suppress_ranges", [[50, 40]]), "inverted_suppress")
        must_reject(lambda d: d["strategy"]["nitro_policy"].__setitem__("sw_suppress_ranges", [[0, 1]] * 33), "too_many_suppress")
        must_reject(lambda d: d["strategy"]["nitro_policy"].__setitem__("fallback_nitro_interval_ms", 500), "fallback_ms_low")
        must_reject(lambda d: d["strategy"]["nitro_policy"].__setitem__("min_nitro_for_fallback", 1.5), "min_nitro_oob")
        must_reject(lambda d: d.__setitem__("event_id", 0), "zero_event_id")
        must_reject(lambda d: d.__setitem__("event_id", True), "bool_event_id")
        must_reject(lambda d: d.__setitem__("city", "A\nB"), "newline_in_city")
        must_reject(lambda d: d.__setitem__("city", "X" * 97), "city_too_long")
        must_reject(lambda d: d.__setitem__("loot", _sample_loot_payload()["loot"]), "cross_kind_loot_present")

    def test_daily_loot_strict_schema_boundaries(self):
        base = _sample_loot_payload()

        def must_reject(mutator, label: str) -> None:
            doc = deepcopy(base)
            mutator(doc)
            with self.subTest(case=label):
                with self.assertRaises(ValueError):
                    rs.encode_share_code(doc)

        must_reject(lambda d: d.pop("event_id"), "missing_event_id")
        must_reject(lambda d: d["loot"].__setitem__("actions", []), "empty_loot_actions")
        must_reject(lambda d: d["loot"].__setitem__("actions", [{"op": "nitro", "progress": 10, "ms": float(i), "xy": [100, 100]} for i in range(rs.MAX_ACTIONS + 1)]), "too_many_loot_actions")
        must_reject(lambda d: d["loot"]["actions"][1].__setitem__("op", "tap"), "illegal_loot_op")
        must_reject(lambda d: d["loot"]["actions"][1].__setitem__("duration_ms", 100), "nitro_with_duration")
        must_reject(lambda d: d["loot"]["actions"][1].__setitem__("end", [100, 100]), "nitro_with_end")
        must_reject(lambda d: d["loot"]["actions"][2].pop("duration_ms"), "hold_without_duration")
        must_reject(lambda d: d["loot"]["actions"][2].__setitem__("duration_ms", 20000), "hold_duration_oob")
        must_reject(lambda d: d["loot"]["actions"][2].__setitem__("end", [200, 200]), "hold_with_end")
        must_reject(lambda d: d["loot"]["actions"][0].pop("end"), "swipe_without_end")
        must_reject(lambda d: d["loot"]["actions"][0].__setitem__("end", [1280, 300]), "swipe_end_oob")
        must_reject(lambda d: d["loot"]["actions"][1].__setitem__("xy", [100, -1]), "xy_oob")
        must_reject(lambda d: d["loot"]["actions"][1].__setitem__("ms", 300001.0), "ms_oob")
        must_reject(lambda d: d["loot"]["actions"][2].__setitem__("ms", 1000.0), "decreasing_ms")
        must_reject(lambda d: d["loot"]["actions"][2].__setitem__("progress", 5), "decreasing_progress")
        must_reject(lambda d: d["loot"].__setitem__("route_id", "../bad"), "traversal_route_id")
        must_reject(lambda d: d["loot"].__setitem__("rating", 1738), "rating_without_variant_key")
        must_reject(lambda d: (d["loot"].__setitem__("variant_key", "ktm_bad"), d["loot"].__setitem__("rating", 99999)), "rating_oob")


class RouteShareOverrideAndResolverTests(unittest.TestCase):
    def test_plaza_fields_and_map_edits(self):
        from ma9_agent import android_host_ext as ext
        with tempfile.TemporaryDirectory() as tmp:
            data = _sample_strategy_payload()
            key = "冰火岛/地心之外"
            legacy = rs.encode_share_code(data)
            self.assertEqual(rs.decode_share_code(legacy).payload, data)
            meta = dict(track_key=key, display_name="路线甲", version="1.2", car_tag="KTM",
                        created_at="2026-12-30", lap_time_ms=45123)
            for bad in (dict(track_key="a/b"), dict(lap_time_ms=True), dict(lap_time_ms=-1),
                        dict(car_tag={}), dict(version=[]), dict(command="run")):
                with self.assertRaises(ValueError):
                    rs.encode_share_code(dict(data, meta=dict(meta, **bad)))
            original = rs.encode_share_code(dict(data, meta=meta))
            rs.import_route_share(original, ROOT, tmp)
            rs.import_route_share(original, ROOT, tmp, target_bundle="all")
            self.assertEqual(rs.export_route_override(tmp, key), original)
            rs.import_route_share(rs.encode_share_code(_sample_loot_payload()), ROOT, tmp)
            other = "沙漠迷雾/国王的复兴"
            listing = json.loads(ext.list_route_overrides_json(tmp))
            self.assertEqual(listing["count"], 2)
            first, second = listing["routes"]
            self.assertEqual(first["lap_time_ms"], 45123)
            self.assertEqual(rs.decode_share_code(first["share_code"]).payload["meta"], meta)
            self.assertEqual(json.loads(ext.export_route_override_json(tmp, key))["code"], first["share_code"])
            moved = json.loads(ext.nudge_route_override_progress_json(ROOT, tmp, key, 60))
            actions = rs.decode_share_code(moved["share_code"]).payload["strategy"]["actions"]
            self.assertEqual([a["progress_gte"] for a in actions], [65, 82, 100, 100])
            self.assertEqual((actions[0]["not_after"], actions[2]["until_progress_gte"]), (69, 100))
            self.assertEqual(rs.export_route_override(tmp, other), second["share_code"])
            self.assertTrue(json.loads(ext.remove_route_override_json(ROOT, tmp, key))["ok"])
            self.assertFalse(json.loads(ext.export_route_override_json(tmp, key))["ok"])
            moved = rs.nudge_route_override_progress(ROOT, tmp, other, -20)
            loot = rs.decode_share_code(moved["share_code"]).payload["loot"]["actions"]
            self.assertEqual([a["progress"] for a in loot], [0, 0, 10, 32, 50])
            rs.remove_route_override(ROOT, tmp, other)
            self.assertFalse((Path(tmp) / "route_overrides").exists())

    def test_season_and_loot_override_priority(self):
        from types import SimpleNamespace
        from ma9_agent.daily_loot import Loot
        from ma9_agent.engine.loot_routes import route_for_car, weekly_routes
        from ma9_agent.android_host_ext import encode_recorded_route_share_json
        pair = ("明珠港口", "东方巴黎")
        with tempfile.TemporaryDirectory() as tmp:
            season = SimpleNamespace(bundle_root=ROOT, root=Path(tmp), tape_mode=Loot.tape_mode)
            def replay():
                Loot.prepare_tracks(season)
                rules = load_loot_rules(ROOT, tmp)
                doc = weekly_routes(season.catalogue, rules)[pair]
                return route_for_car(doc, dict(vehicle_title="KTM X BOW GTX", score=1738), "loading_ocr", rules).replay
            self.assertIsNotNone(replay())
            events = json.dumps([dict(action="swipe_left", progress=12, elapsed_ms=300, source="human_sampled")])
            for track in (pair, ("大桥海湾", "喧闹铁路")):
                result = json.loads(encode_recorded_route_share_json(
                    *track, events, bundle_root=ROOT, data_root=tmp, apply_override=True))
                self.assertTrue(result["applied"])
                self.assertEqual(rs.export_route_override(tmp, "/".join(track)), result["code"])
            self.assertIsNone(replay())
            self.assertEqual(season.catalogue.get(*pair, allowed_statuses=("scouted",))["actions"][0]["progress_gte"], 12)
            code = rs.encode_share_code(_sample_loot_payload(event_id=50, city=pair[0], track=pair[1]))
            rs.import_route_share(code, ROOT, tmp)
            self.assertIsNotNone(replay())
            rs.remove_route_override(ROOT, tmp, "/".join(pair))
            self.assertIsNotNone(replay())
            self.assertEqual(rs.list_route_overrides(tmp)[0]["track"], "喧闹铁路")
            self.assertEqual(season.catalogue.bundle["tracks"][pair[0]][pair[1]],
                             load_resolved_strategies(ROOT).bundle["tracks"][pair[0]][pair[1]])

    def test_import_priority_merge_readonly_builtin_and_one_click_reset(self):
        watched_builtins = (
            ROOT / rs.LOOT_RULES_REL,
            ROOT / rs.STRATEGY_BUNDLE_RELS["all"],
            ROOT / rs.STRATEGY_BUNDLE_RELS["gauntlet"],
            ROOT / rs.STRATEGY_BUNDLE_RELS["multiplayer"],
        )
        builtin_hashes_before = {p: sha256(p.read_bytes()).hexdigest() for p in watched_builtins}

        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "sandbox"
            data_root.mkdir()

            # 0. Initially no overrides; Resolver points to ROOT builtin.
            self.assertEqual(override_status(data_root, routes=True)["pack_version"], "builtin")
            self.assertEqual(
                ResourceResolver(ROOT, data_root).resolve_resource(rs.LOOT_RULES_REL),
                (ROOT / rs.LOOT_RULES_REL).resolve(),
            )

            # 1. Import Friday Daily Loot share code (event_id=61).
            loot_code = rs.encode_share_code(_sample_loot_payload())
            imp_loot = rs.import_route_share(loot_code, ROOT, data_root)
            self.assertTrue(imp_loot["ok"])
            self.assertEqual(imp_loot["targets"], [rs.LOOT_RULES_REL])
            self.assertTrue(imp_loot["override"]["active"] and imp_loot["override"]["valid"])
            self.assertEqual(imp_loot["override"]["file_count"], 1)

            resolved_loot_path = ResourceResolver(ROOT, data_root).resolve_resource(rs.LOOT_RULES_REL)
            self.assertTrue(str(resolved_loot_path).startswith(str((data_root / "route_overrides").resolve())))
            # Untouched strategy bundle still resolves to ROOT builtin!
            self.assertEqual(
                ResourceResolver(ROOT, data_root).resolve_resource(rs.STRATEGY_BUNDLE_RELS["all"]),
                (ROOT / rs.STRATEGY_BUNDLE_RELS["all"]).resolve(),
            )

            # Runtime loot loader + daily_replay immediately activate the imported route!
            active_rules = load_loot_rules(ROOT, data_root)
            replay = daily_replay(
                {"event_id": 61, "city": "沙漠迷雾", "track": "国王的复兴", "status": "verified_live"},
                {"vehicle_title": "KTM X BOW GTX", "grade": "D", "rating": 1738},
                "loading_ocr_weekly",
                rules=active_rules,
            )
            self.assertIsNotNone(replay)
            self.assertEqual(replay.route, "daily_ktm_king_share_v1")

            # Export with data_root resolves from the active override!
            exported_ov = rs.export_route_share(ROOT, kind=rs.KIND_DAILY_LOOT, data_root=data_root, event_id=61)
            self.assertEqual(exported_ov["route_id"], "daily_ktm_king_share_v1")
            self.assertTrue(exported_ov["source_path"].startswith(str((data_root / "route_overrides").resolve())))

            # 2. Import a Daily Loot variant on event_id=45 -> preserves event_id=61 AND existing ktm_1738 variant!
            v_payload = {
                "format": rs.SHARE_FORMAT, "version": 1, "kind": rs.KIND_DAILY_LOOT,
                "event_id": 45, "city": "神山垭口", "track": "信仰之跃",
                "loot": {
                    "variant_key": "ktm_1799",
                    "route_id": "daily_ktm_leap_1799_share",
                    "vehicle_title": "KTM X BOW GTX",
                    "rating": 1799,
                    "requires_loading_ocr": True,
                    "actions": [{"op": "nitro", "progress": 10, "ms": 3400.0, "xy": [1090, 538], "anchor_ms": 3300.0}],
                },
            }
            rs.import_route_share(rs.encode_share_code(v_payload), ROOT, data_root)
            rules_v = load_loot_rules(ROOT, data_root)
            self.assertIn("61", rules_v["routes"])
            self.assertIn("ktm_1738", rules_v["routes"]["45"]["variants"])
            self.assertIn("ktm_1799", rules_v["routes"]["45"]["variants"])

            # Variant without base route must fail closed without harming active overrides
            bad_var = deepcopy(v_payload)
            bad_var["event_id"] = 999
            with self.assertRaises(ValueError):
                rs.import_route_share(rs.encode_share_code(bad_var), ROOT, data_root)
            self.assertTrue(override_status(data_root, routes=True)["active"])

            # 3. Import Strategy v2 share code for 冰火岛/地心之外 (in both all_261 and gauntlet)
            strat_code = rs.encode_share_code(_sample_strategy_payload())
            imp_strat = rs.import_route_share(strat_code, ROOT, data_root)
            self.assertTrue(imp_strat["ok"])
            self.assertEqual(set(imp_strat["targets"]), {rs.STRATEGY_BUNDLE_RELS["all"], rs.STRATEGY_BUNDLE_RELS["gauntlet"]})
            self.assertEqual(imp_strat["override"]["file_count"], 3)
            self.assertEqual(rs.route_override_status(data_root)["count"], 3)

            # Verify BOTH all_261 and gauntlet bundles validate strictly against race_strategy_schema v2!
            for rel in (rs.STRATEGY_BUNDLE_RELS["all"], rs.STRATEGY_BUNDLE_RELS["gauntlet"]):
                cat = load_resolved_strategies(ROOT, data_root, rel)
                validate_strategy_bundle_v2(cat.bundle)
                track_doc = cat.get("冰火岛", "地心之外", allowed_statuses=("verified_live",))
                self.assertIsNotNone(track_doc)
                self.assertEqual(len(track_doc["actions"]), 4)
                self.assertEqual(track_doc["actions"][0]["id"], "fork_1")

            # Duplicate track leaf under a different city fails closed and preserves overrides
            dup_city = _sample_strategy_payload()
            dup_city["city"] = "沙漠迷雾"
            with self.assertRaises(ValueError):
                rs.import_route_share(rs.encode_share_code(dup_city), ROOT, data_root)
            self.assertTrue(override_status(data_root, routes=True)["valid"])

            # 4. Tampering on disk causes ResourceResolver fallback AND blocks subsequent imports until reset
            tampered = data_root / "route_overrides" / rs.LOOT_RULES_REL
            tampered.write_text('{"schema_version": 1, "tampered": true}', encoding="utf-8")
            self.assertEqual(
                ResourceResolver(ROOT, data_root).resolve_resource(rs.LOOT_RULES_REL),
                (ROOT / rs.LOOT_RULES_REL).resolve(),
            )
            with self.assertRaises(ValueError):
                rs.import_route_share(loot_code, ROOT, data_root)

            # 5. One-click reset removes overrides & route state and restores builtin defaults
            rst = rs.reset_route_overrides(data_root)
            self.assertTrue(rst["ok"])
            self.assertFalse(rst["override"]["active"])
            self.assertTrue(rst["override"]["valid"])
            self.assertEqual(rst["override"]["pack_version"], "builtin")
            self.assertFalse((data_root / "route_overrides").exists())
            self.assertFalse((data_root / rs.ROUTE_SHARE_STATE_REL).exists())
            self.assertNotIn("61", load_loot_rules(ROOT, data_root)["routes"])

            # Clean re-import succeeds immediately after reset
            re_imp = rs.import_route_share(loot_code, ROOT, data_root)
            self.assertTrue(re_imp["ok"] and re_imp["override"]["active"])

        # Builtin read-only files must be 100% untouched byte-for-byte!
        for p, before_hash in builtin_hashes_before.items():
            self.assertEqual(sha256(p.read_bytes()).hexdigest(), before_hash, f"builtin mutated: {p}")

    def test_same_bundle_and_data_root_never_mutates_builtin_and_minimal_sandbox_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Even when data_root == bundle_root, builtin data/ stays byte-for-byte intact.
            mirror = Path(tmp) / "same_root"
            (mirror / "data/sources").mkdir(parents=True)
            loot_builtin = mirror / rs.LOOT_RULES_REL
            orig_bytes = (ROOT / rs.LOOT_RULES_REL).read_bytes()
            loot_builtin.write_bytes(orig_bytes)
            orig_hash = sha256(orig_bytes).hexdigest()

            loot_code = rs.encode_share_code(_sample_loot_payload())
            imp = rs.import_route_share(loot_code, mirror, mirror)
            self.assertTrue(imp["ok"] and imp["override"]["active"])
            self.assertEqual(sha256(loot_builtin.read_bytes()).hexdigest(), orig_hash)
            self.assertIn("61", load_loot_rules(mirror, mirror)["routes"])

            rs.reset_route_overrides(mirror)
            self.assertEqual(sha256(loot_builtin.read_bytes()).hexdigest(), orig_hash)
            self.assertNotIn("61", load_loot_rules(mirror, mirror)["routes"])

            # 2. Importing a Strategy v2 share code into an empty minimal sandbox creates a valid bundle.
            empty_bundle = Path(tmp) / "empty_bundle"
            empty_data = Path(tmp) / "empty_data"
            empty_bundle.mkdir()
            strat_code = rs.encode_share_code(_sample_strategy_payload())
            imp_min = rs.import_route_share(strat_code, empty_bundle, empty_data)
            self.assertTrue(imp_min["ok"] and imp_min["override"]["active"])
            cat = load_resolved_strategies(empty_bundle, empty_data)
            validate_strategy_bundle_v2(cat.bundle)
            self.assertEqual(cat.total_tracks, 1)
            self.assertIsNotNone(cat.get("冰火岛", "地心之外"))


class RouteShareCliTests(unittest.TestCase):
    def _run_cli(self, *args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-X", "utf8", "-B", str(ROOT / "tools/route_share.py"), *args],
            cwd=str(ROOT),
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )

    def test_cli_encode_decode_verify_import_and_reset_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            data_root = tmp_dir / "data_root"
            code_file = tmp_dir / "loot.ma9r"
            decoded_file = tmp_dir / "decoded.json"
            custom_json = tmp_dir / "custom_loot.json"

            # 1. encode from bundle (daily_loot event_id=2)
            p_enc = self._run_cli(
                "encode", "--kind", "daily_loot", "--event-id", "2",
                "--bundle-root", str(ROOT), "--author", "cli_user", "--out", str(code_file), "--json",
            )
            self.assertEqual(p_enc.returncode, 0, p_enc.stderr)
            enc_res = json.loads(p_enc.stdout)
            self.assertTrue(enc_res["ok"] and enc_res["code"].startswith(rs.SHARE_PREFIX))
            self.assertEqual((enc_res["kind"], enc_res["event_id"]), (rs.KIND_DAILY_LOOT, 2))
            self.assertEqual(code_file.read_text("utf-8").strip(), enc_res["code"])

            # 2. encode from standalone JSON file (custom Friday loot route)
            custom_json.write_text(json.dumps(_sample_loot_payload(), ensure_ascii=False), encoding="utf-8")
            p_enc2 = self._run_cli("encode", "--input", str(custom_json))
            self.assertEqual(p_enc2.returncode, 0, p_enc2.stderr)
            friday_code = p_enc2.stdout.strip()
            self.assertTrue(friday_code.startswith(rs.SHARE_PREFIX))

            # 3. decode via stdin and write to --out
            p_dec = self._run_cli("decode", "-", "--payload-only", "--out", str(decoded_file), stdin_text=friday_code)
            self.assertEqual(p_dec.returncode, 0, p_dec.stderr)
            decoded_payload = json.loads(decoded_file.read_text("utf-8"))
            self.assertEqual(decoded_payload["event_id"], 61)
            self.assertEqual(decoded_payload["loot"]["route_id"], "daily_ktm_king_share_v1")

            # 4. verify valid + expected checks (exit 0) and tampered/mismatched (exit 1)
            p_ver_ok = self._run_cli(
                "verify", "--code-file", str(code_file),
                "--expected-sha256", enc_res["sha256"],
                "--expected-kind", rs.KIND_DAILY_LOOT,
                "--expected-event-id", "2",
                "--json",
            )
            self.assertEqual(p_ver_ok.returncode, 0, p_ver_ok.stderr)
            self.assertTrue(json.loads(p_ver_ok.stdout)["ok"])

            p_ver_bad = self._run_cli("verify", friday_code[:-1] + ("A" if friday_code[-1] != "A" else "B"), "--json")
            self.assertEqual(p_ver_bad.returncode, 1)
            self.assertFalse(json.loads(p_ver_bad.stdout)["ok"])

            # 5. import into isolated data_root -> active in ResourceResolver + load_loot_rules
            p_imp = self._run_cli(
                "import", friday_code, "--bundle-root", str(ROOT), "--data-root", str(data_root), "--json"
            )
            self.assertEqual(p_imp.returncode, 0, p_imp.stderr)
            imp_res = json.loads(p_imp.stdout)
            self.assertTrue(imp_res["ok"] and imp_res["override"]["active"])
            self.assertIn("61", load_loot_rules(ROOT, data_root)["routes"])

            # Reject illegal code on import (exit 1) while preserving active override
            p_imp_bad = self._run_cli("import", "MA9R1:invalid", "--bundle-root", str(ROOT), "--data-root", str(data_root))
            self.assertEqual(p_imp_bad.returncode, 1)
            self.assertTrue(override_status(data_root, routes=True)["active"])

            listed = self._run_cli("list", "--data-root", str(data_root), "--json")
            key = json.loads(listed.stdout)["routes"][0]["track_key"]
            removed = self._run_cli("remove", "--data-root", str(data_root), "--track-key", key, "--json")
            self.assertTrue(json.loads(removed.stdout)["ok"])
            self.assertFalse(rs.list_route_overrides(data_root))
            rs.import_route_share(friday_code, ROOT, data_root)

            # 6. reset -> restores builtin defaults
            p_rst = self._run_cli("reset", "--data-root", str(data_root), "--json")
            self.assertEqual(p_rst.returncode, 0, p_rst.stderr)
            rst_res = json.loads(p_rst.stdout)
            self.assertTrue(rst_res["ok"])
            self.assertFalse(rst_res["override"]["active"])
            self.assertEqual(rst_res["override"]["pack_version"], "builtin")
            self.assertNotIn("61", load_loot_rules(ROOT, data_root)["routes"])

            # 7. Strategy v2 bundle export (--city/--track/--strategy-source), standalone track JSON, and variant export
            p_v2 = self._run_cli(
                "encode", "--kind", "strategy_v2", "--strategy-source", "gauntlet",
                "--city", "冰火岛", "--track", "地心之外", "--bundle-root", str(ROOT), "--json",
            )
            self.assertEqual(p_v2.returncode, 0, p_v2.stderr)
            v2_res = json.loads(p_v2.stdout)
            self.assertEqual((v2_res["kind"], v2_res["event_id"]), (rs.KIND_STRATEGY_V2, 530))

            p_var = self._run_cli(
                "encode", "--kind", "daily_loot", "--event-id", "45", "--variant", "ktm_1738",
                "--bundle-root", str(ROOT), "--json",
            )
            self.assertEqual(p_var.returncode, 0, p_var.stderr)
            var_res = json.loads(p_var.stdout)
            self.assertEqual((var_res["event_id"], var_res["variant_key"]), (45, "ktm_1738"))

            raw_track_file = tmp_dir / "track_v2.json"
            raw_track_file.write_text(json.dumps({
                "schema_version": 2, "city": "冰火岛", "track": "地心之外", "event_id": 530,
                "nitro_policy": {"auto_sw": True, "auto_perfect_blue": True},
                "actions": [{"progress_gte": 10, "action": "nitro_sw"}],
            }, ensure_ascii=False), encoding="utf-8")
            p_raw = self._run_cli("encode", "--input", str(raw_track_file), "--json")
            self.assertEqual(p_raw.returncode, 0, p_raw.stderr)
            self.assertEqual(json.loads(p_raw.stdout)["kind"], rs.KIND_STRATEGY_V2)

            # Standalone JSON with executable field must fail with exit 1
            evil_file = tmp_dir / "evil.json"
            evil_file.write_text(json.dumps({
                "schema_version": 2, "city": "A", "track": "B", "exec": "pwn()",
                "nitro_policy": {}, "actions": [{"progress_gte": 5, "action": "nitro_sw"}],
            }), encoding="utf-8")
            p_evil = self._run_cli("encode", "--input", str(evil_file))
            self.assertEqual(p_evil.returncode, 1)


class AndroidHostExtRouteShareTests(unittest.TestCase):
    def test_copy_latest_effective_route_reimports_into_fresh_sandbox_without_source_or_author(self):
        from ma9_agent import android_host_ext as ext
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "phone"
            def copy():
                return json.loads(ext.export_current_route_share_json(ROOT, root))
            self.assertFalse(copy()["ok"])
            self.assertFalse(root.exists())
            for index, payload in enumerate((_sample_strategy_payload(), _sample_loot_payload())):
                code = rs.encode_share_code(payload)
                self.assertTrue(json.loads(ext.import_route_share_code_json(ROOT, root, code))["ok"])
                files = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
                copied = copy()
                self.assertEqual(set(copied), {"ok", "code", "title"})
                self.assertEqual(copied["title"], payload["track"])
                decoded = rs.decode_share_code(copied["code"])
                self.assertEqual(decoded.kind, payload["kind"])
                self.assertNotIn("meta", decoded.payload)
                body = "loot" if decoded.kind == rs.KIND_DAILY_LOOT else "strategy"
                self.assertEqual(decoded.payload[body]["actions"], rs.decode_share_code(code).payload[body]["actions"])
                self.assertEqual(files, {p: p.read_bytes() for p in root.rglob("*") if p.is_file()})
                other = Path(tmp) / f"receiver-{index}"
                rs.import_route_share(copied["code"], ROOT, other)
                self.assertEqual(rs.export_current_route_share(ROOT, other)["code"], copied["code"])
            rs.reset_route_overrides(root)
            self.assertFalse(copy()["ok"])
            self.assertNotIn("code", copy())

    def test_copy_uses_specific_bundle_and_preserves_daily_vehicle_variant(self):
        with tempfile.TemporaryDirectory() as tmp:
            imported = rs.import_route_share(rs.encode_share_code(_sample_strategy_payload()), ROOT, tmp,
                                             target_bundle="multiplayer")
            result = rs.export_current_route_share(ROOT, tmp)
            self.assertEqual(Path(result["source_path"]), Path(tmp).resolve() / "route_overrides" / imported["targets"][0])
            self.assertEqual(imported["targets"], [rs.STRATEGY_BUNDLE_RELS["multiplayer"]])
            original = rs.export_route_share(ROOT, kind=rs.KIND_DAILY_LOOT, event_id=45, variant_key="ktm_1738")
            rs.import_route_share(original["code"], ROOT, tmp)
            copied = rs.export_current_route_share(ROOT, tmp)
            self.assertEqual(copied["variant_key"], "ktm_1738")
            self.assertEqual(copied["code"], original["code"])

    def test_copy_refuses_unrelated_rule_pack_invalid_state_or_damaged_override(self):
        from ma9_agent import android_host_ext as ext
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rs.import_route_share(rs.encode_share_code(_sample_loot_payload()), ROOT, root)
            state = root / rs.ROUTE_SHARE_STATE_REL
            original = state.read_bytes()
            def reject():
                data = json.loads(ext.export_current_route_share_json(ROOT, root))
                self.assertFalse(data["ok"])
                self.assertNotIn("code", data)
                self.assertNotIn(str(tmp), data["message_zh"])
            for key, value in (("pack_version", "new"), ("routes", ["malformed"])):
                state.write_text(json.dumps(dict(json.loads(original), **{key: value})), encoding="utf-8")
                reject()
            for key, value in (("targets", ["../not-a-rule"]), ("event_id", 45), ("city", "另一城市")):
                changed = json.loads(original)
                changed["routes"][-1][key] = value
                state.write_text(json.dumps(changed), encoding="utf-8")
                reject()
            state.write_bytes(original)
            (root / "route_overrides" / rs.LOOT_RULES_REL).write_bytes(b"{}")
            reject()

    """Test Android Chaquopy JSON endpoints for MA9R1 clipboard import, status, and reset."""

    def test_host_ext_import_status_errors_and_reset(self):
        from ma9_agent import android_host_ext

        forbidden = ("SHA-256", "base64", "zlib", "schema", "JSON", "fail-closed", "strategy_v2", "daily_loot")
        with tempfile.TemporaryDirectory() as tmp:
            d_root = Path(tmp) / "data"
            d_root.mkdir()

            st0 = json.loads(android_host_ext.get_route_share_status_json(d_root))
            self.assertTrue(st0["ok"])
            self.assertFalse(st0["active"])
            self.assertEqual((st0["strategy_tracks"], st0["loot_routes"]), (0, 0))
            self.assertIn("内置默认路线", st0["status_zh"])

            # Empty input rejected cleanly with plain Chinese hint
            empty_res = json.loads(android_host_ext.import_route_share_code_json(ROOT, d_root, "   "))
            self.assertFalse(empty_res["ok"])
            self.assertIn("MA9R1:", empty_res["message_zh"])
            for term in forbidden:
                self.assertNotIn(term, empty_res["message_zh"])

            # Import Strategy v2 + Daily Loot share codes
            s_code = rs.encode_share_code(_sample_strategy_payload())
            l_code = rs.encode_share_code(_sample_loot_payload())

            res_s = json.loads(android_host_ext.import_route_share_code_json(ROOT, d_root, s_code))
            self.assertTrue(res_s["ok"], res_s)
            self.assertIn("冰火岛", res_s["message_zh"])
            self.assertEqual(res_s["status"]["strategy_tracks"], 1)
            self.assertEqual(res_s["status"]["loot_routes"], 0)
            self.assertIn("覆写赛道 1 条", res_s["status"]["status_zh"])

            res_l = json.loads(android_host_ext.import_route_share_code_json(ROOT, d_root, l_code))
            self.assertTrue(res_l["ok"], res_l)
            self.assertIn("战利品路线", res_l["message_zh"])
            self.assertEqual((res_l["status"]["strategy_tracks"], res_l["status"]["loot_routes"]), (1, 1))
            self.assertIn("覆写赛道 1 条 · 战利品路线 1 条", res_l["status"]["status_zh"])
            for term in forbidden:
                self.assertNotIn(term, res_l["message_zh"] + res_l["status"]["status_zh"])

            # Tampered code fails closed with friendly message and preserves overrides
            tampered = s_code[:-1] + ("A" if s_code[-1] != "A" else "B")
            res_bad = json.loads(android_host_ext.import_route_share_code_json(ROOT, d_root, tampered))
            self.assertFalse(res_bad["ok"])
            self.assertEqual((res_bad["status"]["strategy_tracks"], res_bad["status"]["loot_routes"]), (1, 1))
            for term in forbidden:
                self.assertNotIn(term, res_bad["message_zh"])

            # Reset restores builtin default
            res_rst = json.loads(android_host_ext.reset_route_share_json(d_root))
            self.assertTrue(res_rst["ok"])
            self.assertFalse(res_rst["status"]["active"])
            self.assertEqual((res_rst["status"]["strategy_tracks"], res_rst["status"]["loot_routes"]), (0, 0))
            self.assertIn("内置默认路线", res_rst["status"]["status_zh"])


if __name__ == "__main__":
    unittest.main()
