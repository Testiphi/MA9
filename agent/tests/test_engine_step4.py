"""Unit, security, and UI density tests for Step 4:
1. 8-channel (9 real packages) mainland whitelist & exclusion of international packages;
2. Dual-channel pure-data rule updater (HTTPS manifest/direct pull + offline .ma9p/.zip + reset);
3. De-AI Light/Dark/System UI & strict no-jargon / concise diagnostic copy constraints;
4. Non-root Android Accessibility continuous single-touch live driving gate & Chaquopy helpers.
"""
from __future__ import annotations

from hashlib import sha256
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from ma9_agent import android_host_ext, game_client
from ma9_agent.android_host import AndroidHostSession
from ma9_agent.dashboard_ui import DASHBOARD_HTML
from ma9_agent.engine.bridge import BridgeSummary
from ma9_agent.engine.campaign import Report
from ma9_agent.engine.dashboard_data import build_dashboard_snapshot
from ma9_agent.engine.ledger import UNRESOLVED, StartLedger
from ma9_agent.engine.resource_pack import build_override_pack, override_status
from ma9_agent.engine.resource_updater import (
    import_local_override_pack,
    pull_online_override_pack,
    reset_override_pack,
    rule_pack_panel_status,
    save_rule_update_url,
    validate_https_rule_url,
)

ROOT = Path(__file__).resolve().parents[2]

EXPECTED_12_PACKAGES = {
    "com.aligames.kuang.kybc.huawei": ("华为", ".MainActivity"),
    "com.aligames.kuang.kybc.nearme.gamecenter": ("OPPO", ".MainActivity"),
    "com.aligames.kuang.kybc.mi": ("小米", ".MainActivity"),
    "com.aligames.kuang.kybc.vivo": ("Vivo", ".MainActivity"),
    "com.aligames.kuang.kybd": ("TapTap", "com.aligames.kuang.kybc.tap.MainActivity"),
    "com.aligames.kuang.kybc.tap": ("TapTap官包", ".MainActivity"),
    "com.aligames.kuang.kybc.aligames": ("九游官包", ".MainActivity"),
    "com.aligames.kuang.kybc.aligamet": ("九游", "com.aligames.kuang.kybc.aligames.MainActivity"),
    "com.tencent.tmgp.aligames.kybc": ("应用宝", ".MainActivity"),
    "com.aligames.kuang.kybc.m4399": ("4399", ".CustomSplashActivity"),
    "com.aligames.kuang.kybc.bilibili": ("B服官包", ".MainActivity"),
    "com.aligames.kuang.kybc.bilibilj": ("B服共存", "com.aligames.kuang.kybc.bilibili.MainActivity"),
}

FORBIDDEN_UI_JARGON = (
    "Policy(3",
    "fail-closed",
    "PP-OCRv5",
    "english_v4",
    "SHA-256",
    "127.0.0.1",
    "starts.jsonl",
    "state:",
    "未决事务锁",
    "未决发车锁",
)


