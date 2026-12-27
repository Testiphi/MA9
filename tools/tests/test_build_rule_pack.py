"""End-to-end and fail-closed security tests for `tools/build_rule_pack.py`."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "agent") not in sys.path:
    sys.path.insert(0, str(ROOT / "agent"))

from tools import build_rule_pack as brp
from ma9_agent.engine.resource_pack import (
    ResourceResolver,
    install_override_pack,
    override_status,
)
from ma9_agent.engine.resource_updater import (
    import_local_override_pack,
    pull_online_override_pack,
)


class BuildRulePackEndToEndTests(unittest.TestCase):
    def test_default_build_reproducible_zip_and_latest_manifest_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            out1 = Path(tmp) / "run1"
            out2 = Path(tmp) / "run2"
            stamp = "2026-12-26T00:00:00+00:00"

            res1 = brp.build_rule_pack(
                repo_root=ROOT,
                out_dir=out1,
                pack_version="2026.12.26-r1",
                created_at=stamp,
                notes="Season refresh test",
            )
            res2 = brp.build_rule_pack(
                repo_root=ROOT,
                out_dir=out2,
                pack_version="2026.12.26-r1",
                created_at=stamp,
                notes="Season refresh test",
            )
            self.assertTrue(res1["ok"] and res2["ok"])
            self.assertEqual(res1["pack_sha256"], res2["pack_sha256"])
            self.assertEqual(res1["pack_size"], res2["pack_size"])
            self.assertGreaterEqual(res1["file_count"], 10)
            self.assertIn("data/sources/daily_loot_rules.json", res1["files"])
            self.assertIn("data/generated/all_261_strategies_v2.json", res1["files"])
            self.assertIn("data/generated/gauntlet_strategies_v2.json", res1["files"])
            self.assertIn("data/sources/mp_car_selection_strategy.json", res1["files"])

            # Verify zero personal/code/binary/non-whitelist entries exist inside the ZIP.
            pack_path = Path(res1["pack_path"])
            latest_path = Path(res1["manifest_path"])
            with zipfile.ZipFile(pack_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("manifest.json", names)
                for name in names:
                    if name == "manifest.json":
                        continue
                    self.assertTrue(name.endswith((".json", ".png", ".txt")), name)
                    self.assertNotIn("user_garage_catalog_overlay.json", name)
                    self.assertNotIn("multiplayer_profile.json", name)
                    self.assertFalse(name.startswith(("config/", "agent/", "android/", "debug/")))

            latest = json.loads(latest_path.read_text(encoding="utf-8"))
            self.assertEqual(latest["schema_version"], 1)
            self.assertEqual(latest["pack_version"], "2026.12.26-r1")
            self.assertEqual(latest["pack_sha256"], sha256(pack_path.read_bytes()).hexdigest())
            self.assertEqual(latest["pack_size"], pack_path.stat().st_size)
            self.assertEqual(latest["min_app_version"], brp.detect_min_app_version(ROOT))
            self.assertEqual(latest["file_count"], len(latest["files"]))
            self.assertEqual(latest["notes"], "Season refresh test")
            self.assertTrue(latest["pack_url"].startswith("https://racepick.cn/ma9-rules/"))

            # Verify both resource_pack.py and resource_updater.py load the built .ma9p cleanly.
            data_rp = Path(tmp) / "data_rp"
            st_rp = install_override_pack(pack_path, data_rp)
            self.assertTrue(st_rp["active"] and st_rp["valid"])
            self.assertEqual(st_rp["pack_version"], "2026.12.26-r1")
            self.assertEqual(st_rp["file_count"], res1["file_count"])
            resolved_loot = ResourceResolver(ROOT, data_rp).resolve_resource("data/sources/daily_loot_rules.json")
            self.assertTrue(str(resolved_loot).startswith(str((data_rp / "overrides").resolve())))

            data_local = Path(tmp) / "data_local"
            compatible_version = f"{latest['min_app_version']}-beta"
            st_local = import_local_override_pack(
                pack_path,
                data_local,
                expected_sha256=res1["pack_sha256"],
                app_version=compatible_version,
            )
            self.assertTrue(st_local["active"] and st_local["valid"])
            self.assertEqual(st_local["pack_version"], "2026.12.26-r1")

            # Online pull using generated latest.json + .ma9p bytes + ETag 304 caching.
            data_online = Path(tmp) / "data_online"
            latest_bytes = latest_path.read_bytes()
            pack_bytes = pack_path.read_bytes()

            def fake_fetch(url, *, etag=None, max_bytes=0, timeout=8.0):
                if url.endswith("latest.json"):
                    if etag == '"tag-r1"':
                        return 304, etag, b""
                    return 200, '"tag-r1"', latest_bytes
                if url == latest["pack_url"]:
                    return 200, None, pack_bytes
                raise AssertionError(f"unexpected url: {url}")

            pulled = pull_online_override_pack(
                data_online,
                url="https://mirror.example.com/ma9/latest.json",
                app_version=compatible_version,
                fetch_fn=fake_fetch,
            )
            self.assertTrue(pulled["ok"] and pulled["updated"], pulled)
            self.assertEqual(pulled["status"]["pack_version"], "2026.12.26-r1")
            self.assertEqual(pulled["status"]["file_count"], res1["file_count"])

            cached = pull_online_override_pack(
                data_online,
                url="https://mirror.example.com/ma9/latest.json",
                app_version=compatible_version,
                fetch_fn=fake_fetch,
            )
            self.assertTrue(cached["ok"] and not cached["updated"])

            # Incompatible old app_version must be rejected fail-closed!
            data_old_app = Path(tmp) / "data_old_app"
            rejected_ver = pull_online_override_pack(
                data_old_app,
                url="https://mirror.example.com/ma9/latest.json",
                app_version="0.0.9-beta",
                fetch_fn=fake_fetch,
            )
            self.assertFalse(rejected_ver["ok"])
            self.assertFalse(override_status(data_old_app)["active"])
            with self.assertRaises(ValueError):
                import_local_override_pack(pack_path, data_old_app, app_version="0.0.9")

    def test_ma9p_binary_format_build_verify_and_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = brp.build_rule_pack(
                repo_root=ROOT,
                out_dir=Path(tmp) / "bin",
                pack_version="2026.12.26-bin1",
                files=["data/sources/daily_loot_rules.json", "data/sources/mp_car_selection_strategy.json"],
                archive_format="ma9p",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["archive_format"], "ma9p")
            pack_path = Path(res["pack_path"])
            self.assertEqual(pack_path.read_bytes()[:4], b"MA9P")

            ver = brp.verify_rule_pack(
                pack_path,
                manifest_path=res["manifest_path"],
                app_version="0.5.76",
                sandbox_test=True,
            )
            self.assertTrue(ver["ok"] and ver["sandbox_verified"], ver)

    def test_rejects_forbidden_executable_and_personal_inputs_at_build_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_repo = Path(tmp) / "repo"
            (fake_repo / "data/sources").mkdir(parents=True)
            (fake_repo / "data/generated").mkdir(parents=True)
            (fake_repo / "config").mkdir(parents=True)
            (fake_repo / "data/sources/daily_loot_rules.json").write_bytes(
                (ROOT / "data/sources/daily_loot_rules.json").read_bytes()
            )
            (fake_repo / "data/sources/evil.py").write_text("print('pwn')", encoding="utf-8")
            (fake_repo / "data/sources/lib.so").write_bytes(b"\x7fELF" + b"\x00" * 64)
            (fake_repo / "data/sources/model.onnx").write_bytes(b"ONNX" + b"\x00" * 64)
            (fake_repo / "data/sources/run.exe").write_bytes(b"MZ" + b"\x00" * 64)
            (fake_repo / "data/generated/user_garage_catalog_overlay.json").write_text(
                '{"user": "secret"}', encoding="utf-8"
            )
            (fake_repo / "data/multiplayer_profile.json").write_text('{"schema_version": 1}', encoding="utf-8")
            (fake_repo / "config/garage.json").write_text('{"owned": []}', encoding="utf-8")

            for bad_rel in (
                "data/sources/evil.py",
                "data/sources/lib.so",
                "data/sources/model.onnx",
                "data/sources/run.exe",
                "data/generated/user_garage_catalog_overlay.json",
                "data/multiplayer_profile.json",
                "config/garage.json",
                "../outside.json",
            ):
                with self.subTest(bad_rel=bad_rel):
                    with self.assertRaises(ValueError):
                        brp.build_rule_pack(
                            repo_root=fake_repo,
                            out_dir=Path(tmp) / "out",
                            pack_version="2026.12.26-bad",
                            files=["data/sources/daily_loot_rules.json", bad_rel],
                        )

    def test_single_byte_tamper_and_smuggled_py_fail_closed_across_all_verifiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "good"
            res = brp.build_rule_pack(
                repo_root=ROOT,
                out_dir=out,
                pack_version="2026.12.26-v1",
                files=[
                    "data/sources/daily_loot_rules.json",
                    "data/sources/mp_car_selection_strategy.json",
                ],
                include=["assets/resource/image/daily_loot/hub_zero.png"],
            )
            pack_path = Path(res["pack_path"])
            latest_path = Path(res["manifest_path"])
            good_bytes = pack_path.read_bytes()
            latest_bytes = latest_path.read_bytes()
            latest_doc = json.loads(latest_bytes.decode("utf-8"))

            # Pre-install good v1 into a sandbox to ensure failed attacks never damage active overrides.
            data_root = Path(tmp) / "sandbox"
            st0 = install_override_pack(pack_path, data_root)
            self.assertEqual((st0["active"], st0["pack_version"], st0["file_count"]), (True, "2026.12.26-v1", 3))

            # 1. Single-byte mutations across header, payload, central dir, EOCD, and +1 appended byte.
            # Remote manifest advertises a newer v2 so pull_online_override_pack actually fetches & verifies it.
            v2_manifest_bytes = json.dumps({**latest_doc, "pack_version": "2026.12.26-v2"}).encode("utf-8")
            positions = [0, 3, len(good_bytes) // 3, len(good_bytes) // 2, len(good_bytes) - 10, len(good_bytes) - 1]
            for pos in positions:
                mutated = bytearray(good_bytes)
                mutated[pos] ^= 0x01
                tampered_path = Path(tmp) / f"tamper_{pos}.ma9p"
                tampered_path.write_bytes(mutated)

                ver = brp.verify_rule_pack(tampered_path, manifest_path=latest_path)
                self.assertFalse(ver["ok"], f"byte flip at {pos} must fail verify_rule_pack")

                pulled = pull_online_override_pack(
                    data_root,
                    url="https://mirror.example.com/latest_v2.json",
                    fetch_fn=lambda u, m=bytes(mutated), **kw: (
                        200, None, v2_manifest_bytes if u.endswith(".json") else m
                    ),
                )
                self.assertFalse(pulled["ok"], f"byte flip at {pos} must fail online pull")

            # Appended 1 trailing byte must ALSO be rejected even without latest.json!
            appended = Path(tmp) / "trailing.ma9p"
            appended.write_bytes(good_bytes + b"\x00")
            self.assertFalse(brp.verify_rule_pack(appended)["ok"])
            with self.assertRaises(ValueError):
                install_override_pack(appended, data_root)
            with self.assertRaises(ValueError):
                import_local_override_pack(appended, data_root)

            # Corrupt payload byte inside compressed member fails direct install_override_pack without manifest!
            with zipfile.ZipFile(pack_path, "r") as zf:
                loot_info = zf.getinfo("data/sources/daily_loot_rules.json")
                payload_offset = loot_info.header_offset + 64
            payload_corrupt = bytearray(good_bytes)
            payload_corrupt[payload_offset] ^= 0xFF
            corrupt_path = Path(tmp) / "payload_corrupt.ma9p"
            corrupt_path.write_bytes(payload_corrupt)
            self.assertFalse(brp.verify_rule_pack(corrupt_path)["ok"])
            with self.assertRaises(ValueError):
                install_override_pack(corrupt_path, data_root)

            # 2. Smuggled .py file (both unlisted AND declared in manifest.json) is 100% rejected!
            for declared in (False, True):
                smuggled_path = Path(tmp) / f"smuggled_{declared}.ma9p"
                with zipfile.ZipFile(pack_path, "r") as src_zf, zipfile.ZipFile(smuggled_path, "w") as dst_zf:
                    for item in src_zf.infolist():
                        raw = src_zf.read(item)
                        if item.filename == "manifest.json" and declared:
                            m = json.loads(raw.decode("utf-8"))
                            py_raw = b"import os; os.system('echo pwn')\n"
                            m["files"]["data/sources/hook.py"] = {
                                "sha256": sha256(py_raw).hexdigest(),
                                "size": len(py_raw),
                            }
                            raw = json.dumps(m).encode("utf-8")
                        dst_zf.writestr(item.filename, raw)
                    dst_zf.writestr("data/sources/hook.py", b"import os; os.system('echo pwn')\n")

                self.assertFalse(brp.verify_rule_pack(smuggled_path)["ok"])
                with self.assertRaises(ValueError):
                    install_override_pack(smuggled_path, data_root)
                with self.assertRaises(ValueError):
                    import_local_override_pack(smuggled_path, data_root)

            # 3. Manifest files-map mismatch (even if pack_sha256 matches) is rejected!
            bad_latest = dict(latest_doc)
            bad_latest["files"] = {
                k: ({**v, "sha256": "0" * 64} if k.endswith("daily_loot_rules.json") else v)
                for k, v in latest_doc["files"].items()
            }
            bad_latest_path = Path(tmp) / "bad_latest.json"
            bad_latest_path.write_text(json.dumps(bad_latest), encoding="utf-8")
            self.assertFalse(brp.verify_rule_pack(pack_path, manifest_path=bad_latest_path)["ok"])
            bad_pull = pull_online_override_pack(
                data_root,
                url="https://mirror.example.com/bad_latest.json",
                fetch_fn=lambda u, **kw: (
                    200, None,
                    json.dumps({**bad_latest, "pack_version": "2026.12.26-v3"}).encode("utf-8")
                    if u.endswith(".json") else good_bytes
                ),
            )
            self.assertFalse(bad_pull["ok"])

            # Original valid v1 override must remain 100% intact after all attack attempts!
            st_after = override_status(data_root)
            self.assertEqual((st_after["active"], st_after["valid"], st_after["pack_version"], st_after["file_count"]),
                             (True, True, "2026.12.26-v1", 3))

    def test_diff_detects_file_changes_and_semantic_strategy_and_loot_upgrades(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo1 = Path(tmp) / "repo1"
            repo2 = Path(tmp) / "repo2"
            for r in (repo1, repo2):
                (r / "data/sources").mkdir(parents=True)
                (r / "data/generated").mkdir(parents=True)
                (r / "assets/resource/image/daily_loot").mkdir(parents=True)
                for rel in (
                    "data/sources/daily_loot_rules.json",
                    "data/sources/mp_car_selection_strategy.json",
                    "data/generated/gauntlet_strategies_v2.json",
                ):
                    (r / rel).write_bytes((ROOT / rel).read_bytes())
                (r / "assets/resource/image/daily_loot/hub_zero.png").write_bytes(
                    (ROOT / "assets/resource/image/daily_loot/hub_zero.png").read_bytes()
                )

            # In repo2: promote 高地穿梭/高原峡谷 to verified_live + add Saturday route 23 in daily_loot_rules.json.
            g_doc = json.loads((repo2 / "data/generated/gauntlet_strategies_v2.json").read_text("utf-8"))
            g_doc["tracks"]["高地穿梭"]["高原峡谷"]["status"] = "verified_live"
            (repo2 / "data/generated/gauntlet_strategies_v2.json").write_text(
                json.dumps(g_doc, ensure_ascii=False), encoding="utf-8"
            )
            loot_doc = json.loads((repo2 / "data/sources/daily_loot_rules.json").read_text("utf-8"))
            loot_doc["routes"]["23"] = {
                "event_id": 23,
                "city": "高地穿梭",
                "track": "高原峡谷",
                "route_id": "daily_ktm_rocky_v1",
                "reason_prefix": "rocky",
                "actions": [{"op": "nitro", "progress": 5, "ms": 2000, "xy": [1070, 539], "anchor_ms": 1900}],
            }
            (repo2 / "data/sources/daily_loot_rules.json").write_text(
                json.dumps(loot_doc, ensure_ascii=False), encoding="utf-8"
            )

            p1 = brp.build_rule_pack(
                repo_root=repo1,
                out_dir=Path(tmp) / "out1",
                pack_version="2026.12.26-r1",
                files=[
                    "data/sources/daily_loot_rules.json",
                    "data/sources/mp_car_selection_strategy.json",
                    "data/generated/gauntlet_strategies_v2.json",
                ],
            )
            p2 = brp.build_rule_pack(
                repo_root=repo2,
                out_dir=Path(tmp) / "out2",
                pack_version="2026.12.26-r2",
                files=[
                    "data/sources/daily_loot_rules.json",
                    "data/generated/gauntlet_strategies_v2.json",
                    "assets/resource/image/daily_loot/hub_zero.png",
                ],
            )

            diff = brp.diff_rule_packs(p1["pack_path"], p2["pack_path"])
            self.assertTrue(diff["has_changes"])
            self.assertEqual([a["path"] for a in diff["added"]], ["resource/image/daily_loot/hub_zero.png"])
            self.assertEqual([r["path"] for r in diff["removed"]], ["data/sources/mp_car_selection_strategy.json"])
            mod_by_path = {m["path"]: m for m in diff["modified"]}
            self.assertEqual(
                mod_by_path["data/generated/gauntlet_strategies_v2.json"]["semantic"]["promoted_to_verified_live"],
                ["高地穿梭/高原峡谷"],
            )
            self.assertEqual(
                mod_by_path["data/sources/daily_loot_rules.json"]["semantic"]["added_routes"],
                ["23"],
            )

            # Also verify diff works on latest.json manifests directly.
            m_diff = brp.diff_rule_packs(p1["manifest_path"], p2["manifest_path"])
            self.assertTrue(m_diff["has_changes"])
            self.assertEqual(len(m_diff["modified"]), 2)

    def test_cli_subcommands_exit_codes_and_json_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "cli_out"
            cmd_build = [
                sys.executable, "-X", "utf8", "-B", str(ROOT / "tools/build_rule_pack.py"),
                "build", "--version", "2026.12.26-cli1", "--out-dir", str(out_dir),
                "--files", "data/sources/daily_loot_rules.json", "data/sources/mp_car_selection_strategy.json",
                "--json",
            ]
            r_build = subprocess.run(cmd_build, capture_output=True, text=True, timeout=30)
            self.assertEqual(r_build.returncode, 0, r_build.stderr)
            b_doc = json.loads(r_build.stdout)
            self.assertTrue(b_doc["ok"])

            cmd_verify = [
                sys.executable, "-X", "utf8", "-B", str(ROOT / "tools/build_rule_pack.py"),
                "verify", b_doc["pack_path"], "--manifest", b_doc["manifest_path"],
                "--app-version", "0.5.76", "--sandbox-test", "--json",
            ]
            r_ver = subprocess.run(cmd_verify, capture_output=True, text=True, timeout=30)
            self.assertEqual(r_ver.returncode, 0, r_ver.stderr)
            v_doc = json.loads(r_ver.stdout)
            self.assertTrue(v_doc["ok"] and v_doc["sandbox_verified"])

            cmd_diff = [
                sys.executable, "-X", "utf8", "-B", str(ROOT / "tools/build_rule_pack.py"),
                "diff", b_doc["pack_path"], b_doc["pack_path"], "--json",
            ]
            r_diff = subprocess.run(cmd_diff, capture_output=True, text=True, timeout=30)
            self.assertEqual(r_diff.returncode, 0, r_diff.stderr)
            self.assertFalse(json.loads(r_diff.stdout)["has_changes"])

            # Corrupting 1 byte causes CLI verify to exit non-zero (fail-closed).
            bad_pack = Path(tmp) / "bad.ma9p"
            raw = bytearray(Path(b_doc["pack_path"]).read_bytes())
            raw[-5] ^= 0xAA
            bad_pack.write_bytes(raw)
            r_bad = subprocess.run(
                [sys.executable, "-X", "utf8", "-B", str(ROOT / "tools/build_rule_pack.py"),
                 "verify", str(bad_pack), "--manifest", b_doc["manifest_path"], "--json"],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r_bad.returncode, 1)
            self.assertFalse(json.loads(r_bad.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
