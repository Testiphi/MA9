"""Offline end-to-end tests for MA9 Android Standalone Host MVP (Phase 1: non-racing).

Verifies:
  1. ImageReader RGBA_8888 (with rowStride padding) -> BGR conversion across 20:9 & 16:10.
  2. Bundle staging script (tools/prepare_android_bundle.py): zero personal data, exact OCR assets.
  3. Chaquopy KotlinHostCallbacks bridge contract (run_chaquopy_task) across screen_probe,
     free_rewards (inspect), treasure_hunt (inspect), webhook_test (save/load/send).
  4. Strict read-only bundle_root vs writable data_root sandbox isolation.
  5. Hardware EmergencyStop preemption & Phase-2 racing task lockout.
  6. Android project structural integrity (Manifest, Accessibility Volume-Down Stop, PP-OCRv5 constants).
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "agent", ROOT / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from offline_assets import model_checkout
from ma9_agent.android_host import (
    AndroidHostSession,
    DEFAULT_ANDROID_FREE_REWARDS_TARGETS,
    LATENCY_CALIBRATION_REL,
    PHASE1_TASK_IDS,
    PHASE2_LOCKED_TASK_IDS,
    PHASE2_PILOT_TASK_IDS,
    PHASE2_PREP_TASK_IDS,
    decode_ocr_json,
    get_webhook_config_json,
    rgba_bytes_to_bgr,
    run_chaquopy_task,
    save_webhook_config_json,
)
from prepare_android_bundle import stage_android_bundle


def _pack_rgba_with_stride(bgr: np.ndarray, pad_bytes: int = 32) -> tuple[bytes, int, int, int]:
    h, w = bgr.shape[:2]
    rgba = np.empty((h, w, 4), dtype=np.uint8)
    rgba[:, :, 0] = bgr[:, :, 2]  # R
    rgba[:, :, 1] = bgr[:, :, 1]  # G
    rgba[:, :, 2] = bgr[:, :, 0]  # B
    rgba[:, :, 3] = 255
    stride = w * 4 + pad_bytes
    padded = np.zeros((h, stride), dtype=np.uint8)
    padded[:, : w * 4] = rgba.reshape((h, w * 4))
    return padded.tobytes(), w, h, stride


class _FakeKotlinBridge:
    """Simulates Kotlin PythonBridge.KotlinHostCallbacks exposed via Chaquopy."""

    def __init__(
        self,
        bgr_frame: np.ndarray,
        ocr_rows: list[dict],
        *,
        pad_bytes: int = 64,
        stopping: bool = False,
        safe_left: int = 60,
        safe_right: int = 0,
    ) -> None:
        self._rgba, self._w, self._h, self._stride = _pack_rgba_with_stride(bgr_frame, pad_bytes=pad_bytes)
        self._ocr_rows = ocr_rows
        self._stopping = stopping
        self._safe_left = safe_left
        self._safe_right = safe_right
        self.taps: list[tuple[int, int, int]] = []
        self.swipes: list[tuple[int, int, int, int, int, int]] = []
        self.logs: list[str] = []
        self._last_rgba = b""

    def captureFrameMeta(self) -> list[int]:
        self._last_rgba = self._rgba
        return [self._w, self._h, self._stride]

    def takeLastRgbaBytes(self) -> bytes:
        return self._last_rgba

    def ocrBgr(self, bgr_bytes: bytes, img_w: int, img_h: int, x: int, y: int, rw: int, rh: int) -> str:
        assert len(bgr_bytes) == img_w * img_h * 3
        assert rw > 0 and rh > 0
        return json.dumps(self._ocr_rows, ensure_ascii=False)

    def tap(self, x: int, y: int, contact: int) -> bool:
        if self._stopping:
            return False
        self.taps.append((x, y, contact))
        return True

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int, contact: int) -> bool:
        if self._stopping:
            return False
        self.swipes.append((x1, y1, x2, y2, duration_ms, contact))
        return True

    def isStopping(self) -> bool:
        return self._stopping

    def onLog(self, message: str) -> None:
        self.logs.append(message)

    def getSupportsMultitouch(self) -> bool:
        return False

    def getInputBackendName(self) -> str:
        return "accessibility"

    def getSafeInsetLeft(self) -> int:
        return self._safe_left

    def getSafeInsetRight(self) -> int:
        return self._safe_right


class _FakeHttpResponse:
    status = 200

    def read(self) -> bytes:
        return b'{"errcode": 0, "errmsg": "ok"}'

    def close(self) -> None:
        return None


class AndroidMvpHostTests(unittest.TestCase):
    def test_page_wait_applies_to_one_capture_and_never_retries_on_timeout(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from ma9_agent.device_port import capture_page, page_observation
        from ma9_agent.mp_observation import FrameReader

        bridge = _FakeKotlinBridge(np.zeros((802,1280,3), np.uint8), [], safe_left=0)
        capture = bridge.captureFrameMeta
        bridge.captureFrameMeta = Mock(side_effect=capture)
        bridge.capturePageFrameMeta = Mock(side_effect=[capture(), TimeoutError("no buffer")])
        bridge.takeLastRgbaBytes = Mock(wraps=bridge.takeLastRgbaBytes)

        def run(session, *args):
            reader = FrameReader(lambda _:session.port.capture(), None, lambda:None)
            self.assertEqual(capture_page(reader.capture, None).shape[:2], (802,1280))
            self.assertFalse(page_observation.get())
            with self.assertRaises(TimeoutError):
                capture_page(reader.capture, None)
            self.assertIsNone(reader.frame)
            self.assertFalse(page_observation.get())
            bridge.captureFrameMeta.assert_not_called()
            self.assertEqual(reader.capture(None).shape[:2], (802,1280))
            return SimpleNamespace(to_json=lambda: "{}")

        with TemporaryDirectory() as tmp, patch.object(AndroidHostSession, "run_task", run):
            run_chaquopy_task(tmp, tmp, "screen_probe", "{}", bridge)
        self.assertEqual(bridge.capturePageFrameMeta.call_count, 2)
        self.assertEqual(bridge.captureFrameMeta.call_count, 1)
        self.assertEqual(bridge.takeLastRgbaBytes.call_count, 2)
        self.assertFalse(bridge.taps or bridge.swipes)

    def test_wechat_simulation_exercises_both_formats_without_config_or_network(self) -> None:
        from unittest.mock import patch
        from ma9_agent.webhook_notifier import WebhookConfig

        with TemporaryDirectory() as tmp:
            data, bundle = Path(tmp)/"local", Path(tmp)/"assets"
            cfg = data/"config/webhook.json"
            cfg.parent.mkdir(parents=True)
            untouched = b'{"enabled":true,"secret":"do-not-access","url":"https://example.invalid/private"}'
            cfg.write_bytes(untouched)
            bridge = _FakeKotlinBridge(np.zeros((3, 4, 3), np.uint8), [])
            def run(value):
                payload = json.dumps({"local_simulation": value, "dry_run": False})
                return json.loads(run_chaquopy_task(str(bundle), str(data), "webhook_test", payload, bridge))
            with (patch.object(WebhookConfig, "load", side_effect=AssertionError) as real_config,
                  patch("urllib.request.build_opener", side_effect=AssertionError) as transport,
                  patch("socket.getaddrinfo", side_effect=AssertionError) as resolve,
                  patch.object(bridge, "captureFrameMeta", side_effect=AssertionError) as capture):
                result = run(True)
                self.assertEqual(result["status"], "simulated")
                self.assertTrue(result["ok"])
                report = result["report"]
                self.assertFalse(report["sent"])
                self.assertEqual(set(report["checks"]), {"wecom", "serverchan"})
                for proofs in report["checks"].values():
                    self.assertEqual(proofs, dict(success=True, api_rejected=True, http_error=True, timeout=True))
                for value in (False, "true", None, 1):
                    self.assertFalse(run(value)["ok"])
                with patch("ma9_agent.webhook_notifier.prepare_channel_request",
                           return_value=("https://example.invalid/test", {"unexpected": True})):
                    self.assertEqual(run(True)["status"], "simulation_failed")
                for operation in (real_config, transport, resolve, capture):
                    operation.assert_not_called()
            self.assertEqual(cfg.read_bytes(), untouched)
            self.assertFalse(bridge.taps or bridge.swipes)
            files = list((data/"debug/android_runs").glob("*.json"))
            self.assertEqual(len(files), 6)
            output = "".join(bridge.logs) + "".join(f.read_text("utf8") for f in files)
            for raw in ("https://", "do-not-access", "example.invalid"):
                self.assertNotIn(raw, output)
            self.assertIn("8/8", output)

    def test_rgba_bytes_to_bgr_handles_row_stride_padding(self) -> None:
        for label, w, h, pad in (("20:9", 1600, 720, 64), ("16:10", 1280, 800, 32)):
            with self.subTest(aspect=label):
                src = np.full((h, w, 3), 24, dtype=np.uint8)
                src[10:20, 30:50] = (210, 120, 45)  # BGR
                raw, rw, rh, stride = _pack_rgba_with_stride(src, pad_bytes=pad)
                out = rgba_bytes_to_bgr(raw, rw, rh, stride)
                self.assertEqual(out.shape, (h, w, 3))
                self.assertTrue(np.array_equal(out, src))
                cropped = raw[:-pad]
                self.assertTrue(np.array_equal(rgba_bytes_to_bgr(cropped, rw, rh, stride), src))
                with self.assertRaises(ValueError):
                    rgba_bytes_to_bgr(cropped[:-1], rw, rh, stride)

        with self.assertRaises(ValueError):
            rgba_bytes_to_bgr(b"\x00" * 16, 10, 10, 40)

    def test_decode_ocr_json_filters_invalid_rows(self) -> None:
        rows = decode_ocr_json(
            json.dumps(
                [
                    {"text": "  免费  ", "confidence": 0.97, "box": [100, 200, 60, 24]},
                    {"text": "", "confidence": 0.99, "box": [10, 10, 20, 20]},
                    {"text": "bad", "confidence": 0.99, "box": [10, 10, 0, 20]},
                ]
            )
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "免费")
        self.assertEqual(rows[0]["box"], [100.0, 200.0, 60.0, 24.0])

    def test_stage_bundle_and_chaquopy_phase1_tasks_keep_bundle_read_only(self) -> None:
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            android_main = tmp_path / "android_main"
            data_root = tmp_path / "android_files_dir"

            # 1. Stage clean bundle & verify privacy boundaries
            manifest = stage_android_bundle(ROOT, android_main, model_root=model_checkout(ROOT), full_data=False)
            self.assertFalse(manifest["personal_data_included"])
            self.assertGreaterEqual(manifest["python_modules"], 80)
            self.assertEqual(manifest["data_files"], 1)
            self.assertEqual(set(manifest["ocr_sha256"].keys()), {"det.onnx", "rec.onnx", "keys.txt"})

            bundle_root = android_main / "assets/ma9_bundle"
            for name in ("LICENSE", "NOTICE", "LICENSES/MIT-MaaPracticeBoilerplate.txt"):
                self.assertIn(name, manifest["notice_sha256"])
                self.assertEqual((bundle_root / name).read_bytes(), (ROOT / name).read_bytes())
            self.assertTrue((bundle_root / "data/generated/vehicle_catalog.json").is_file())
            self.assertTrue((bundle_root / "ocr/det.onnx").is_file())
            self.assertTrue((bundle_root / "ocr/rec.onnx").is_file())
            self.assertTrue((bundle_root / "ocr/keys.txt").is_file())
            self.assertFalse((bundle_root / "config").exists())
            self.assertFalse((bundle_root / "debug").exists())
            self.assertFalse(any(p.name == "__pycache__" for p in (android_main / "python").rglob("*")))

            # Snapshot bundle_root files to prove zero writes happen into read-only bundle
            before_files = {
                str(p.relative_to(bundle_root)): p.stat().st_size
                for p in bundle_root.rglob("*")
                if p.is_file()
            }

            # 2. Simulate 20:9 (2400x1080) home.daily screen via Chaquopy bridge
            raw_20_9 = np.full((1080, 2400, 3), 30, dtype=np.uint8)
            dx = 160  # (1600 - 1280) / 2 center offset on 1600x720 Expand canvas
            home_rows = [
                {"text": "每日赛事", "confidence": 0.99, "box": [320 + dx, 650, 120, 32]},
                {"text": "赛季赛事", "confidence": 0.99, "box": [120 + dx, 650, 120, 32]},
                {"text": "多人", "confidence": 0.99, "box": [760 + dx, 650, 70, 32]},
                {"text": "俱乐部", "confidence": 0.99, "box": [910 + dx, 650, 90, 32]},
                {"text": "商店", "confidence": 0.99, "box": [1400, 16, 70, 28]},
            ]
            bridge = _FakeKotlinBridge(raw_20_9, home_rows, safe_left=60)

            probe_res = json.loads(
                run_chaquopy_task(str(bundle_root), str(data_root), "screen_probe", "{}", bridge)
            )
            self.assertTrue(probe_res["ok"])
            self.assertEqual(probe_res["status"], "completed")
            self.assertEqual(probe_res["report"]["raw_size"], [2400, 1080])
            self.assertEqual(probe_res["report"]["canvas_size"], [1600, 720])
            self.assertEqual(probe_res["report"]["safe_insets"], [60, 0])
            self.assertEqual(bridge.taps, [])
            self.assertTrue(any("页面自检" in line for line in bridge.logs))

            # 3. Webhook save + dry_run + mock send via AndroidHostSession
            save_res = json.loads(
                save_webhook_config_json(
                    data_root,
                    json.dumps(
                        {
                            "enabled": True,
                            "provider": "auto",
                            "url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=offline-test-key",
                            "secret": "",
                        }
                    ),
                )
            )
            self.assertTrue(save_res["ok"])
            self.assertEqual(save_res["provider"], "wecom")
            loaded = json.loads(get_webhook_config_json(data_root))
            self.assertTrue(loaded["enabled"])

            sent_reqs: list[str] = []
            session = AndroidHostSession(
                bundle_root=bundle_root,
                data_root=data_root,
                sleep_fn=lambda _s: None,
            )
            wh_res = session.run_task(
                "webhook_test",
                {"dry_run": False},
                opener_fn=lambda req, timeout=10: (sent_reqs.append(req.full_url) or _FakeHttpResponse()),
            )
            self.assertTrue(wh_res.ok)
            self.assertEqual(wh_res.status, "sent")
            self.assertEqual(len(sent_reqs), 1)

            # 4. Hardware emergency stop prevents any tap during free_rewards / treasure_hunt
            stop_bridge = _FakeKotlinBridge(raw_20_9, home_rows, stopping=True)
            for tid, params in (
                ("free_rewards", '{"mode": "claim"}'),
                ("treasure_hunt", '{"mode": "run"}'),
            ):
                res = json.loads(
                    run_chaquopy_task(str(bundle_root), str(data_root), tid, params, stop_bridge)
                )
                self.assertEqual(stop_bridge.taps, [])
                self.assertIn(res["status"], ("stopped", "completed", "event_inactive"))

            # 5. Keep testing the gate even after all current pilots have been registered.
            from unittest.mock import patch as patch_gate
            with patch_gate("ma9_agent.android_host.PHASE2_LOCKED_TASK_IDS", ("gauntlet",)):
                locked = "gauntlet"
                res = json.loads(
                    run_chaquopy_task(str(bundle_root), str(data_root), locked, "{}", bridge)
                )
                self.assertFalse(res["ok"])
                self.assertEqual(res["status"], "phase2_locked")

            # 6. Verify read-only bundle_root stayed completely untouched
            after_files = {
                str(p.relative_to(bundle_root)): p.stat().st_size
                for p in bundle_root.rglob("*")
                if p.is_file()
            }
            self.assertEqual(after_files, before_files)
            self.assertTrue((data_root / "config/webhook.json").is_file())
            self.assertTrue(any((data_root / "debug/android_runs").glob("*.json")))

    def test_android_project_manifest_ocr_and_hardware_stop_contract(self) -> None:
        android_root = ROOT / "android"
        manifest = (android_root / "app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
        for token in (
            "android.permission.SYSTEM_ALERT_WINDOW",
            "android.permission.FOREGROUND_SERVICE_MEDIA_PROJECTION",
            ".service.Ma9ForegroundService",
            ".input.Ma9AccessibilityService",
            'foregroundServiceType="mediaProjection"',
        ):
            self.assertIn(token, manifest)

        a11y_xml = (android_root / "app/src/main/res/xml/accessibility_service_config.xml").read_text(
            encoding="utf-8"
        )
        self.assertIn('android:canPerformGestures="true"', a11y_xml)
        self.assertIn('android:canRequestFilterKeyEvents="true"', a11y_xml)
        self.assertIn("flagRequestFilterKeyEvents", a11y_xml)
        self.assertIn('android:canRetrieveWindowContent="false"', a11y_xml)

        a11y_kt = (
            android_root / "app/src/main/java/com/ma9/host/input/Ma9AccessibilityService.kt"
        ).read_text(encoding="utf-8")
        self.assertIn("KEYCODE_VOLUME_DOWN", a11y_kt)
        self.assertIn("FLAG_REQUEST_FILTER_KEY_EVENTS", a11y_kt)
        self.assertIn("EmergencyStopBus.triggerStop", a11y_kt)
        self.assertIn("continueStroke", a11y_kt)

        svc_kt = (
            android_root / "app/src/main/java/com/ma9/host/service/Ma9ForegroundService.kt"
        ).read_text(encoding="utf-8")
        # Sound changes outside the accessibility service must not stop a Shizuku-only job.
        self.assertNotIn("VOLUME_CHANGED_ACTION", svc_kt)
        self.assertNotIn("volumeDropReceiver", svc_kt)
        self.assertIn("ACTION_EMERGENCY_STOP", svc_kt)
        self.assertIn('EmergencyStopBus.triggerStop("notification_stop")', svc_kt)
        self.assertIn("ACTION_PAUSE_OR_RESUME", svc_kt)
        self.assertIn("ACTION_RESTART_LAST", svc_kt)

        bus_kt = (
            android_root / "app/src/main/java/com/ma9/host/runtime/EmergencyStopBus.kt"
        ).read_text(encoding="utf-8")
        for state_name in ("IDLE", "RUNNING", "PAUSED", "STOPPING", "STOPPED"):
            self.assertIn(state_name, bus_kt)
        self.assertIn("waitIfPausedOrStopping", bus_kt)

        ocr_kt = (
            android_root / "app/src/main/java/com/ma9/host/ocr/RapidOcrEngine.kt"
        ).read_text(encoding="utf-8")
        self.assertIn('DET_INPUT_NAME = "x"', ocr_kt)
        self.assertIn('DET_OUTPUT_NAME = "fetch_name_0"', ocr_kt)
        self.assertIn("REC_IMG_HEIGHT = 48", ocr_kt)
        self.assertIn("REC_BATCH_SIZE", ocr_kt)
        self.assertIn("floatBuffer", ocr_kt)

        cap_kt = (
            android_root / "app/src/main/java/com/ma9/host/capture/ScreenCaptureManager.kt"
        ).read_text(encoding="utf-8")
        self.assertIn("scaleXToDisplay", cap_kt)
        self.assertIn("computeIsotropicCaptureSize", cap_kt)

        # Verify keys.txt line count aligns with PP-OCRv5 rec.onnx 18,385 CTC classes (blank + keys + space)
        keys_lines = (model_checkout(ROOT) / "assets/resource/model/ocr/keys.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(keys_lines) + 2, 18385)

        gradle = (android_root / "app/build.gradle.kts").read_text(encoding="utf-8")
        self.assertIn('id("com.chaquo.python")', gradle)
        self.assertIn("onnxruntime-android", gradle)
        self.assertIn("opencv-python-headless", gradle)
        self.assertIn("aidl = true", gradle)
        self.assertIn("dev.rikka.shizuku:api", gradle)
        self.assertIn("dev.rikka.shizuku:provider", gradle)
        self.assertIn("rikka.shizuku.ShizukuProvider", manifest)
        self.assertIn(".input.Ma9ShizukuProvider", manifest)

        aidl = (android_root / "app/src/main/aidl/com/ma9/host/input/ITouchInjectorService.aidl").read_text(
            encoding="utf-8"
        )
        for token in ("touchDown", "touchMove", "touchUp", "releaseAll", "16777114"):
            self.assertIn(token, aidl)

        sz_svc = (
            android_root / "app/src/main/java/com/ma9/host/input/ShizukuTouchUserService.kt"
        ).read_text(encoding="utf-8")
        for token in ("InputManagerGlobal", "ACTION_POINTER_DOWN", "ACTION_POINTER_UP", "releaseAll"):
            self.assertIn(token, sz_svc)

        sz_be = (
            android_root / "app/src/main/java/com/ma9/host/input/ShizukuInputBackend.kt"
        ).read_text(encoding="utf-8")
        self.assertIn("bindUserService", sz_be)
        self.assertIn("ShizukuTouchUserService", sz_be)
        self.assertIn("Ma9ShizukuProvider.reconcileActiveBinder", sz_be)
        self.assertNotIn("onBinderReceived(null", "\n".join(
            line for line in sz_be.splitlines() if not line.lstrip().startswith(("*", "//"))
        ))

        sz_prov = (
            android_root / "app/src/main/java/com/ma9/host/input/Ma9ShizukuProvider.kt"
        ).read_text(encoding="utf-8")
        for token in (
            ": ShizukuProvider()",
            "METHOD_SEND_BINDER",
            "reconcileActiveBinder",
            "isRemoteBinderGranted",
            "IShizukuService.Stub.asInterface",
        ):
            self.assertIn(token, sz_prov)
        self.assertNotIn("onBinderReceived(null", "\n".join(
            line for line in sz_prov.splitlines() if not line.lstrip().startswith(("*", "//"))
        ))

        router = (
            android_root / "app/src/main/java/com/ma9/host/input/DualInputRouter.kt"
        ).read_text(encoding="utf-8")
        self.assertIn("shizuku.isReady()", router)

        self.assertEqual(PHASE1_TASK_IDS, ("screen_probe", "free_rewards", "treasure_hunt", "webhook_test"))
        self.assertEqual(PHASE2_PREP_TASK_IDS, ("latency_probe", "clear_interrupted"))
        self.assertEqual(PHASE2_PILOT_TASK_IDS,
                         ("daily_loot", "daily_events", "season_events", "multiplayer", "gauntlet", "route_test"))
        self.assertEqual(PHASE2_LOCKED_TASK_IDS, ())
        store = (android_root / "app/src/main/java/com/ma9/host/runtime/OverlayConfigStore.kt").read_text("utf-8")
        self.assertIn('TaskSlot("gauntlet", "擂台", "多人", unlocked = true)', store)
        self.assertIn('"gauntlet" to RaceOptions("duel_event"', store)
        self.assertEqual(DEFAULT_ANDROID_FREE_REWARDS_TARGETS, ("shop", "daily_goals"))

    def test_nav_explorer_observe_cache_reuses_unchanged_and_invalidates_on_sleep_or_tap(self) -> None:
        from ma9_agent.device_port import CallableDevicePort
        from ma9_agent.nav_index import NavExplorer

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data/generated").mkdir(parents=True)
            (root / "data/generated/vehicle_catalog.json").write_text('{"vehicles":[]}', encoding="utf-8")
            cap_calls = 0

            def cap():
                nonlocal cap_calls
                cap_calls += 1
                img = np.zeros((720, 1280, 3), dtype=np.uint8)
                img[645:705, 680:820] = 235
                return img

            def ocr(_img, _roi):
                return [
                    {"text": "通行证", "confidence": 0.99, "box": [90, 650, 80, 32]},
                    {"text": "赛季赛事", "confidence": 0.99, "box": [300, 650, 80, 32]},
                    {"text": "每日赛事", "confidence": 0.99, "box": [510, 650, 80, 32]},
                    {"text": "多人游戏", "confidence": 0.99, "box": [720, 650, 80, 32]},
                ]

            pause_checks = 0

            def pause_wait() -> bool:
                nonlocal pause_checks
                pause_checks += 1
                return False

            port = CallableDevicePort(
                capture_fn=cap,
                ocr_fn=ocr,
                tap_fn=lambda _x, _y, _c=0: True,
                pause_wait_fn=pause_wait,
                sleep_fn=lambda _s: None,
            )
            explorer = NavExplorer(port, root)
            explorer.observe()
            self.assertEqual(cap_calls, 1)
            # Zero-delay consecutive handoff reuses without re-running OCR
            explorer.observe(reuse_if_unchanged=True)
            self.assertEqual(cap_calls, 1)
            # Sleep invalidates immediately (preserves two-frame stationary confirmation!)
            explorer.sleep(0.32)
            explorer.observe(reuse_if_unchanged=True)
            self.assertEqual(cap_calls, 2)
            # Tap invalidates immediately
            port.tap(100, 100)
            explorer.observe(reuse_if_unchanged=True)
            self.assertEqual(cap_calls, 3)
            self.assertGreaterEqual(pause_checks, 3)

    def test_16_10_tablet_bottom_and_modal_buttons_above_720_are_recognized(self) -> None:
        from ma9_agent.nav_index import identify_screen

        # 1. Legend Pass 全部领取 anchored at y=748 on 1280x800 (16:10 Y700 canvas)
        canvas = np.full((800, 1280, 3), 24, dtype=np.uint8)
        canvas[726:770, 1040:1200] = (14, 177, 203)  # Gold-yellow BGR button at y=748 (> 720)
        canvas[14:46, 1236:1268] = 220
        canvas[14:30, 1236:1252] = 20  # High std home icon fallback
        rows_pass = [
            {"text": "免费包", "confidence": 0.96, "box": [1050, 14, 90, 26]},
            {"text": "使用传奇通行证解锁专属奖励", "confidence": 0.96, "box": [320, 180, 340, 34]},
            {"text": "全部领取", "confidence": 0.97, "box": [1075, 734, 90, 28]},
        ]
        obs_pass = identify_screen(canvas, rows_pass)
        self.assertEqual(obs_pass.node_id, "pass.rewards")
        self.assertIsNotNone(obs_pass.discovered.get("claim_all_point"))
        self.assertGreater(obs_pass.discovered["claim_all_point"][1], 720)

        # 2. Missions modal shifted vertically on 1280x800 (领取 at y=735, 立即前往赛事 at y=730)
        m_canvas = np.full((800, 1280, 3), 24, dtype=np.uint8)
        m_canvas[715:758, 1040:1185] = (14, 177, 203)  # Gold-yellow 领取 button at y=736
        rows_m = [
            {"text": "成就", "confidence": 0.96, "box": [110, 140, 60, 28]},
            {"text": "每日目标", "confidence": 0.96, "box": [270, 140, 100, 28]},
            {"text": "狂飙寻宝", "confidence": 0.96, "box": [70, 220, 120, 30]},
            {"text": "领取", "confidence": 0.96, "box": [1080, 722, 60, 28]},
            {"text": "立即前往赛事", "confidence": 0.96, "box": [160, 718, 150, 28]},
        ]
        obs_m = identify_screen(m_canvas, rows_m)
        self.assertEqual(obs_m.node_id, "missions.treasure")
        self.assertEqual(len(obs_m.discovered.get("claimable_missions", [])), 1)
        self.assertGreater(obs_m.discovered["claimable_missions"][0]["center"][1], 720)
        self.assertIsNotNone(obs_m.discovered.get("go_event_point"))
        self.assertGreater(obs_m.discovered["go_event_point"][1], 720)

    def test_free_rewards_normal_completion_and_dot_thousands_balance_parsing(self) -> None:
        from ma9_agent.mp_stats import parse_top_bar_currencies

        # 1. PP-OCRv5 dot-confused thousands separators ('18.105+', '638.580+') parse cleanly,
        #    while non-3-digit decimals ('18.5+') remain rejected.
        canvas = np.full((800, 1280, 3), 24, dtype=np.uint8)
        canvas[12:46, 642:680] = (230, 140, 20)  # Blue token icon pixels
        parsed = parse_top_bar_currencies(
            [
                {"text": "18.105+", "confidence": 0.94, "box": [704, 18, 98, 23]},
                {"text": "638.580+", "confidence": 0.95, "box": [893, 20, 101, 20]},
            ],
            frame=canvas,
        )
        self.assertEqual(parsed, {"blue_tokens": 18105, "coins": 638580})

        bad_decimal = parse_top_bar_currencies(
            [
                {"text": "18.5+", "confidence": 0.94, "box": [704, 18, 98, 23]},
                {"text": "638.58+", "confidence": 0.95, "box": [893, 20, 101, 20]},
            ],
            frame=canvas,
        )
        self.assertEqual(bad_decimal, {"blue_tokens": None, "coins": None})

        # 2. Non-stopping FreeRewardsSession completes without AttributeError on FreeRewardsReport.status
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bundle = tmp_path / "bundle"
            data = tmp_path / "data"
            (bundle / "data/generated").mkdir(parents=True)
            (bundle / "data/generated/vehicle_catalog.json").write_text('{"vehicles":[]}', encoding="utf-8")

            club_canvas = np.full((800, 1280, 3), 24, dtype=np.uint8)
            club_canvas[725:785, 900:1020] = 235  # home.club active
            club_canvas[12:46, 642:680] = (230, 140, 20)
            club_rows = [
                {"text": "通行证", "confidence": 0.98, "box": [90, 735, 80, 32]},
                {"text": "赛季赛事", "confidence": 0.98, "box": [300, 735, 80, 32]},
                {"text": "每日赛事", "confidence": 0.98, "box": [510, 735, 80, 32]},
                {"text": "俱乐部", "confidence": 0.98, "box": [930, 735, 80, 32]},
                {"text": "搜索俱乐部", "confidence": 0.98, "box": [500, 360, 180, 40]},
                {"text": "18.105+", "confidence": 0.94, "box": [704, 18, 98, 23]},
                {"text": "638.580+", "confidence": 0.95, "box": [893, 20, 101, 20]},
            ]
            session = AndroidHostSession(
                bundle_root=bundle,
                data_root=data,
                capture_fn=lambda: club_canvas,
                ocr_fn=lambda _img, _roi: club_rows,
                tap_fn=lambda _x, _y, _c=0: True,
                swipe_fn=lambda *_a: True,
                sleep_fn=lambda _s: None,
            )
            res = session.run_task("free_rewards", {"mode": "claim", "targets": ["club"]})
            self.assertTrue(res.ok, res.summary)
            self.assertEqual(res.status, "completed")
            self.assertEqual(res.report["start_balances"], [18105, 638580])
            self.assertIs(res.report["club_joined"], False)

    def test_missions_season_tab_switches_to_daily_goals_via_live_ocr_without_closing_modal(self) -> None:
        from ma9_agent.device_port import CallableDevicePort
        from ma9_agent.nav_index import NavExplorer, identify_screen

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data/generated").mkdir(parents=True)
            (root / "data/generated/vehicle_catalog.json").write_text('{"vehicles":[]}', encoding="utf-8")

            # Simulate 16:10 (1280x800) modal opening on 赛季任务 (Chapter 04, pink close X visible!)
            canvas = np.full((800, 1280, 3), 24, dtype=np.uint8)
            # Dimmed top bar + pink close X at (1208, 150) — previously could trigger modal.promo!
            canvas[135:165, 1193:1223] = (120, 40, 230)

            state = {"screen": "season"}
            taps: list[tuple[int, int]] = []

            season_rows = [
                {"text": "每日目标", "confidence": 0.96, "box": [277, 100, 68, 21]},  # center (311, 110)
                {"text": "赛季任务", "confidence": 0.96, "box": [445, 100, 65, 20]},  # center (478, 110)
                {"text": "章节04", "confidence": 0.95, "box": [110, 260, 80, 28]},
                {"text": "完成任务以获得该奖励", "confidence": 0.94, "box": [420, 210, 240, 28]},
            ]
            daily_rows = [
                {"text": "成就", "confidence": 0.96, "box": [122, 97, 42, 26]},
                {"text": "每日目标", "confidence": 0.96, "box": [277, 100, 68, 21]},
                {"text": "赛季任务", "confidence": 0.96, "box": [445, 100, 65, 20]},
                {"text": "每日目标", "confidence": 0.98, "box": [66, 178, 160, 47]},
                {"text": "连环目标", "confidence": 0.98, "box": [432, 178, 106, 32]},
            ]

            obs_season = identify_screen(canvas, season_rows)
            self.assertEqual(obs_season.node_id, "missions.season")
            self.assertEqual(obs_season.discovered["mission_tabs"]["missions.daily_goals"], [311, 110])

            def on_tap(x: int, y: int, _c: int = 0) -> bool:
                taps.append((x, y))
                # Must tap the exact live OCR center (311, 110) — NOT shifted +40px and NOT close X (1208, 150)!
                if abs(x - 311) <= 10 and abs(y - 110) <= 10:
                    state["screen"] = "daily"
                return True

            port = CallableDevicePort(
                capture_fn=lambda: canvas,
                ocr_fn=lambda _img, _roi: season_rows if state["screen"] == "season" else daily_rows,
                tap_fn=on_tap,
                sleep_fn=lambda _s: None,
            )
            explorer = NavExplorer(port, root)
            final_obs = explorer.navigate_to("missions.daily_goals", max_hops=4)
            self.assertEqual(final_obs.node_id, "missions.daily_goals")
            self.assertEqual(taps, [(311, 110)])

    def test_shop_scrolled_tabs_pillarbox_and_trade_coin_reveal_are_recognized(self) -> None:
        from ma9_agent.nav_index import identify_screen

        # 1. Scrolled lower Shop sidebar on 16:10 (1280x802) with NO back/home pixels matched (e.g. heavy cutout)
        shop_canvas = np.full((802, 1280, 3), 24, dtype=np.uint8)
        # Bright top bar (not dimmed) + gold-yellow active glyph for 狂飙寻宝
        shop_canvas[8:48, 100:1150] = 200
        shop_canvas[145:175, 84:172] = (14, 190, 220)  # Active gold-yellow text BGR for 狂飙寻宝
        lower_shop_rows = [
            {"text": "狂飙寻宝", "confidence": 0.96, "box": [84, 145, 88, 30]},
            {"text": "特殊赛事", "confidence": 0.96, "box": [82, 220, 88, 28]},
            {"text": "多人游戏", "confidence": 0.96, "box": [82, 295, 88, 28]},
            {"text": "对决", "confidence": 0.96, "box": [82, 370, 52, 28]},
            {"text": "外观自定义", "confidence": 0.96, "box": [82, 595, 110, 28]},
            {"text": "货币", "confidence": 0.96, "box": [82, 745, 54, 28]},
        ]
        obs_shop = identify_screen(shop_canvas, lower_shop_rows)
        self.assertEqual(obs_shop.node_id, "shop.packs")
        self.assertEqual(obs_shop.discovered.get("active_tab"), "狂飙寻宝")

        # 2. Pack preview modal over dimmed Missions tabs classifies as shop.pack_detail (not missions.*)
        pack_canvas = np.full((720, 1280, 3), 20, dtype=np.uint8)
        pack_rows = [
            {"text": "成就", "confidence": 0.92, "box": [122, 97, 42, 26]},
            {"text": "每日目标", "confidence": 0.92, "box": [277, 100, 68, 21]},
            {"text": "每日任务礼包", "confidence": 0.98, "box": [55, 150, 220, 38]},
            {"text": "此包内可能包含的物品", "confidence": 0.97, "box": [60, 200, 220, 26]},
            {"text": "掉落几率", "confidence": 0.98, "box": [980, 220, 110, 30]},
        ]
        self.assertEqual(identify_screen(pack_canvas, pack_rows).node_id, "shop.pack_detail")

        # 3. Trade Coins reveal with split OCR line ("多余的卡牌将被兑换为红" + "币。") -> reward.reveal
        tc_canvas = np.full((720, 1280, 3), 18, dtype=np.uint8)
        tc_rows = [
            {"text": "红币", "confidence": 0.97, "box": [204, 580, 52, 26]},
            {"text": "多余的卡牌将被兑换为红", "confidence": 0.95, "box": [520, 618, 220, 22]},
            {"text": "币。", "confidence": 0.90, "box": [204, 636, 26, 20]},
            {"text": "继续", "confidence": 0.98, "box": [1120, 650, 60, 28]},
        ]
        self.assertEqual(identify_screen(tc_canvas, tc_rows).node_id, "reward.reveal")

    def test_shop_auto_jump_to_treasure_hunt_claims_free_dice_first_and_loop_breaker_terminates(self) -> None:
        from ma9_agent.device_port import CallableDevicePort
        from ma9_agent.free_rewards import FreeRewardsSession
        from ma9_agent.nav_index import NavExplorer

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data/generated").mkdir(parents=True)
            (root / "data/generated/vehicle_catalog.json").write_text('{"vehicles":[]}', encoding="utf-8")

            # Part A: Shop auto-jumps straight to 狂飙寻宝 with gold-yellow 免费 dice visible with a verified notification badge
            shop_frame = np.full((802, 1280, 3), 24, dtype=np.uint8)
            shop_frame[8:48, 100:1150] = 200  # Bright top bar
            shop_frame[12:46, 642:680] = (230, 140, 20)  # Blue token icon
            shop_frame[585:610, 84:172] = (14, 190, 220)  # 狂飙寻宝 active gold-yellow glyph
            shop_frame[335:375, 990:1140] = (14, 177, 203)  # Gold-yellow 免费 button

            shop_frame[566:580, 225:240] = (14, 190, 220)
            claimed = {"done": False, "show": False}
            taps: list[tuple[int, int]] = []

            def shop_rows():
                if claimed["show"]:
                    claimed["show"] = False
                    return [dict(text="获得了这些奖励", confidence=.98, box=[550, 190, 180, 30])]
                rows = [
                    {"text": "高级通行证", "confidence": 0.98, "box": [84, 72, 108, 24]},
                    {"text": "卡牌包", "confidence": 0.98, "box": [84, 508, 66, 30]},
                    {"text": "狂飙寻宝", "confidence": 0.98, "box": [84, 585, 86, 25]},
                    {"text": "特殊赛事", "confidence": 0.98, "box": [82, 657, 88, 24]},
                    {"text": "18,105+", "confidence": 0.96, "box": [704, 18, 98, 23]},
                    {"text": "638,580+", "confidence": 0.96, "box": [893, 20, 101, 20]},
                    {"text": "全新促销!", "confidence": 0.96, "box": [1057, 20, 101, 23]},
                ]
                if not claimed["done"]:
                    rows.append({"text": "免费", "confidence": 0.98, "box": [1038, 342, 52, 26]})
                return rows

            def on_shop_tap(x: int, y: int, _c: int = 0) -> bool:
                taps.append((x, y))
                if abs(x - 1064) <= 25 and abs(y - 355) <= 25:
                    claimed["done"] = claimed["show"] = True
                return True

            port_a = CallableDevicePort(
                capture_fn=lambda: shop_frame,
                ocr_fn=lambda _img, _roi: shop_rows(),
                tap_fn=on_shop_tap,
                swipe_fn=lambda *_a: True,
                sleep_fn=lambda _s: None,
            )
            exp_a = NavExplorer(port_a, root, max_total_edges=15)
            rep_a = FreeRewardsSession(exp_a, mode="claim", targets=("shop",), shop_tabs=("狂飙寻宝",)).run()
            self.assertEqual(rep_a.shop_free_claimed, ["狂飙寻宝:免费包"])
            self.assertTrue(claimed["done"])
            self.assertLessEqual(exp_a.total_edges_executed, 8)

            # Part B: Adversarial oscillation (Shop <-> Missions Season Chapter 02) MUST terminate via circuit breaker!
            season_frame = np.full((802, 1280, 3), 20, dtype=np.uint8)
            season_frame[135:165, 1193:1223] = (120, 40, 230)  # Pink close X
            season_rows = [
                {"text": "成就", "confidence": 0.96, "box": [122, 100, 42, 26]},
                {"text": "每日目标", "confidence": 0.96, "box": [277, 100, 68, 21]},
                {"text": "赛季任务", "confidence": 0.96, "box": [445, 100, 65, 20]},
                {"text": "章节02", "confidence": 0.96, "box": [540, 240, 80, 28]},
                {"text": "距赛季结束剩余", "confidence": 0.95, "box": [1030, 85, 130, 22]},
            ]
            osc = {"screen": "shop"}

            def on_osc_tap(x: int, y: int, _c: int = 0) -> bool:
                # Clipboard opens season chapter 02; tapping daily_goals bounces back to shop (worst-case oscillation!)
                if osc["screen"] == "shop" and 385 <= x <= 495 and y <= 55:
                    osc["screen"] = "season"
                elif osc["screen"] == "season":
                    osc["screen"] = "shop"
                return True

            port_b = CallableDevicePort(
                capture_fn=lambda: shop_frame if osc["screen"] == "shop" else season_frame,
                ocr_fn=lambda _img, _roi: shop_rows() if osc["screen"] == "shop" else season_rows,
                tap_fn=on_osc_tap,
                swipe_fn=lambda *_a: True,
                sleep_fn=lambda _s: None,
            )
            exp_b = NavExplorer(port_b, root, max_total_edges=20)
            rep_b = FreeRewardsSession(exp_b, mode="claim", targets=("daily_goals", "club", "pass")).run()
            self.assertIn("daily_goals", rep_b.skipped_targets)
            self.assertIn(rep_b.status, ("nav_stalled", "step_limit_stopped", "completed"))
            self.assertLessEqual(exp_b.total_edges_executed, 16)

    def test_shop_mp_tab_far_right_free_pack_default_hold_club_pass_and_latency_probe(self) -> None:
        from ma9_agent.device_port import CallableDevicePort
        from ma9_agent.free_rewards import FreeRewardsSession
        from ma9_agent.nav_index import NavExplorer

        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bundle = tmp_path / "bundle"
            data = tmp_path / "data"
            (bundle / "data/generated").mkdir(parents=True)
            (bundle / "data/generated/vehicle_catalog.json").write_text('{"vehicles":[]}', encoding="utf-8")

            # 1. Shop 多人游戏 tab has its gold-yellow 免费 pack 3 horizontal swipes to the right
            #    and a yellow [!] badge on the sidebar, while top-bar 免费包! is lit!
            state = {"page": 0, "tab": "卡牌包", "claimed_mp": False}
            swipes: list[tuple[int, int, int, int]] = []

            def make_shop_frame() -> np.ndarray:
                f = np.full((802, 1280, 3), 24, dtype=np.uint8)
                f[8:48, 100:1150] = 200
                f[12:46, 642:680] = (230, 140, 20)
                if not state["claimed_mp"]:
                    f[706:719, 225:240] = (14, 190, 220)
                    f[8:48, 1005:1205] = (14, 177, 203)  # Top-bar 免费包! glowing gold-yellow
                # Distinct card artwork intensity per horizontal page so end-of-scroll detector sees motion
                f[220:650, 280:1200] = (30 + state["page"] * 25, 40 + state["page"] * 20, 55)
                if state["tab"] == "卡牌包":
                    f[508:538, 84:152] = (14, 190, 220)
                elif state["tab"] == "多人游戏":
                    f[742:770, 84:172] = (14, 190, 220)
                    if state["page"] >= 3 and not state["claimed_mp"]:
                        f[335:375, 990:1140] = (14, 177, 203)  # Gold-yellow 免费 button on page 3!
                return f

            def make_shop_rows() -> list[dict]:
                if state.pop("show", False):
                    return [dict(text="获得了这些奖励", confidence=.98, box=[550, 190, 180, 30])]
                rows = [
                    {"text": "高级通行证", "confidence": 0.98, "box": [84, 72, 108, 24]},
                    {"text": "卡牌包", "confidence": 0.98, "box": [84, 508, 66, 30]},
                    {"text": "狂飙寻宝", "confidence": 0.98, "box": [84, 585, 86, 25]},
                    {"text": "特殊赛事", "confidence": 0.98, "box": [82, 657, 88, 24]},
                    {"text": "多人游戏", "confidence": 0.98, "box": [84, 742, 88, 26]},
                    {"text": "18,105+", "confidence": 0.96, "box": [704, 18, 98, 23]},
                    {"text": "638,580+", "confidence": 0.96, "box": [893, 20, 101, 20]},
                    {"text": "免费包!" if not state["claimed_mp"] else "全新促销!", "confidence": 0.96, "box": [1057, 20, 101, 23]},
                ]
                if state["tab"] == "多人游戏" and state["page"] >= 3 and not state["claimed_mp"]:
                    rows.append({"text": "免费", "confidence": 0.98, "box": [1038, 342, 52, 26]})
                return rows

            def on_tap(x: int, y: int, _c: int = 0) -> bool:
                if x <= 230 and 725 <= y <= 785:
                    state["tab"] = "多人游戏"
                    state["page"] = 0
                elif state["tab"] == "多人游戏" and state["page"] >= 3 and abs(x - 1064) <= 30 and abs(y - 355) <= 30:
                    state["claimed_mp"] = state["show"] = True
                return True

            def on_swipe(x1: int, y1: int, x2: int, y2: int, ms: int, _c: int = 0) -> bool:
                swipes.append((x1, y1, x2, y2, ms))
                if x1 > x2 + 200 and y1 < 400 and state["tab"] == "多人游戏":
                    state["page"] = min(3, state["page"] + 1)
                return True

            port = CallableDevicePort(
                capture_fn=make_shop_frame,
                ocr_fn=lambda _img, _roi: make_shop_rows(),
                tap_fn=on_tap,
                swipe_fn=on_swipe,
                sleep_fn=lambda _s: None,
            )
            exp = NavExplorer(port, data, bundle_root=bundle, max_total_edges=25)
            rep = FreeRewardsSession(exp, mode="claim", targets=("shop",), shop_tabs=("卡牌包", "多人游戏")).run()
            self.assertEqual(rep.shop_free_claimed, ["多人游戏:免费包"])
            self.assertTrue(state["claimed_mp"])
            # Verify controlled half-viewport drags (<= 520px, >= 550ms) so Unity ScrollRect never flings past the card
            horiz_swipes = [s for s in swipes if s[0] > s[2] + 200 and s[1] < 400]
            self.assertGreaterEqual(len(horiz_swipes), 3)
            for sx1, _sy1, sx2, _sy2, dur in horiz_swipes:
                self.assertLessEqual(sx1 - sx2, 520)
                self.assertGreaterEqual(dur, 550)

            # Verify edge-clipped 免费 card right beside dark left sidebar (cx=290) is still recognized as gold-yellow
            from ma9_agent.nav_index import identify_screen

            edge_frame = np.full((802, 1280, 3), 24, dtype=np.uint8)
            edge_frame[8:48, 100:1150] = 200
            edge_frame[335:375, 250:345] = (14, 177, 203)  # Yellow button starting right at sidebar edge x=250
            edge_rows = [
                {"text": "卡牌包", "confidence": 0.98, "box": [84, 508, 66, 30]},
                {"text": "多人游戏", "confidence": 0.98, "box": [84, 742, 88, 26]},
                {"text": "免费", "confidence": 0.96, "box": [266, 342, 48, 26]},  # cx=290
            ]
            edge_obs = identify_screen(edge_frame, edge_rows)
            self.assertEqual(edge_obs.node_id, "shop.packs")
            self.assertEqual(len(edge_obs.discovered.get("free_buttons", [])), 1)

            # 2. Android free_rewards defaults to holding club & pass (resource overflow protection)
            home_club_canvas = np.full((802, 1280, 3), 24, dtype=np.uint8)
            home_club_canvas[725:785, 900:1020] = 235
            home_club_canvas[12:46, 642:680] = (230, 140, 20)
            home_club_rows = [
                {"text": "通行证", "confidence": 0.98, "box": [90, 735, 80, 32]},
                {"text": "赛季赛事", "confidence": 0.98, "box": [300, 735, 80, 32]},
                {"text": "每日赛事", "confidence": 0.98, "box": [510, 735, 80, 32]},
                {"text": "俱乐部", "confidence": 0.98, "box": [930, 735, 80, 32]},
                {"text": "18,105+", "confidence": 0.94, "box": [704, 18, 98, 23]},
                {"text": "638,580+", "confidence": 0.95, "box": [893, 20, 101, 20]},
            ]
            session = AndroidHostSession(
                bundle_root=bundle,
                data_root=data,
                capture_fn=lambda: home_club_canvas,
                ocr_fn=lambda _img, _roi: home_club_rows,
                tap_fn=lambda _x, _y, _c=0: True,
                swipe_fn=lambda *_a: True,
                sleep_fn=lambda _s: None,
                supports_multitouch=True,
                input_backend_name="shizuku_multitouch",
            )
            res_def = session.run_task("free_rewards", {"mode": "inspect"})
            self.assertTrue(res_def.ok)
            self.assertIn("已保留俱乐部/通行证", res_def.summary)
            self.assertIsNone(res_def.report["club_joined"])

            # 3. Phase-2 latency_probe runs zero-touch calibration & persists config/android_latency.json
            taps_lp: list[tuple[int, int]] = []
            session_lp = AndroidHostSession(
                bundle_root=bundle,
                data_root=data,
                capture_fn=lambda: home_club_canvas,
                ocr_fn=lambda _img, _roi: home_club_rows,
                tap_fn=lambda x, y, _c=0: (taps_lp.append((x, y)) or True),
                sleep_fn=lambda _s: None,
                supports_multitouch=True,
                input_backend_name="shizuku_multitouch",
            )
            res_lp = session_lp.run_task("latency_probe", {"samples": 5})
            self.assertTrue(res_lp.ok, res_lp.summary)
            self.assertEqual(res_lp.status, "completed")
            self.assertEqual(taps_lp, [])
            self.assertEqual(res_lp.report["input_backend"], "shizuku_multitouch")
            self.assertTrue(res_lp.report["supports_multitouch"])
            self.assertTrue(res_lp.report["phase2_ready"])
            self.assertTrue((data / LATENCY_CALIBRATION_REL).is_file())
            self.assertFalse((bundle / LATENCY_CALIBRATION_REL).exists())

    def test_daily_goals_multi_device_sync_shrinkage_16_10_hud_and_phase2_daily_loot_pilot(self) -> None:
        from ma9_agent.device_port import CallableDevicePort
        from ma9_agent.free_rewards import FreeRewardsSession
        from ma9_agent.nav_index import NavExplorer
        from ma9_agent.td_hud_reader import read_nitro_bar

        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            android_main = tmp_path / "android_main"
            data = tmp_path / "data"

            # 1. Multi-device sync shrinkage: stale gold 领取 rows vanish 3 -> 2 -> 1 -> 0 -> 0
            #    Must wait until stable and perform ZERO premature taps!
            dg_frame = np.full((802, 1280, 3), 24, dtype=np.uint8)
            for row_y in (300, 420, 540):
                dg_frame[row_y - 22 : row_y + 22, 1020:1185] = (14, 177, 203)  # Gold-yellow 领取 button BGR
            seq_counts = [3, 2, 1, 0, 0, 0]
            call_idx = {"i": 0}
            dg_taps: list[tuple[int, int]] = []

            def dg_rows() -> list[dict]:
                n = seq_counts[min(call_idx["i"], len(seq_counts) - 1)]
                call_idx["i"] += 1
                rows = [
                    {"text": "成就", "confidence": 0.96, "box": [122, 100, 42, 26]},
                    {"text": "每日目标", "confidence": 0.96, "box": [277, 100, 68, 21]},
                    {"text": "赛季任务", "confidence": 0.96, "box": [445, 100, 65, 20]},
                    {"text": "每日目标", "confidence": 0.98, "box": [66, 178, 160, 47]},
                    {"text": "连环目标", "confidence": 0.98, "box": [432, 178, 106, 32]},
                ]
                ys = (300, 420, 540)
                for k in range(n):
                    rows.append({"text": f"旧目标{k + 1}", "confidence": 0.96, "box": [450, ys[k] - 12, 120, 24]})
                    rows.append({"text": "领取", "confidence": 0.98, "box": [1085, ys[k] - 12, 54, 24]})
                return rows

            (data / "data/generated").mkdir(parents=True)
            (data / "data/generated/vehicle_catalog.json").write_text('{"vehicles":[]}', encoding="utf-8")
            port_dg = CallableDevicePort(
                capture_fn=lambda: dg_frame,
                ocr_fn=lambda _img, _roi: dg_rows(),
                tap_fn=lambda x, y, _c=0: (dg_taps.append((x, y)) or True),
                sleep_fn=lambda _s: None,
            )
            exp_dg = NavExplorer(port_dg, data, max_total_edges=12)
            rep_dg = FreeRewardsSession(exp_dg, mode="claim", targets=("daily_goals",)).run()
            self.assertEqual(rep_dg.daily_goals_claimed, [])
            # No tap inside the mission list area (y >= 200) — only possible modal close X (y < 200)
            self.assertEqual([pt for pt in dg_taps if pt[1] >= 200], [])

            # 2. 16:10 tall tablet (1280x802) top-anchored HUD crops 1:1 without squashing to 720
            f_720 = np.full((720, 1280, 3), 20, dtype=np.uint8)
            f_802 = np.full((802, 1280, 3), 20, dtype=np.uint8)
            # Yellow nitro bar filling 50% of [x=438..842, y=38..52]
            for frm in (f_720, f_802):
                frm[38:52, 438:640] = (15, 220, 245)  # BGR yellow
            r720 = read_nitro_bar(f_720)
            r802 = read_nitro_bar(f_802)
            self.assertAlmostEqual(r802.nitro_fill, r720.nitro_fill, delta=0.02)
            self.assertGreater(r802.nitro_fill, 0.40)

            # 3. Phase-2 full_data bundle staging includes strategies + td_progress_digits.npz + pure-ASCII CN top CSV,
            #    strictly excluding user_garage_catalog_overlay.json and ANY non-ASCII filenames (aapt2 safe!)
            manifest = stage_android_bundle(ROOT, android_main, model_root=model_checkout(ROOT), full_data=True)
            bundle_root = android_main / "assets/ma9_bundle"
            self.assertFalse(manifest["personal_data_included"])
            self.assertTrue((bundle_root / "data/generated/td_progress_digits.npz").is_file())
            self.assertTrue((bundle_root / "data/generated/all_261_strategies_v2.json").is_file())
            self.assertTrue((bundle_root / "data/generated/gauntlet_strategies_v2.json").is_file())
            self.assertTrue((bundle_root / "data/sources/cn_max_rank_catalog.csv").is_file())
            self.assertFalse((bundle_root / "data/generated/user_garage_catalog_overlay.json").exists())
            for sub in ("data", "ocr", "assets/resource/image/daily_loot", "assets/resource/image/daily_events"):
                for staged_file in (bundle_root / sub).rglob("*"):
                    if staged_file.is_file():
                        rel_ascii = str(staged_file.relative_to(bundle_root))
                        self.assertTrue(rel_ascii.isascii(), f"non-ASCII staged asset breaks aapt2: {rel_ascii}")
            from ma9_agent.mp_car_selection import max_rank_catalog

            self.assertGreater(len(max_rank_catalog(bundle_root)), 100)

            # 4. Phase-2 daily_loot pilot gates live race on Shizuku multi-touch & runs inspect cleanly on dual-root
            data_p2 = tmp_path / "data_p2"
            sess_no_sz = AndroidHostSession(
                bundle_root=bundle_root,
                data_root=data_p2,
                capture_fn=lambda: f_802,
                ocr_fn=lambda _img, _roi: [],
                sleep_fn=lambda _s: None,
                supports_multitouch=False,
            )
            res_gate = sess_no_sz.run_task("daily_loot", {"mode": "race", "rounds": 1})
            self.assertFalse(res_gate.ok)
            self.assertEqual(res_gate.status, "shizuku_required")

            sess_ok = AndroidHostSession(
                bundle_root=bundle_root,
                data_root=data_p2,
                capture_fn=lambda: f_802,
                ocr_fn=lambda _img, _roi: [],
                sleep_fn=lambda _s: None,
                supports_multitouch=True,
                input_backend_name="shizuku_multitouch",
            )
            self.assertEqual(sess_no_sz.run_task("daily_events", {"mode": "race"}).status, "shizuku_required")
            for bad in ({"refill": True}, {"rounds": 2}, {"mode": "claim"}, {"event": "unknown"}):
                self.assertFalse(sess_ok.run_task("daily_events", bad).ok)
            from unittest.mock import patch
            from ma9_agent.daily_events import Ready
            from ma9_agent.engine.bridge import BridgeSummary
            from ma9_agent.engine.campaign import Report

            def preview(session):
                self.assertFalse(session.racing or session.refill.enabled)
                self.assertTrue(session.vehicles)
                self.assertEqual(session.bundle_root, bundle_root)
                self.assertEqual(session.root, data_p2)
                self.assertTrue(session.log.is_relative_to(data_p2))
                session.record("preview")
                session.ready = Ready("demo", 2000, 6, 6, 10)
                session.level, session.stage_price, session.unlimited_fuel = 1, 1, False

            preview_result = BridgeSummary(
                True, "dry_run_ready", "preview", 0, 0, 0, Report("finished", "", {}), session="engine-test",
            )
            with patch("ma9_agent.engine.bridge.execute_bridged_job", return_value=preview_result) as execute:
                for event, mode_key in (("D", "daily.cups"), ("hunt", "daily.hunt"), ("condition", "daily.condition")):
                    result = sess_ok.run_task("daily_events", {"event": event})
                    self.assertEqual(result.status, "completed", result.summary)
                    self.assertEqual(execute.call_args.kwargs["mode_key"], mode_key)
                    self.assertTrue(execute.call_args.kwargs["preview"])
                    self.assertTrue(execute.call_args.kwargs["strict_rounds"])
            import time
            for event, klass in (("special", "SpecialEventSession"), ("rampage", "WeekendRampageSession")):
                with patch("ma9_agent.season_special." + klass + ".play", preview), patch(
                        "ma9_agent.android_season.recover_navigation", return_value=True) as nav:
                    result = sess_ok.run_task("season_events", {"event": event})
                    self.assertEqual(result.status, "completed", result.summary)
                    self.assertTrue(nav.call_args.kwargs["menu_only"])
                    self.assertEqual(nav.call_args.args[1], bundle_root)
                with self.assertRaises(ValueError):
                    sess_ok._run_ticket_event("season_events", {"event": event, "refill": True}, time.monotonic())
                self.assertEqual(sess_no_sz._run_ticket_event("season_events", {"event": event, "mode": "race"},
                                                            time.monotonic()).status, "shizuku_required")

            res_ins = sess_ok.run_task("daily_loot", {"mode": "inspect"})
            self.assertTrue(res_ins.ok, res_ins.summary)
            self.assertEqual(res_ins.status, "completed")
            self.assertTrue(any((data_p2 / "debug/daily_loot").rglob("1.png")))
            self.assertFalse((bundle_root / "debug").exists())

    def test_daily_recovery_home_control_cross_aspect_and_no_auto_jump_gui(self) -> None:
        from types import SimpleNamespace
        from ma9_agent.daily_recovery import _strip, home_control

        def make_session(frame: np.ndarray, rows: list[dict]):
            text = "".join(r["text"].replace(" ", "") for r in rows)
            return SimpleNamespace(
                frame=frame,
                rows=rows,
                text=text,
                match=lambda *_args, **_kw: None,
            )

        # 1. 16:10 tall tablet (1280x802): bottom nav tabs sit at y ~ 748 (NOT 720p y=666!)
        f_16_10 = np.full((802, 1280, 3), 24, dtype=np.uint8)
        # Single-player tab active on right; Daily tab unselected at (535, 748)
        f_16_10[732:786, 1080:1200] = 235
        rows_unselected = [
            {"text": "通行证", "confidence": 0.98, "box": [70, 735, 80, 30]},
            {"text": "赛季赛事", "confidence": 0.98, "box": [280, 735, 92, 30]},
            {"text": "每日", "confidence": 0.98, "box": [512, 725, 48, 22]},
            {"text": "赛事", "confidence": 0.98, "box": [512, 750, 48, 22]},
            {"text": "多人游戏", "confidence": 0.98, "box": [700, 735, 96, 30]},
            {"text": "俱乐部", "confidence": 0.98, "box": [920, 735, 80, 30]},
            {"text": "单人模式", "confidence": 0.98, "box": [1100, 735, 92, 30]},
        ]
        res_unselected = home_control(make_session(f_16_10, rows_unselected))
        self.assertIsNotNone(res_unselected)
        self.assertFalse(res_unselected[0])
        self.assertAlmostEqual(res_unselected[1][0], 536, delta=5)
        self.assertGreater(res_unselected[1][1], 720)

        # 2. 16:10 with home.daily selected (bright white tab fill) + "探索赛事" CTA at bottom-anchored y=612
        f_daily_16_10 = np.full((802, 1280, 3), 24, dtype=np.uint8)
        f_daily_16_10[730:786, 470:600] = 240
        rows_daily = list(rows_unselected) + [
            {"text": "探索赛事", "confidence": 0.98, "box": [975, 595, 110, 34]},
        ]
        res_explore = home_control(make_session(f_daily_16_10, rows_daily))
        self.assertEqual(res_explore, (True, (1030, 612)))

        # 3. 16:10 with home.daily active + "领取" CTA (unclaimed daily event reward variant)
        rows_daily_claim = list(rows_unselected) + [
            {"text": "领取", "confidence": 0.98, "box": [995, 596, 66, 32]},
        ]
        res_claim = home_control(make_session(f_daily_16_10, rows_daily_claim))
        self.assertEqual(res_claim, (True, (1028, 612)))

        # 4. Club tab active with "领取" MUST NOT tap Club's Claim; must switch to Daily tab first!
        f_club_16_10 = np.full((802, 1280, 3), 24, dtype=np.uint8)
        f_club_16_10[730:786, 900:1020] = 240
        res_club = home_control(make_session(f_club_16_10, rows_daily_claim))
        self.assertIsNotNone(res_club)
        self.assertFalse(res_club[0])
        self.assertAlmostEqual(res_club[1][0], 536, delta=5)

        # 5. Risk word on screen blocks fallback completely
        res_risk = home_control(
            make_session(
                f_daily_16_10,
                rows_daily + [{"text": "确认购买", "confidence": 0.99, "box": [540, 320, 120, 36]}],
            )
        )
        self.assertIsNone(res_risk)

        # 5b. Live 720p Multiplayer-tab glare: "赛季赛事"'s "赛事" at x=374 must NEVER
        # be mistaken for Daily Events; midpoint between 赛季 and 多人 targets Daily (~589).
        f_720p_mp = np.full((720, 1280, 3), 24, dtype=np.uint8)
        f_720p_mp[640:706, 730:860] = 240  # Multiplayer tab active
        rows_mp_glare = [
            {"text": "通行证", "confidence": 0.99, "box": [101, 661, 96, 43]},
            {"text": "传奇", "confidence": 0.99, "box": [142, 637, 54, 36]},
            {"text": "赛事", "confidence": 0.99, "box": [341, 664, 67, 38]},
            {"text": "赛季", "confidence": 0.99, "box": [353, 641, 53, 31]},
            {"text": "游戏", "confidence": 0.99, "box": [761, 661, 71, 43]},
            {"text": "多人", "confidence": 0.99, "box": [772, 639, 53, 33]},
            {"text": "俱乐部", "confidence": 0.92, "box": [942, 664, 95, 38]},
            {"text": "我的", "confidence": 0.99, "box": [981, 641, 53, 31]},
            {"text": "模式", "confidence": 0.99, "box": [1177, 659, 73, 46]},
            {"text": "单人", "confidence": 0.94, "box": [1190, 639, 54, 32]},
        ]
        res_glare = home_control(make_session(f_720p_mp, rows_mp_glare))
        self.assertIsNotNone(res_glare)
        self.assertFalse(res_glare[0])
        self.assertAlmostEqual(res_glare[1][0], 589, delta=10)
        # Without >=3 surrounding Home tabs, standalone 赛季赛事's "赛事" must return None.
        res_partial = home_control(make_session(f_720p_mp, rows_mp_glare[2:6]))
        self.assertIsNone(res_partial)
        # When Daily's own 每日/赛事 ARE present alongside 赛季赛事's 赛事, do not skew left!
        rows_both = rows_mp_glare + [
            {"text": "每日", "confidence": 0.99, "box": [562, 641, 52, 31]},
            {"text": "赛事", "confidence": 0.99, "box": [550, 665, 64, 36]},
        ]
        res_both = home_control(make_session(f_720p_mp, rows_both))
        self.assertIsNotNone(res_both)
        self.assertFalse(res_both[0])
        self.assertAlmostEqual(res_both[1][0], 585, delta=5)

        # 6. _strip projects gallery strip down by +82px on 16:10 (1280x802)
        f_strip = np.zeros((802, 1280, 3), dtype=np.uint8)
        f_strip[614:701, 100:1180] = 180
        self.assertGreater(_strip(f_strip).mean(), 170.0)

        # 7. Android GUI contract: background only on recovery in MainActivity, full floating console present
        main_kt = (ROOT / "android/app/src/main/java/com/ma9/host/ui/MainActivity.kt").read_text(encoding="utf-8")
        self.assertEqual([ln.strip() for ln in main_kt.splitlines() if "moveTaskToBack" in ln],
                         ["if (recovering) moveTaskToBack(true)"])
        overlay_pkg = "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted((ROOT / "android/app/src/main/java/com/ma9/host/overlay").glob("*.kt"))
        )
        self.assertIn("OverlayMode.BALL", overlay_pkg)
        self.assertTrue("开始执行" in overlay_pkg or "执行勾选队列" in overlay_pkg)
        self.assertTrue(
            (ROOT / "android/app/src/main/java/com/ma9/host/runtime/OverlayConfigStore.kt").is_file()
        )

    def test_promo_beside_slot2_loot_card_image_driven_on_16_10(self) -> None:
        from unittest.mock import Mock, patch
        import cv2
        from ma9_agent.daily_loot import Loot

        def paste_img(canvas: np.ndarray, rel: str, x: int, y: int) -> None:
            pic = cv2.imread(str(ROOT / "assets/resource/image" / rel))
            h, w = pic.shape[:2]
            canvas[y : y + h, x : x + w] = pic

        # Test both center-anchored (y=572) and bottom-anchored (y=613) slot #2 positions on 16:10 (1280x802),
        # with split 2-line promo OCR and NO red countdown strip (pure image-driven match!)
        for card_top in (572, 613):
            with self.subTest(card_top=card_top):
                s = Loot(None, ROOT, ROOT)
                s.frame = np.zeros((802, 1280, 3), dtype=np.uint8)
                s.frame[:50] = 240  # Bright top bar
                # 1px shifted back arrow (Android SurfaceFlinger tolerance)
                for ax, ay in ((33, 28), (43, 16), (43, 40)):
                    s.frame[ay : ay + 5, ax : ax + 5] = 20
                paste_img(s.frame, "daily_events/tickets.png", 1050, 87)
                # Slot #2 daily car loot card around x=350 (card center ~385, card_top + 39)
                paste_img(s.frame, "daily_events/promo_loot_card.png", 350, card_top)

                s.rows = [
                    {"text": "限时充值奖励", "confidence": 0.91, "box": [82, 225, 220, 42]},
                    {"text": "充值赛事", "confidence": 0.89, "box": [82, 278, 120, 26]},
                    {"text": "赛事期间进行购买，领取稀有奖励。", "confidence": 0.88, "box": [82, 308, 360, 28]},
                    {"text": "精选奖励", "confidence": 0.96, "box": [920, 340, 120, 32]},
                    {"text": "10/10", "confidence": 0.98, "box": [1150, 92, 68, 28]},
                    {"text": "0", "confidence": 0.95, "box": [455, card_top - 42, 20, 22]},
                ]
                s.text = "".join(r["text"] for r in s.rows)

                with patch("ma9_agent.daily_loot.read_balances", return_value=(18105, 638580)):
                    # Without zero-ticket badge image -> MUST refuse!
                    self.assertIsNone(s.free_card_beside_promo())
                    # Paste zero-ticket badge relative to the slot #2 card -> MUST locate exact center!
                    paste_img(s.frame, "daily_events/promo_free_ticket.png", 426, card_top - 46)
                    res = s.free_card_beside_promo()
                    self.assertIsNotNone(res)
                    self.assertAlmostEqual(res[0], 385, delta=3)
                    self.assertEqual(res[1], (18105, 638580))
                    self.assertAlmostEqual(s._promo_card_point[1], card_top + 39, delta=3)
                    # Extra spend word outside left promo banner -> MUST veto!
                    s.rows.append({"text": "确认购买", "confidence": 0.95, "box": [940, 560, 110, 32]})
                    self.assertIsNone(s.free_card_beside_promo())

    def test_16_10_overlay_dock_zero_badge_ocr_and_post_promo_loot_chain(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import Mock
        import cv2
        from ma9_agent.car_slots import daily_head, stationary
        from ma9_agent.daily_event_screen import is_zero_ticket_badge_text
        from ma9_agent.daily_loot import Loot
        from ma9_agent.mp_classic_screen import read_mp_detail_status
        from ma9_agent.vehicle_detail_stars import detail_star_check

        # 1. The action banner and floating ball use the shared display geometry.
        overlay_pkg = "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted((ROOT / "android/app/src/main/java/com/ma9/host/overlay").glob("*.kt"))
        )
        self.assertIn("OverlayDisplayGeometry.telemetry(", overlay_pkg)
        self.assertIn("OverlayDisplayGeometry.computeBallRect(", overlay_pkg)
        self.assertNotIn("longSide * 0.24f", overlay_pkg)
        self.assertIn("fun setCaptureStealth", overlay_pkg)
        self.assertNotIn("longSide * 0.54f", overlay_pkg)

        # 2. Zero-ticket OCR badge tolerances & strict spend/digit rejections
        for valid in ("", "0", "今0", "今0面", "△0", "◇0", "▲0", "令0", "A0", "令0工", "令0T"):
            self.assertTrue(is_zero_ticket_badge_text(valid), msg=f"should allow {valid!r}")
        for invalid in ("今1", "¥0", "￥0", "$0", "0元", "0券", "01", "2", "10", "00", "今O", "AO", "充值", "元0", "四0", "T0", "购买"):
            self.assertFalse(is_zero_ticket_badge_text(invalid), msg=f"must reject {invalid!r}")

        # 3. 16:10 (802x1280) car_slots.stationary, daily_head, _loot_origin, card_ready at 1.1139x tall scale
        sc = 802.0 / 720.0
        rng = np.random.default_rng(42)
        f_list = rng.integers(15, 70, size=(802, 1280, 3), dtype=np.uint8)
        self.assertTrue(stationary(f_list, f_list.copy()))
        self.assertFalse(stationary(np.zeros((900, 1600, 3), dtype=np.uint8), np.zeros((900, 1600, 3), dtype=np.uint8)))

        # Paint empty left margin + scaled first-column borders at x ~ 96 * sc (~107)
        m0, m1 = int(round(49 * sc)), int(round(89 * sc))
        b0, b1 = int(round(92 * sc)), int(round(102 * sc))
        for ry in (210, 450):
            y0 = int(round(ry * sc))
            y1 = min(802, y0 + int(round(196 * sc)))
            f_list[y0:y1, m0 : b0] = 24
            f_list[y0:y1, b0:b1] = 235
        self.assertTrue(Loot._loot_origin(f_list))
        self.assertTrue(daily_head(f_list))

        # Scaled KTM card (3 full stars + green fuel badge at 1.1139x)
        loot = Loot(None, ROOT, ROOT)
        loot.frame = np.zeros((802, 1280, 3), dtype=np.uint8)
        ktm_tpl = cv2.imread(str(ROOT / "assets/resource/image/daily_loot/ktm.png"))
        ktm_scaled = cv2.resize(
            ktm_tpl,
            (int(round(ktm_tpl.shape[1] * sc)), int(round(ktm_tpl.shape[0] * sc))),
            interpolation=cv2.INTER_LINEAR,
        )
        px, py = 740, 510
        loot.frame[py : py + ktm_scaled.shape[0], px : px + ktm_scaled.shape[1]] = ktm_scaled
        matched_pt = loot.match("ktm", loot._car_search_bounds(), 0.91)
        self.assertIsNotNone(matched_pt)
        cx, cy = matched_pt
        self.assertAlmostEqual(loot._car_scale("ktm"), sc, places=2)
        loot.frame[
            cy + int(round(95 * sc)) : cy + int(round(128 * sc)),
            cx - int(round(390 * sc)) : cx - int(round(291 * sc)),
        ] = (20, 220, 180)
        for i in range(3):
            sx = cx - int(round((367 - 20 * i) * sc))
            loot.frame[cy - int(round(78 * sc)) : cy - int(round(69 * sc)), sx - 5 : sx + 6] = (35, 225, 240)
        self.assertTrue(loot.card_ready("ktm", matched_pt))

        # 4. Scaled 16:10 Vehicle Detail stars + bottom-right TD_ON & PLAY status
        f_det = np.zeros((802, 1280, 3), dtype=np.uint8)
        for x_ref in (181, 205, 228):
            sx, sy = int(round(x_ref * sc)), int(round(96 * sc))
            f_det[sy - 5 : sy + 6, sx - 5 : sx + 6] = (30, 210, 240)  # BGR gold
        star_res = detail_star_check(f_det, {"min_stars": 3, "max_missing_stars": 0})
        self.assertIsNone(star_res["reason"])
        self.assertEqual((star_res["lit"], star_res["total"]), (3, 3))

        stx = int(round(1280 - (1280 - 820) * sc))
        sty = int(round(802 - (720 - 650) * sc))
        f_det[sty : sty + int(round(36 * sc)), stx : stx + int(round(68 * sc))] = (20, 245, 190)
        f_det[697:772, 980:1240] = (20, 245, 190)
        det_status = read_mp_detail_status(
            f_det,
            [
                {"text": "6/6", "confidence": 0.98, "box": [550, 700, 70, 30]},
                {"text": "开始", "confidence": 0.98, "box": [1065, 718, 80, 34]},
            ],
            require_verified_fuel=True,
        )
        self.assertTrue(det_status.touchdrive_on)
        self.assertTrue(det_status.playable)

        # 5. Android settle() toggles overlay stealth ON and guarantees OFF in finally
        stealth_calls: list[bool] = []
        ctx = SimpleNamespace(
            storage=None,
            set_overlay_stealth=lambda flag: (stealth_calls.append(flag) or True),
        )
        loot_ctx = Loot(ctx, ROOT, ROOT)
        loot_ctx.read = Mock()
        loot_ctx._settle_inner = Mock(return_value=(100, 5200))
        self.assertEqual(loot_ctx.settle((100, 1000)), (100, 5200))
        self.assertEqual(stealth_calls, [True, False])

    def test_account_conflict_four_mode_policies_and_overlay_contract(self) -> None:
        from ma9_agent.account_conflict import (
            ACCOUNT_CONFLICT_POLICIES,
            AccountConflictInterruption,
            conflict_policy_label_zh,
            conflict_policy_wait_minutes,
            normalize_conflict_policy,
            verified_conflict_close_target,
        )
        from ma9_agent.device_port import CallableDevicePort
        from ma9_agent.nav_index import NavExplorer, identify_screen

        # 1. Policy normalizer, labels, and wait durations
        self.assertEqual(ACCOUNT_CONFLICT_POLICIES, ("stop", "immediate", "30m", "60m"))
        for raw, expected, mins, zh in (
            (None, "stop", None, "不顶"),
            (False, "stop", None, "不顶"),
            ("stop", "stop", None, "不顶"),
            ("不顶", "stop", None, "不顶"),
            ("unknown_value", "stop", None, "不顶"),
            ("immediate", "immediate", 0, "立刻"),
            ("立刻", "immediate", 0, "立刻"),
            (0, "immediate", 0, "立刻"),
            ("30m", "30m", 30, "30分钟"),
            ("30分钟", "30m", 30, "30分钟"),
            (30, "30m", 30, "30分钟"),
            ("60m", "60m", 60, "60分钟"),
            ("60分钟", "60m", 60, "60分钟"),
            (60, "60m", 60, "60分钟"),
        ):
            self.assertEqual(normalize_conflict_policy(raw), expected)
            self.assertEqual(conflict_policy_wait_minutes(raw), mins)
            self.assertEqual(conflict_policy_label_zh(raw), zh)

        # 2. 16:10 (1280x802) live concurrent-login popup recognition & spend/confirm veto
        conflict_frame = np.full((802, 1280, 3), 24, dtype=np.uint8)
        conflict_frame[269:305, 1064:1100] = (80, 20, 235)  # BGR pink [X] centered at ~(1082, 287)
        conflict_rows = [
            {"text": "检测到并行存取行为", "confidence": 0.99, "box": [470, 268, 340, 36]},
            {"text": "该账号从另一台设备登录。", "confidence": 0.98, "box": [445, 392, 390, 30]},
        ]
        self.assertIsNone(verified_conflict_close_target(conflict_frame, conflict_rows))
        # A uniform tile is a veto. The white X must also be visible.
        yy, xx = np.indices((18, 18))
        ink = np.minimum(abs(xx-yy), abs(xx+yy-17)) <= 2
        conflict_frame[278:296, 1073:1091][ink] = 245
        pt = verified_conflict_close_target(conflict_frame, conflict_rows)
        self.assertIsNotNone(pt)
        self.assertAlmostEqual(pt[0], 1082, delta=2)
        self.assertAlmostEqual(pt[1], 287, delta=2)
        for title in ("检测到並行存取行为", "检测到並行存取行為"):
            heading = dict(conflict_rows[0], text=title)
            self.assertEqual(verified_conflict_close_target(conflict_frame, [heading, conflict_rows[1]]), pt)
            self.assertIsNone(verified_conflict_close_target(conflict_frame, [heading]))
            self.assertIsNone(verified_conflict_close_target(
                conflict_frame, [dict(heading, confidence=.59), conflict_rows[1]]))
            self.assertIsNone(verified_conflict_close_target(
                conflict_frame, [heading, conflict_rows[1], dict(heading, text="确认购买", confidence=.05)]))

        # A confirmed conflict title cannot overrule the visual price veto.
        # OCR deliberately sees neither purchase button in this sample.
        from ma9_agent.currency_guard import is_forbidden_purchase_visual
        blocked = conflict_frame.copy()
        blocked[194:199, 180:1100] = 230
        blocked[361:401, 145:160] = (190, 90, 30)
        blocked[361:401, 185:1100] = (80, 50, 35)
        blocked[551:636, 295:585] = 250
        blocked[551:636, 695:985] = (40, 245, 200)
        self.assertTrue(is_forbidden_purchase_visual(blocked))
        self.assertIsNone(verified_conflict_close_target(blocked, conflict_rows))
        for bad_word in ("确认", "购买", "点券", "¥6"):
            for confidence in (.03, .95):
                self.assertIsNone(
                    verified_conflict_close_target(
                        conflict_frame,
                        conflict_rows + [{"text": bad_word, "confidence": confidence, "box": [600, 480, 80, 30]}],
                    )
                )

        # Must NEVER misclassify as modal.promo (modal_close_x must remain None!)
        obs_conflict = identify_screen(conflict_frame, conflict_rows)
        self.assertEqual(obs_conflict.node_id, "modal.account_conflict")
        self.assertIsNone(obs_conflict.modal_close_x)

        # 3. NavExplorer & AndroidHostSession across all 4 modes + mid-wait stop + anti-ping-pong cap
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bundle = tmp_path / "bundle"
            data = tmp_path / "data"
            (bundle / "data/generated").mkdir(parents=True)
            (bundle / "data/generated/vehicle_catalog.json").write_text('{"vehicles":[]}', encoding="utf-8")

            taps_nav: list[tuple[int, int]] = []
            nav_port = CallableDevicePort(
                capture_fn=lambda: conflict_frame.copy(),
                ocr_fn=lambda _img, _roi: list(conflict_rows),
                tap_fn=lambda x, y, _c=0: (taps_nav.append((x, y)) or True),
                sleep_fn=lambda _s: None,
            )
            with self.assertRaises(AccountConflictInterruption):
                NavExplorer(nav_port, bundle).observe()
            self.assertEqual(taps_nav, [])

            # A ticket task must detect the conflict before constructing the
            # workflow or sending a gameplay tap. Stop never dismisses it.
            blocked = AndroidHostSession(
                bundle, data,
                capture_fn=lambda: conflict_frame.copy(),
                ocr_fn=lambda _img, _roi: list(conflict_rows),
                tap_fn=lambda x, y, _c=0: (taps_nav.append((x, y)) or True),
                supports_multitouch=True,
                sleep_fn=lambda _s: None,
            )
            for mode in ("preview", "race"):
                for event in ("D", "hunt", "condition"):
                    result = blocked.run_task("daily_events", {"mode": mode, "event": event,
                                                                "account_conflict_policy": "stop"})
                    self.assertEqual(result.status, "account_conflict_stopped")
                    self.assertFalse(result.ok)
                    self.assertFalse(blocked.context.event_start_attempted)
            self.assertEqual(taps_nav, [])

            # Clean 16:10 home.club lobby frame after [X] reconnect
            lobby_frame = np.full((802, 1280, 3), 24, dtype=np.uint8)
            lobby_frame[727:787, 900:1020] = 235  # bottom club tab active
            lobby_frame[12:46, 642:680] = (230, 140, 20)  # top-bar blue token icon
            lobby_rows = [
                {"text": "59,067+", "confidence": 0.98, "box": [704, 18, 96, 22]},
                {"text": "62,448,167+", "confidence": 0.98, "box": [892, 18, 126, 22]},
                {"text": "通行证", "confidence": 0.99, "box": [90, 742, 80, 30]},
                {"text": "每日赛事", "confidence": 0.99, "box": [510, 742, 90, 30]},
                {"text": "俱乐部", "confidence": 0.99, "box": [920, 742, 80, 30]},
            ]

            def run_policy_case(
                policy_val: str | None,
                *,
                stay_kicked: bool = False,
                stop_after_sleep_s: float | None = None,
            ):
                reconnected_online = False
                taps: list[tuple[int, int]] = []
                slept_total = 0.0
                stop_flag = False
                logs: list[str] = []

                def cap():
                    return lobby_frame.copy() if (reconnected_online and not stay_kicked) else conflict_frame.copy()

                def ocr(_img, _roi):
                    return list(lobby_rows) if (reconnected_online and not stay_kicked) else list(conflict_rows)

                def tap(x: int, y: int, _c: int = 0) -> bool:
                    nonlocal reconnected_online
                    taps.append((x, y))
                    if abs(x - 1082) <= 10 and abs(y - 287) <= 10 and not stay_kicked:
                        reconnected_online = True
                    return True

                def fake_sleep(sec: float) -> None:
                    nonlocal slept_total, stop_flag
                    slept_total += float(sec)
                    if stop_after_sleep_s is not None and slept_total >= stop_after_sleep_s:
                        stop_flag = True

                host = AndroidHostSession(
                    bundle,
                    data,
                    capture_fn=cap,
                    ocr_fn=ocr,
                    tap_fn=tap,
                    stop_fn=lambda: stop_flag,
                    sleep_fn=fake_sleep,
                    log_fn=logs.append,
                )
                params: dict[str, object] = {
                    "targets": ["club"],  # zero-tap target once back on home.club
                    "conflict_sleep_chunk_s": 60.0,
                    "max_conflict_reconnects": 2,
                }
                if policy_val is not None:
                    params["account_conflict_policy"] = policy_val
                res = host.run_task("free_rewards", params)
                return res, taps, slept_total, logs

            # Case A: Explicit "stop" (不顶) -> ZERO taps, safe stop preserving popup
            res_stop, taps_stop, _, logs_stop = run_policy_case("stop")
            self.assertFalse(res_stop.ok)
            self.assertEqual(res_stop.status, "account_conflict_stopped")
            self.assertEqual(taps_stop, [])
            self.assertTrue(any("不顶" in line for line in logs_stop))

            # Case B: "immediate" (立刻) -> 1 tap on pink [X], reconnects & finishes task
            res_now, taps_now, slept_now, logs_now = run_policy_case("immediate")
            self.assertTrue(res_now.ok)
            self.assertEqual(len(taps_now), 1)
            self.assertLess(slept_now, 15.0)
            self.assertTrue(any("重连成功" in line for line in logs_now))

            # Case C: "30m" (30分钟) -> sleeps >= 1800s, re-verifies popup, taps [X] once, finishes task
            res_30, taps_30, slept_30, logs_30 = run_policy_case("30m")
            self.assertTrue(res_30.ok)
            self.assertEqual(len(taps_30), 1)
            self.assertGreaterEqual(slept_30, 1800.0)
            self.assertTrue(any("30 分钟后尝试重连" in line for line in logs_30))
            default, taps_default, slept_default, _ = run_policy_case(None)
            self.assertTrue(default.ok)
            self.assertEqual(len(taps_default), 1)
            self.assertGreaterEqual(slept_default, 1800.0)

            # Case D: "60m" (60分钟) -> sleeps >= 3600s, re-verifies popup, taps [X] once, finishes task
            res_60, taps_60, slept_60, _ = run_policy_case("60m")
            self.assertTrue(res_60.ok)
            self.assertEqual(len(taps_60), 1)
            self.assertGreaterEqual(slept_60, 3600.0)

            # Case E: User clicks Stop mid-wait during "60m" -> instant cancel, ZERO taps
            res_cancel, taps_cancel, slept_cancel, _ = run_policy_case("60m", stop_after_sleep_s=120.0)
            self.assertTrue(res_cancel.ok)
            self.assertEqual(res_cancel.status, "stopped")
            self.assertEqual(taps_cancel, [])
            self.assertLess(slept_cancel, 240.0)

            # Case F: Anti-ping-pong cap -> immediate re-kick during reconnect stops cleanly
            res_cap, taps_cap, _, _ = run_policy_case("immediate", stay_kicked=True)
            self.assertFalse(res_cap.ok)
            self.assertEqual(res_cap.status, "re_kicked_during_reconnect")
            self.assertEqual(len(taps_cap), 1)

            # An inflated caller limit cannot turn a second kick into a second takeover.
            online_frames_left = 0
            ping_pong_taps: list[tuple[int, int]] = []

            def pp_cap():
                nonlocal online_frames_left
                if online_frames_left > 0:
                    online_frames_left -= 1
                    return lobby_frame.copy()
                return conflict_frame.copy()

            def pp_ocr(img, _roi):
                # Check if img is lobby_frame by bottom active tab brightness
                return list(lobby_rows) if int(img[750, 950, 0]) > 150 else list(conflict_rows)

            def pp_tap(x: int, y: int, _c: int = 0) -> bool:
                nonlocal online_frames_left
                ping_pong_taps.append((x, y))
                if abs(x - 1082) <= 10 and abs(y - 287) <= 10:
                    online_frames_left = 2  # enough to pass 2-frame reconnect check, then kicked again
                return True

            pp_host = AndroidHostSession(
                bundle,
                data,
                capture_fn=pp_cap,
                ocr_fn=pp_ocr,
                tap_fn=pp_tap,
                sleep_fn=lambda _s: None,
            )
            res_pp = pp_host.run_task(
                "free_rewards",
                {"targets": ["club"], "account_conflict_policy": "immediate", "max_conflict_reconnects": 2},
            )
            self.assertFalse(res_pp.ok)
            self.assertEqual(res_pp.status, "account_conflict_retry_limit")
            self.assertEqual(len(ping_pong_taps), 1)
            self.assertEqual(res_pp.report["conflict_detections"], 2)

        # 4. Kotlin overlay / store / codec contract for 4-mode 顶号处理
        android_java = ROOT / "android/app/src/main/java/com/ma9/host"
        prefs_kt = (android_java / "overlay/OverlayPrefs.kt").read_text(encoding="utf-8")
        tabs_kt = (android_java / "overlay/OverlayConsoleTabs.kt").read_text(encoding="utf-8")
        codec_kt = (android_java / "overlay/OverlayStatsAndCodec.kt").read_text(encoding="utf-8")
        store_kt = (android_java / "runtime/OverlayConfigStore.kt").read_text(encoding="utf-8")
        for label in ("不顶", "立刻", "30分钟", "60分钟"):
            self.assertIn(label, tabs_kt)
            if not label.endswith("分钟"):
                self.assertIn(label, codec_kt)
        self.assertIn('"${policy.dropLast(1)}分钟"', codec_kt)
        for duration in ("30m", "60m"):
            self.assertIn(f'= "{duration}"', prefs_kt)
        self.assertIn('get() = taskConfig.accountConflictPolicy', prefs_kt)
        self.assertIn('taskConfig.accountConflictPolicy = value', prefs_kt)
        self.assertIn('DEFAULT_CONFLICT_POLICY = "30m"', store_kt)
        self.assertIn('if (!prefs.contains(KEY_ACCOUNT_CONFLICT_POLICY)) return DEFAULT_CONFLICT_POLICY', store_kt)
        self.assertIn('as? String ?: return "stop"', store_kt)
        self.assertIn("默认等 30 分钟再重连", tabs_kt)
        self.assertIn('"account_conflict_policy"', store_kt)
        self.assertIn("异地登录 / 顶号处理", tabs_kt)

        # 5. Kotlin contract for P0 #1 & #2: single-task 10-race loot, ordinary check preview,
        #    10-race rotation stop, Beijing timezone rollover, and receipt deduplication.
        service_kt = (android_java / "service/Ma9ForegroundService.kt").read_text(encoding="utf-8")
        cycle_helper_kt = (android_java / "overlay/OverlayCycleHelper.kt").read_text(encoding="utf-8")
        self.assertIn("比赛局数", tabs_kt)
        self.assertIn("dailyLootRounds", codec_kt)
        self.assertIn('addCycleBtn("once", "常规一轮", row)', cycle_helper_kt)
        self.assertIn('addCycleBtn("regular", "满 10 局停", row, targetRaces = 10)', cycle_helper_kt)
        self.assertIn('private var cycleScope = OverlayCycleHelper.SCOPE_ALL', tabs_kt)
        self.assertIn('const val SCOPE_ALL = "all"', cycle_helper_kt)
        for scope_const, scope in (
            ("SCOPE_SKIP_CLASSIC", "skip_classic"),
            ("SCOPE_SKIP_TRIAL", "skip_trial"),
            ("SCOPE_LOOT_ONLY", "loot_only"),
        ):
            self.assertIn(f'const val {scope_const} = "{scope}"', cycle_helper_kt)
            self.assertIn(f'"{scope}"', service_kt)
        mp_detail_kt = (android_java / "overlay/MpSeriesDetailControls.kt").read_text(encoding="utf-8")
        self.assertIn("MpSeriesDetailControls.append(", tabs_kt)
        self.assertIn("OverlayCycleHelper.appendMultiplayerCycleSection(", tabs_kt)
        self.assertIn('put("scope", spec.scope)', cycle_helper_kt)
        self.assertIn('!scopeValid', service_kt)
        self.assertIn('cycleRequest.getString("scope")', service_kt)
        self.assertIn('item.taskId == "engine_preview" || item.params.opt("mode") == "preview"', service_kt)
        self.assertIn("target_races", service_kt)
        self.assertIn('callAttr("emergency_stop", rotationStopReason)', service_kt)
        self.assertIn('callAttr("close", rotationStopReason, rotationEmergency)', service_kt)
        self.assertIn('if (task == "multiplayer" && mode == "settle")', service_kt)
        self.assertIn('TimeZone.getTimeZone("GMT+8")', codec_kt)
        self.assertIn("KEY_SETTLED_RECEIPTS", codec_kt)


if __name__ == "__main__":
    unittest.main()
