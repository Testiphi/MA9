"""Unit, security, and UI density tests for Step 4:
1. 14-package mainland whitelist & exclusion of international packages;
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
    BACKUP_RULE_MANIFEST_URL, DEFAULT_RULE_MANIFEST_URL,
    import_local_override_pack,
    pull_online_override_pack,
    reset_override_pack,
    rule_pack_panel_status,
    save_rule_update_url,
    validate_https_rule_url,
)

ROOT = Path(__file__).resolve().parents[2]

EXPECTED_14_PACKAGES = {
    "com.aligames.kuang.kybc.huawei": ("华为", ".MainActivity"),
    "com.aligames.kuang.kybc.nearme.gamecenter": ("OPPO", ".MainActivity"),
    "com.aligames.kuang.kybc.mi": ("小米", ".MainActivity"),
    "com.aligames.kuang.kybc.vivo": ("Vivo", ".MainActivity"),
    "com.aligames.kuang.kybd": ("TapTap", "com.aligames.kuang.kybc.tap.MainActivity"),
    "com.aligames.kuang.kybc.tap": ("TapTap官包", ".MainActivity"),
    "com.aligames.kuang.kybc.aligames": ("灵犀/九游官服", ".MainActivity"),
    "com.aligames.kuang.kybc": ("灵犀官服", ".MainActivity"),
    "com.aligames.kuang.kybc.samsung": ("三星", ".MainActivity"),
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
    def test_exact_14_mainland_packages_and_international_exclusion(self):
        by_pkg = {pkg: (name, act) for name, (pkg, act) in game_client.CLIENTS.items()}
        self.assertEqual(by_pkg, EXPECTED_14_PACKAGES)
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

        # Include both new packages alongside the nine Y700 clients.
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
                "com.aligames.kuang.kybc",
                "com.aligames.kuang.kybc.samsung",
                "com.aligames.kuang.kybd",
                "com.aligames.kuang.kybc.bilibilj",
            ])
            synced = json.loads(android_host_ext.sync_detected_channels_json(tmp, raw_installed))
            self.assertEqual(
                [x["channel"] for x in synced["installed"]],
                ["华为", "OPPO", "TapTap", "小米", "Vivo", "灵犀/九游官服", "灵犀官服", "三星",
                 "应用宝", "4399", "B服共存"],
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

            self._check_online_update(root, rules_raw)

    def _check_online_update(self, root, rules_raw):
        with tempfile.TemporaryDirectory() as tmp:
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
        self.assertNotIn("折算金币时薪", DASHBOARD_HTML)
        self.assertIn("<small>金币效率</small>", DASHBOARD_HTML)
        self.assertIn("s.active_run_s", DASHBOARD_HTML)
        self.assertIn("s.coins_per_min", DASHBOARD_HTML.split("function buildDesensitizedSummary", 1)[1])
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
            ocr_bundle = ROOT if (ROOT / "assets/resource/model/ocr/det.onnx").is_file() else (
                ROOT.parents[2] if len(ROOT.parents) >= 3 and (ROOT.parents[2] / "assets/resource/model/ocr/det.onnx").is_file() else ROOT
            )
            snap = build_dashboard_snapshot(d_root, bundle_root=ocr_bundle)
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

                (data / "config").mkdir(parents=True, exist_ok=True)
                (data / "config/engine_gray.json").write_text(
                    json.dumps({"enabled": True, "modes": {"daily_events": True, "daily_loot": True, "multiplayer": True}}),
                    encoding="utf-8",
                )
                for ev in ("D", "hunt", "condition"):
                    from ma9_agent.engine.daily_event_host import reconcile_ticket_round
                    receipt = dict(fake_ok.facts, tickets_before=8, tickets_after=7, ticket_cost=1,
                                   coins_known=True, solo_finish=True)
                    mode = "daily.cups" if ev == "D" else f"daily.{ev}"
                    fake_ok.loot_meta["reconciliations"] = [reconcile_ticket_round(mode, receipt)]
                    fake_ok.settled_facts = (receipt,)
                    res_de = host_a11y.run_task(
                        "daily_events",
                        {"mode": "race", "event": ev, "rounds": 1},
                    )
                    self.assertTrue(res_de.ok, res_de.summary)
                    self.assertNotEqual(res_de.status, "shizuku_required")

            # Without continuous touch callbacks AND without Shizuku multitouch, daily_events still blocks
            host_unready = AndroidHostSession(
                ROOT,
                data,
                tap_fn=lambda x, y, c=0: True,
                swipe_fn=lambda x1, y1, x2, y2, ms, c=0: True,
                supports_multitouch=False,
                input_backend_name="accessibility",
            )
            blocked_de = host_unready.run_task("daily_events", {"mode": "race", "event": "hunt", "rounds": 1})
            self.assertFalse(blocked_de.ok)
            self.assertEqual(blocked_de.status, "shizuku_required")

    def test_slow_android_ocr_detail_back_passes_on_decorative_shimmer_and_blocks_on_price_or_popup(self):
        import cv2
        import numpy as np
        from engine_kit import VirtualClock
        from ma9_agent.engine.evidence import PageCatalog
        from ma9_agent.engine.gateway import Effect, Gateway
        from ma9_agent.engine.mp_pages import multiplayer_pages
        from ma9_agent.engine.observer import Observer
        from test_engine_pages import J50, shot

        base_frame, base_rows = shot(J50)
        # 1. Decorative shimmer frame: bottom-left maintenance [!] bounce (345..420, 608..680),
        #    gold '最高' shimmer (185..345, 166..192), and soft 3D showroom wall gradient shift (820..920, 248..288)
        shimmer_frame = base_frame.copy()
        shimmer_frame[612:675, 348:418] = np.clip(shimmer_frame[612:675, 348:418].astype(int) + 45, 0, 255).astype(np.uint8)
        shimmer_frame[168:190, 190:340] = np.clip(shimmer_frame[168:190, 190:340].astype(int) + 38, 0, 255).astype(np.uint8)
        blur_patch = cv2.GaussianBlur(
            np.clip(shimmer_frame[248:292, 820:930].astype(int) + 26, 0, 255).astype(np.uint8),
            (15, 15), 5,
        )
        shimmer_frame[248:292, 820:930] = blur_patch

        cat = PageCatalog(multiplayer_pages(ROOT))

        def run_slow_back(final_frame, final_extra_rows=()):
            with tempfile.TemporaryDirectory() as td:
                clock = VirtualClock()
                taps: list[tuple[int, int]] = []
                f_end = final_frame.copy()
                if final_extra_rows:
                    f_end[318:350, 538:612] = 240  # Actual pixels of newly printed spend word on screen
                seq = [base_frame, f_end, f_end]
                idx = [0]

                def cap():
                    clock.sleep(0.02)
                    i = min(idx[0], len(seq) - 1)
                    idx[0] += 1
                    return seq[i].copy()

                def full_ocr(im):
                    clock.sleep(1.05)  # Simulates 1.05s Android CPU ONNX OCR (> AGED = 0.25s)
                    is_final = idx[0] >= 2
                    return [*base_rows, *(final_extra_rows if is_final else ())]

                def parts_ocr(_im, _places, _sc):
                    clock.sleep(0.35)
                    # Simulate closeup difference OCR hallucinating a harmless pseudo-word on [!] / showroom
                    return [*base_rows, {"text": "狂飙", "confidence": 0.78, "box": [835, 255, 44, 22]}, *final_extra_rows]

                obs = Observer(cap, full_ocr, cat, clock, lambda: False, parts=parts_ocr)
                led = StartLedger(Path(td) / "back.jsonl", clock.wall)
                gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, led)
                gw.look(force_ocr=True)
                gw.look(force_ocr=True)
                res = gw.press("返回", Effect.BACK)
                return res, len(taps), obs.ocr_calls

        # Positive: 1.05s Android CPU OCR + decorative shimmer + difference pseudo-word dispatches cleanly in 1 try!
        res_ok, taps_ok, calls_ok = run_slow_back(shimmer_frame)
        self.assertTrue(res_ok.dispatched, res_ok)
        self.assertEqual(taps_ok, 1)
        self.assertLessEqual(calls_ok, 4)

        # Real prices and confirmations veto the tap. An unrelated bright badge does not.
        for spend_word in ("$99", "确认购买", "¥99", "购买"):
            res_spend, taps_spend, _ = run_slow_back(
                shimmer_frame, ({"text": spend_word, "confidence": 0.96, "box": [540, 320, 68, 28]},)
            )
            self.assertEqual(res_spend.dispatched, spend_word == "购买", (spend_word, res_spend))
            self.assertEqual(taps_spend, int(spend_word == "购买"), spend_word)

    def test_android_open_beta_strings_continuous_mp_labels_and_guide(self):
        strings_xml = (ROOT / "android/app/src/main/res/values/strings.xml").read_text(encoding="utf-8")
        self.assertIn(">MA9 助手<", strings_xml)
        self.assertIn(">MA9 运行中<", strings_xml)
        self.assertIn("音量下键", strings_xml)
        for stale in ("MA9 手机收菜助手", "MA9 安卓独立宿主", "免费福利与狂飙寻宝"):
            self.assertNotIn(stale, strings_xml)

        layout_xml = (ROOT / "android/app/src/main/res/layout/activity_main.xml").read_text(encoding="utf-8")
        self.assertIn("连续挂多人中（2 小时）", layout_xml)
        self.assertIn("单局试跑 · 中（1 局）", layout_xml)
        self.assertIn("单局试跑 · 上（1 局）", layout_xml)
        for term in FORBIDDEN_UI_JARGON:
            self.assertNotIn(term, layout_xml)

        helper_kt = (
            ROOT / "android/app/src/main/java/com/ma9/host/overlay/OverlayCycleHelper.kt"
        ).read_text(encoding="utf-8")
        self.assertIn("连续挂多人中（2 小时）", helper_kt)
        self.assertIn("skip_classic", helper_kt)
        self.assertIn('"regular"', helper_kt)

        guide_md = (ROOT / "docs/open-beta-guide.md").read_text(encoding="utf-8")
        for needle in ("共享整个屏幕", "连续挂多人中（2 小时）", "复制诊断摘要", "自动脱敏",
                       "拦截真钱礼包和未经授权的蓝币消费", "蓝币异常减少会立即停机"):
            self.assertIn(needle, guide_md)
        for needle in ("复制脱敏诊断摘要", "蓝币 0 消耗已核账"):
            self.assertIn(needle, DASHBOARD_HTML)

        # Default online rule hot-update source points to racepick.cn
        self.assertEqual(DEFAULT_RULE_MANIFEST_URL, "https://racepick.cn/ma9-rules/latest.json")
        self.assertEqual(BACKUP_RULE_MANIFEST_URL, "https://raw.githubusercontent.com/Testiphi/MA9/main/rules/latest.json")

        # Release UI copy & debug gating checks
        fg_kt = (
            ROOT / "android/app/src/main/java/com/ma9/host/service/Ma9ForegroundService.kt"
        ).read_text(encoding="utf-8")
        self.assertNotIn("PP-OCRv5", fg_kt)
        self.assertNotIn("MediaProjection 录屏授权", fg_kt)

        tabs_kt = (
            ROOT / "android/app/src/main/java/com/ma9/host/overlay/OverlayConsoleTabs.kt"
        ).read_text(encoding="utf-8")
        idx_sim = tabs_kt.index('label = "本地模拟"')
        self.assertIn("BuildConfig.DEBUG", tabs_kt[max(0, idx_sim - 260):idx_sim])

        tools_kt = (
            ROOT / "android/app/src/main/java/com/ma9/host/overlay/OverlayToolsHelper.kt"
        ).read_text(encoding="utf-8")
        overlay = ROOT / "android/app/src/main/java/com/ma9/host/overlay"
        self.assertIn("手动粘贴路线码", (overlay / "OverlayRouteShareUi.kt").read_text("utf-8"))
        tools_kt = (overlay / "OverlayConsoleTabs.kt").read_text("utf-8")
        self.assertIn('label = "复制诊断摘要"', tools_kt)
        self.assertIn("已复制脱敏诊断摘要", tools_kt)
        self.assertIn("还原全部默认路线", tools_kt)
        idx_tools_sim = tools_kt.index('label = "本地模拟"')
        self.assertIn("BuildConfig.DEBUG", tools_kt[max(0, idx_tools_sim - 350):idx_tools_sim])


if __name__ == "__main__":
    unittest.main()