class Step4ChannelAndUpdaterTests(unittest.TestCase):
    def test_exact_12_mainland_packages_and_international_exclusion(self):
        by_pkg = {pkg: (name, act) for name, (pkg, act) in game_client.CLIENTS.items()}
        self.assertEqual(by_pkg, EXPECTED_12_PACKAGES)
        for intl in (
            "com.gameloft.android.ANMP.GloftA9HM",
            "com.gameloft.android.ANMP.GloftA9SS",
            "com.gameloft.android.ANMP.GloftAKAS",
        ):
            self.assertNotIn(intl, game_client.CHANNEL_BY_PACKAGE)

        # 4399 allows both .CustomSplashActivity and .MainActivity in foreground
        m4399_fg = game_client.foreground_components(
            "com.aligames.kuang.kybc.m4399", ".CustomSplashActivity"
        )
        self.assertEqual(
            m4399_fg,
            frozenset({
                "com.aligames.kuang.kybc.m4399/com.aligames.kuang.kybc.m4399.CustomSplashActivity",
                "com.aligames.kuang.kybc.m4399/com.aligames.kuang.kybc.m4399.MainActivity",
            }),
        )

        # Android host channel sync detects all 9 Y700 6.2.0l mainland clients while excluding Gloft*
        with tempfile.TemporaryDirectory() as tmp:
            raw_installed = json.dumps([
                "com.gameloft.android.ANMP.GloftA9HM",
                "com.aligames.kuang.kybc.huawei",
                "com.aligames.kuang.kybc.nearme.gamecenter",
                "com.aligames.kuang.kybc.vivo",
                "com.aligames.kuang.kybc.mi",
                "com.aligames.kuang.kybc.m4399",
                "com.tencent.tmgp.aligames.kybc",
                "com.aligames.kuang.kybc.aligames",
                "com.aligames.kuang.kybd",
                "com.aligames.kuang.kybc.bilibilj",
            ])
            synced = json.loads(android_host_ext.sync_detected_channels_json(tmp, raw_installed))
            self.assertEqual(
                [x["channel"] for x in synced["installed"]],
                ["华为", "OPPO", "TapTap", "小米", "Vivo", "九游官包", "应用宝", "4399", "B服共存"],
            )
            chosen = json.loads(
                android_host_ext.select_target_channel_json(tmp, "com.aligames.kuang.kybc.huawei")
            )
            self.assertTrue(chosen["ok"])
            self.assertEqual(chosen["selected_channel"], "华为")
            bad = json.loads(
                android_host_ext.select_target_channel_json(tmp, "com.gameloft.android.ANMP.GloftA9HM")
            )
            self.assertFalse(bad["ok"])

    def test_dual_channel_rule_pack_zip_online_pull_and_reset(self):
        rules_raw = (ROOT / "data/sources/daily_loot_rules.json").read_bytes()
        png_raw = (ROOT / "assets/resource/image/daily_loot/hub_zero.png").read_bytes()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "data"
            root.mkdir()

            # 1. Build a valid .zip rule pack wrapped inside a single folder (as downloaded from cloud drive)
            manifest = {
                "schema_version": 1,
                "pack_version": "2026.12.25-z1",
                "created_at": "2026-12-25T15:00:00+00:00",
                "files": {
                    "data/sources/daily_loot_rules.json": {
                        "sha256": sha256(rules_raw).hexdigest(),
                        "size": len(rules_raw),
                    },
                    "resource/image/daily_loot/hub_zero.png": {
                        "sha256": sha256(png_raw).hexdigest(),
                        "size": len(png_raw),
                    },
                },
            }
            zip_path = Path(tmp) / "rules-z1.zip"
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("ma9-pack/manifest.json", json.dumps(manifest))
                zf.writestr("ma9-pack/data/sources/daily_loot_rules.json", rules_raw)
                zf.writestr("ma9-pack/resource/image/daily_loot/hub_zero.png", png_raw)

            st_zip = import_local_override_pack(zip_path, root)
            self.assertTrue(st_zip["active"])
            self.assertEqual((st_zip["pack_version"], st_zip["file_count"]), ("2026.12.25-z1", 2))

            # 2. Bad .zip containing executable .py or mismatched hash is rejected without harming z1!
            bad_zip = Path(tmp) / "evil.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("manifest.json", json.dumps(manifest))
                zf.writestr("data/sources/hook.py", b"print('evil')")
            res_bad = json.loads(android_host_ext.import_local_rule_pack_json(root, str(bad_zip)))
            self.assertFalse(res_bad["ok"])
            self.assertEqual(override_status(root)["pack_version"], "2026.12.25-z1")

            # 3. HTTPS URL validation blocks http://, credentials, localhost, and private IPs
            for forbidden_url in (
                "http://example.com/rules.json",
                "https://127.0.0.1/rules.json",
                "https://192.168.1.10/rules.json",
                "https://localhost/rules.json",
                "https://user:pass@example.com/rules.json",
            ):
                with self.assertRaises(ValueError):
                    validate_https_rule_url(forbidden_url)
            self.assertEqual(
                save_rule_update_url(root, "https://mirror.example.com/ma9/manifest.json")["mirror_url"],
                "https://mirror.example.com/ma9/manifest.json",
            )

            # 4. Online HTTPS manifest pull + SHA-256 verification + ETag 304 caching
            ma9p_v2 = Path(tmp) / "rules-v2.ma9p"
            build_override_pack(
                {"data/sources/daily_loot_rules.json": rules_raw},
                ma9p_v2,
                pack_version="2026.12.25-online2",
            )
            pack_bytes = ma9p_v2.read_bytes()
            remote_manifest = json.dumps({
                "schema_version": 1,
                "pack_version": "2026.12.25-online2",
                "pack_url": "https://mirror.example.com/ma9/rules-v2.ma9p",
                "pack_sha256": sha256(pack_bytes).hexdigest(),
                "pack_size": len(pack_bytes),
            }).encode("utf-8")

            def fake_fetch(url, *, etag=None, max_bytes=0, timeout=8.0):
                if url.endswith("manifest.json"):
                    if etag == '"v2-tag"':
                        return 304, etag, b""
                    return 200, '"v2-tag"', remote_manifest
                return 200, None, pack_bytes

            pulled = pull_online_override_pack(root, fetch_fn=fake_fetch)
            self.assertTrue(pulled["ok"] and pulled["updated"])
            self.assertEqual(pulled["status"]["pack_version"], "2026.12.25-online2")

            # Subsequent pull hits ETag 304 Not Modified without re-installing
            cached = pull_online_override_pack(root, fetch_fn=fake_fetch)
            self.assertTrue(cached["ok"])
            self.assertFalse(cached["updated"])

            # Tampered remote pack SHA-256 fails closed and keeps 2026.12.25-online2 intact!
            bad_manifest = json.dumps({
                "schema_version": 1,
                "pack_version": "2026.12.25-online3",
                "pack_url": "https://mirror.example.com/ma9/rules-v3.ma9p",
                "pack_sha256": "0" * 64,
                "pack_size": len(pack_bytes),
            }).encode("utf-8")
            failed_pull = pull_online_override_pack(
                root,
                url="https://mirror.example.com/ma9/bad.json",
                fetch_fn=lambda u, **kw: (200, None, bad_manifest if u.endswith(".json") else pack_bytes),
            )
            self.assertFalse(failed_pull["ok"])
            self.assertEqual(override_status(root)["pack_version"], "2026.12.25-online2")

            # 5. One-click restore builtin default
            reset_st = reset_override_pack(root)
            self.assertFalse(reset_st["active"])
            self.assertEqual(reset_st["pack_version"], "builtin")
            self.assertEqual(rule_pack_panel_status(root)["label_zh"], "内置默认规则")

    def test_de_ai_dual_theme_html_and_concise_jargon_free_diagnostics(self):
        # 1. Verify dual-theme tokens, zero radial neon glows, zero backdrop-filter, zero uppercase kickers
        self.assertIn('html[data-theme="dark"]', DASHBOARD_HTML)
        self.assertIn('html[data-theme="light"]', DASHBOARD_HTML)
        self.assertIn("跟随系统", DASHBOARD_HTML)
        self.assertNotIn("radial-gradient", DASHBOARD_HTML)
        self.assertNotIn("backdrop-filter", DASHBOARD_HTML)
        self.assertNotIn("text-transform: uppercase", DASHBOARD_HTML)
        self.assertNotIn("01 ·", DASHBOARD_HTML)
        self.assertNotIn("本地只读回环", DASHBOARD_HTML)

        # Strip <script> block to audit visible static HTML text for developer jargon
        visible_html = DASHBOARD_HTML.split("<script>", 1)[0]
        for term in FORBIDDEN_UI_JARGON:
            self.assertNotIn(term, visible_html)

        # 2. Verify green diagnostic rows have <=8-char value_zh and empty advice_zh; yellow/red <=20-char advice_zh
        with tempfile.TemporaryDirectory() as tmp:
            d_root = Path(tmp)
            android_host_ext.sync_detected_channels_json(
                d_root, json.dumps(["com.aligames.kuang.kybc.huawei"])
            )
            snap = build_dashboard_snapshot(d_root, bundle_root=ROOT)
            for row in snap["diagnostics"]:
                self.assertEqual(row["lamp"], "green", row)
                self.assertLessEqual(len(row["value_zh"]), 8, row)
                self.assertEqual(row["advice_zh"], "", row)
                for term in FORBIDDEN_UI_JARGON:
                    self.assertNotIn(term, row["label_zh"] + row["value_zh"])
            cli_row = next(r for r in snap["diagnostics"] if r["key"] == "client")
            self.assertEqual(cli_row["value_zh"], "华为端就绪")

            # Yellow/Red items provide <=20-char plain-Chinese advice
            eng = d_root / "debug/engine"
            eng.mkdir(parents=True)
            led = StartLedger(eng / "starts.jsonl", time.time)
            p = led.reserve("daily.loot", before=[100, 1000])
            led.arm(p)
            led.advance(UNRESOLVED, reason="check")
            snap_red = build_dashboard_snapshot(d_root, bundle_root=ROOT)
            red_row = next(r for r in snap_red["diagnostics"] if r["key"] == "start_ledger")
            self.assertEqual(red_row["lamp"], "red")
            self.assertLessEqual(len(red_row["advice_zh"]), 20)
            for term in FORBIDDEN_UI_JARGON:
                self.assertNotIn(term, red_row["value_zh"] + red_row["advice_zh"])

    def test_non_root_accessibility_continuous_touch_unlocks_live_loot_and_multiplayer(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            host_a11y = AndroidHostSession(
                ROOT,
                data,
                tap_fn=lambda x, y, c=0: True,
                swipe_fn=lambda x1, y1, x2, y2, ms, c=0: True,
                touch_down_fn=lambda x, y, c: True,
                touch_move_fn=lambda x, y, c: True,
                touch_up_fn=lambda c: True,
                supports_multitouch=False,
                input_backend_name="accessibility",
            )
            fake_ok = BridgeSummary(
                ok=True,
                status_code="completed",
                terminal="round_limit",
                booked_rounds=1,
                booked_coins=4200,
                starts_sent=1,
                report=Report("finished", "goal", {"daily.loot": 1}, {}),
                facts={"coins": 4200, "coins_earned": 4200, "before": (100, 1000), "after": (100, 5200)},
            )
            with patch("ma9_agent.engine.bridge.execute_bridged_job", return_value=fake_ok), \
                 patch.object(host_a11y, "_probe_live_account_conflict", return_value=False):
                res_loot = host_a11y.run_task("daily_loot", {"mode": "race", "rounds": 1})
                self.assertTrue(res_loot.ok, res_loot.summary)
                self.assertNotEqual(res_loot.status, "shizuku_required")

                res_mp = host_a11y.run_task("multiplayer", {"mode": "race", "event": "trial", "rounds": 1})
                self.assertTrue(res_mp.ok, res_mp.summary)
                self.assertNotEqual(res_mp.status, "shizuku_required")


if __name__ == "__main__":
    unittest.main()
