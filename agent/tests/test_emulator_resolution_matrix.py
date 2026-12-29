"""Unit tests for ``tools/emulator_resolution_matrix.py``.

Covers:
1. Device replication matrix (including vivo V2507A 2800x1260@560dpi = 360dp
   landscape height and 19.5:9 cutout safe_inset_left=0/48/72);
2. Offline verification of 720p normalized canvas, MediaProjection surface parity, DPI-aware
   floating pill / dock ball / expanded panel bounds, protected ROI non-occlusion, and
   ``PageRoiProvider`` L1 ROI validity across all core pages;
3. Adversarial failure-detection tests (broken DPI bounds, invalid ROI provider, unknown presets);
4. Mocked ``--live-adb`` sweep verifying ``wm size``/``wm density``/``screencap``/``diagnose``
   dispatch AND guaranteed ``wm size reset; wm density reset`` inside ``try...finally`` even on
   mid-sweep exceptions or ``KeyboardInterrupt``.
"""
from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, Sequence
import unittest
from contextlib import redirect_stderr, redirect_stdout

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "agent", ROOT / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import emulator_resolution_matrix as erm  # noqa: E402
from ma9_agent.engine.page_rois import PAGE_ROI_TABLE  # noqa: E402


def _make_png_bytes(width: int, height: int) -> bytes:
    img = np.full((height, width, 3), 48, dtype=np.uint8)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


class EmulatorResolutionMatrixOfflineTests(unittest.TestCase):
    def test_builtin_presets_match_specification(self):
        expected = {
            "vivo_1_5k_20_9": (2800, 1260, 560, (0,)),
            "fhd_plus_20_9": (2400, 1080, 480, (0,)),
            "fhd_2408": (2408, 1080, 480, (0, 44)),
            "fhd_2376": (2376, 1080, 480, (0,)),
            "hd_720p_240": (1280, 720, 240, (0,)),
            "hd_720p_255": (1280, 720, 255, (0, 35)),
            "hd_720p_320": (1280, 720, 320, (0,)),
            "fhd_19_5_9": (2340, 1080, 480, (0, 48, 72)),
            "fhd_16_9": (1920, 1080, 480, (0,)),
            "qhd_16_9": (2560, 1440, 560, (0,)),
            "y700_16_10": (3040, 1904, 320, (0,)),
        }
        self.assertEqual(len(erm.PRESET_MATRIX), len(expected))
        for key, (w, h, dpi, insets) in expected.items():
            preset = erm.PRESETS_BY_KEY[key]
            self.assertEqual((preset.width, preset.height, preset.dpi), (w, h, dpi))
            self.assertEqual(preset.safe_inset_left_cases, insets)

        vivo = erm.PRESETS_BY_KEY["vivo_1_5k_20_9"]
        self.assertAlmostEqual(vivo.height_dp, 360.0, places=2)
        self.assertAlmostEqual(vivo.width_dp, 800.0, places=2)

    def test_offline_verify_passes_all_presets_and_cutout_insets(self):
        report = erm.run_offline_verify()
        self.assertTrue(report["ok"], json.dumps(report, ensure_ascii=False, indent=2))
        self.assertEqual(report["preset_count"], 11)
        self.assertEqual(report["case_count"], 17)
        self.assertEqual(report["passed_count"], 17)
        self.assertEqual(report["failed_count"], 0)

        expected_canvases = {
            "vivo_1_5k_20_9": [1600, 720],
            "fhd_plus_20_9": [1600, 720],
            "fhd_2408": [1605, 720],
            "fhd_2376": [1584, 720],
            "hd_720p_240": [1280, 720],
            "hd_720p_255": [1280, 720],
            "hd_720p_320": [1280, 720],
            "fhd_19_5_9": [1560, 720],
            "fhd_16_9": [1280, 720],
            "qhd_16_9": [1280, 720],
            "y700_16_10": [1280, 802],
        }
        for case in report["cases"]:
            self.assertTrue(case["ok"], (case["preset"], case["safe_inset_left"], case["errors"]))
            self.assertEqual(case["geometry"]["canvas_size"], expected_canvases[case["preset"]])
            self.assertTrue(case["overlay"]["pill_in_bounds"])
            self.assertTrue(case["overlay"]["ball_in_bounds"])
            self.assertTrue(case["overlay"]["panel_in_bounds"])
            self.assertEqual(case["overlay"]["pill_collisions"], [])
            self.assertEqual(case["overlay"]["ball_collisions"], [])
            if case["display"]["dp_size"][1] > erm.PANEL_LAND_SHORT_SCREEN_DP:
                self.assertEqual(case["overlay"]["panel_top_collisions"], [])
            self.assertEqual(case["roi_pages"]["checked_count"], len(PAGE_ROI_TABLE))

        for key, offset in (("fhd_2408", 44), ("hd_720p_255", 35)):
            cases = [c for c in report["cases"] if c["preset"] == key]
            self.assertEqual([(c["safe_inset_left"], c["safe_inset_right"]) for c in cases],
                             [(0, 0), (offset, 0), (0, offset)])
            base, left, right = [c["overlay"]["protected_rois_canvas"] for c in cases]
            self.assertEqual(left["back_arrow"][0], offset)
            self.assertEqual(right["back_arrow"], base["back_arrow"])
            self.assertEqual(left["start_btn"], base["start_btn"])
            self.assertEqual(right["start_btn"][0], base["start_btn"][0] - offset)

    def test_fhd_19_5_9_cutout_insets_shift_left_anchored_back_roi(self):
        preset = erm.PRESETS_BY_KEY["fhd_19_5_9"]
        back_lefts = []
        for inset in (0, 48, 72):
            case = erm.verify_case(preset, safe_inset_left=inset)
            self.assertTrue(case["ok"], case["errors"])
            back_rect = case["overlay"]["protected_rois_canvas"]["back_arrow"]
            back_lefts.append(back_rect[0])
            self.assertEqual(back_rect[0], inset)
        self.assertEqual(back_lefts, [0, 48, 72])

    def test_adversarial_extreme_dpi_and_broken_roi_provider_fail_loudly(self):
        # Tiny physical display at 560dpi leaves unusable panel body (<180dp) -> must fail loudly
        cramped = erm.ResolutionPreset(
            key="cramped_test",
            label="Cramped High-DPI",
            width=1280,
            height=720,
            dpi=560,
        )
        res = erm.verify_case(cramped)
        self.assertFalse(res["ok"])
        self.assertTrue(any("usable body too short" in err for err in res["errors"]), res["errors"])

        class BrokenRoiProvider:
            def has_page(self, page: str) -> bool:
                return page != "detail"

            def rois_for(self, page: str, frame: Any) -> tuple[tuple[int, int, int, int], ...]:
                if page == "home":
                    return ((0, 0, 99999, 50),)
                return ()

            def needs_full_scan(self, frame: Any) -> bool:
                return False

            def pixel_ratio(self, page: str, frame: Any) -> float:
                return 0.99

        bad = erm.verify_case(
            erm.PRESETS_BY_KEY["fhd_16_9"],
            roi_provider=BrokenRoiProvider(),
            pages=("home", "detail"),
        )
        self.assertFalse(bad["ok"])
        self.assertTrue(any("missing page: detail" in e for e in bad["errors"]), bad["errors"])
        self.assertTrue(any("invalid L1 ROI rect" in e for e in bad["errors"]), bad["errors"])

    def test_resolve_presets_rejects_unknown_name(self):
        with self.assertRaises(ValueError):
            erm.resolve_presets(["vivo_1_5k_20_9", "nonexistent_device"])

    def test_cli_offline_verify_json_and_missing_serial_guard(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = erm.main(["--offline-verify", "--json"])
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["preset_count"], 11)
        self.assertEqual(parsed["case_count"], 17)

        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            erm.main(["--live-adb"])
        self.assertEqual(ctx.exception.code, 2)


class EmulatorResolutionMatrixLiveAdbMockTests(unittest.TestCase):
    def test_live_adb_sweeps_presets_diagnoses_and_resets_display(self):
        commands: list[list[str]] = []
        current_size = [1280, 720]
        diagnose_calls: list[dict[str, Any]] = []
        sleeps: list[float] = []

        def fake_runner(cmd: Sequence[str], timeout_s: float) -> subprocess.CompletedProcess[bytes]:
            del timeout_s
            cmd_list = list(cmd)
            commands.append(cmd_list)
            if "size" in cmd_list and cmd_list[-1] != "reset":
                w_s, h_s = cmd_list[-1].split("x")
                current_size[:] = [int(w_s), int(h_s)]
            if "screencap" in cmd_list:
                return subprocess.CompletedProcess(
                    cmd_list, 0, stdout=_make_png_bytes(current_size[0], current_size[1]), stderr=b""
                )
            return subprocess.CompletedProcess(cmd_list, 0, stdout=b"", stderr=b"")

        def fake_diagnose(image_path: Path, **kwargs: Any) -> dict[str, Any]:
            diagnose_calls.append({"image": str(image_path), **kwargs})
            out_vis = kwargs.get("out_vis")
            if out_vis is not None:
                Path(out_vis).write_bytes(_make_png_bytes(160, 90))
            return {"ok": True, "image": str(image_path), "safe_inset_left": kwargs.get("safe_inset_left", 0)}

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "live_out"
            report = erm.run_live_adb_matrix(
                "127.0.0.1:16384",
                preset_keys=["vivo_1_5k_20_9", "fhd_19_5_9", "fhd_2408"],
                out_dir=out_dir,
                settle_seconds=0.25,
                adb_runner=fake_runner,
                diagnose_fn=fake_diagnose,
                sleep_fn=sleeps.append,
            )

            self.assertTrue(report["ok"])
            self.assertEqual(report["completed_presets"], 3)
            self.assertEqual(report["diagnose_source"], "injected")
            self.assertTrue(report["reset"]["ok"])
            self.assertEqual(sleeps, [0.25] * 3)
            self.assertEqual(len({c["out_vis"] for c in diagnose_calls}), 7)
            self.assertEqual(
                [(c["safe_inset_left"], c["safe_inset_right"]) for c in diagnose_calls],
                [(0, 0), (0, 0), (48, 0), (72, 0), (0, 0), (44, 0), (0, 44)],
            )
            # Final command MUST be wm size reset; wm density reset
            self.assertEqual(
                commands[-1],
                ["adb", "-s", "127.0.0.1:16384", "shell", "wm size reset; wm density reset"],
            )
            self.assertTrue((out_dir / "matrix_report.json").is_file())

    def test_live_adb_guarantees_reset_on_mid_sweep_exception_and_keyboard_interrupt(self):
        for exc_cls in (RuntimeError, KeyboardInterrupt):
            with self.subTest(exc=exc_cls.__name__):
                commands: list[list[str]] = []

                def failing_runner(cmd: Sequence[str], timeout_s: float) -> subprocess.CompletedProcess[bytes]:
                    del timeout_s
                    cmd_list = list(cmd)
                    commands.append(cmd_list)
                    if "screencap" in cmd_list:
                        raise exc_cls("simulated crash during capture")
                    return subprocess.CompletedProcess(cmd_list, 0, stdout=b"", stderr=b"")

                with tempfile.TemporaryDirectory() as tmp:
                    out_dir = Path(tmp) / "crash_out"
                    with self.assertRaises(exc_cls):
                        erm.run_live_adb_matrix(
                            "127.0.0.1:16384",
                            preset_keys=["vivo_1_5k_20_9", "fhd_16_9"],
                            out_dir=out_dir,
                            settle_seconds=0.0,
                            adb_runner=failing_runner,
                            sleep_fn=lambda _: None,
                        )
                    self.assertEqual(
                        commands[-1],
                        ["adb", "-s", "127.0.0.1:16384", "shell", "wm size reset; wm density reset"],
                    )
                    saved = json.loads((out_dir / "matrix_report.json").read_text(encoding="utf-8"))
                    self.assertTrue(saved["reset"]["ok"])
                    self.assertIn(exc_cls.__name__, saved["error"])

    def test_builtin_fallback_diagnose_produces_vis_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "sample_vivo.png"
            vis_path = Path(tmp) / "sample_vivo_vis.png"
            img_path.write_bytes(_make_png_bytes(2800, 1260))
            diag = erm._builtin_fallback_diagnose(img_path, safe_inset_left=48, out_vis=vis_path)
            self.assertEqual(diag["diagnose_source"], "builtin_fallback")
            self.assertEqual(diag["geometry"]["raw_size"], [2800, 1260])
            self.assertEqual(diag["geometry"]["canvas_size"], [1600, 720])
            self.assertEqual(diag["viewport"]["safe_insets"]["left"], 48)
            self.assertTrue(vis_path.is_file())

    def test_reset_display_falls_back_to_separate_commands_if_chained_reset_fails(self):
        commands: list[list[str]] = []

        def flaky_reset_runner(cmd: Sequence[str], timeout_s: float) -> subprocess.CompletedProcess[bytes]:
            del timeout_s
            cmd_list = list(cmd)
            commands.append(cmd_list)
            if "wm size reset; wm density reset" in cmd_list:
                return subprocess.CompletedProcess(cmd_list, 1, stdout=b"", stderr=b"sh: chained failed")
            return subprocess.CompletedProcess(cmd_list, 0, stdout=b"", stderr=b"")

        ctrl = erm.AdbDisplayController("127.0.0.1:16384", runner=flaky_reset_runner)
        res = ctrl.reset_display()
        self.assertTrue(res["ok"])
        self.assertEqual(
            commands,
            [
                ["adb", "-s", "127.0.0.1:16384", "shell", "wm size reset; wm density reset"],
                ["adb", "-s", "127.0.0.1:16384", "shell", "wm", "size", "reset"],
                ["adb", "-s", "127.0.0.1:16384", "shell", "wm", "density", "reset"],
            ],
        )


if __name__ == "__main__":
    unittest.main()
