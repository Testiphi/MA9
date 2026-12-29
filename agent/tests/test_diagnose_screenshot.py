"""Offline unit tests for tools/diagnose_screenshot.py (strictly TemporaryDirectory outputs)."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "agent", ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from ma9_agent.engine.page_rois import PAGE_ROI_TABLE
from ma9_agent.screen_evidence import navigation_template
from tools.diagnose_screenshot import (
    capture_geometry_surface_size,
    compute_three_zone_stats,
    diagnose_image,
    format_report,
    load_ocr_backend,
    main as diagnose_main,
)


def _write_png(path: Path, image: np.ndarray) -> Path:
    ok, buf = cv2.imencode(".png", image)
    assert ok
    path.write_bytes(buf.tobytes())
    return path


def _load_template(rel_path: str) -> np.ndarray:
    path = ROOT / "assets/resource/image" / rel_path
    data = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    assert img is not None, f"missing template {path}"
    return img


def _stamp_back_arrow(canvas: np.ndarray, x0: int) -> None:
    """Draw a canonical white top-left corner with dark `<` chevron recognized by back_arrow_point."""
    canvas[0:48, x0:x0 + 58] = (250, 250, 250)
    for dx, dy in ((32, 28), (42, 16), (42, 40)):
        canvas[dy:dy + 4, x0 + dx:x0 + dx + 4] = (20, 20, 20)


class DiagnoseScreenshotTest(unittest.TestCase):
    def test_capture_geometry_surface_size_matches_kotlin(self):
        self.assertEqual(capture_geometry_surface_size(1600, 900), (1280, 720))
        self.assertEqual(capture_geometry_surface_size(1920, 1080), (1280, 720))
        self.assertEqual(capture_geometry_surface_size(2400, 1080), (1600, 720))
        self.assertEqual(capture_geometry_surface_size(2800, 1260), (1600, 720))
        self.assertEqual(capture_geometry_surface_size(3040, 1904), (1280, 802))
        self.assertEqual(capture_geometry_surface_size(1080, 2400), (720, 1600))
        self.assertEqual(capture_geometry_surface_size(1260, 2800), (720, 1600))

    def test_three_zone_rgb_and_rec601_luminance(self):
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        # BGR input -> Left RGB(30, 60, 90), Center RGB(100, 150, 200), Right RGB(220, 180, 40)
        frame[:, :426] = (90, 60, 30)
        frame[:, 426:853] = (200, 150, 100)
        frame[:, 853:] = (40, 180, 220)
        zones = compute_three_zone_stats(frame)
        self.assertEqual(zones["left"]["avg_r"], 30.0)
        self.assertEqual(zones["left"]["avg_g"], 60.0)
        self.assertEqual(zones["left"]["avg_b"], 90.0)
        self.assertAlmostEqual(zones["left"]["avg_luma"], 0.299 * 30 + 0.587 * 60 + 0.114 * 90, places=1)
        self.assertEqual(zones["center"]["avg_r"], 100.0)
        self.assertEqual(zones["right"]["avg_r"], 220.0)

    def test_graceful_degradation_when_onnxruntime_or_models_missing(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # Case 1: explicit missing model folder
            backend_missing = load_ocr_backend(ROOT, models_dir=tmp / "no_models")
            self.assertEqual(backend_missing.mode, "unavailable")
            self.assertIn("det.onnx", backend_missing.warning or "")

            # Case 2: models exist, but onnxruntime raises ImportError
            fake_models = tmp / "fake_models"
            fake_models.mkdir()
            for fname in ("det.onnx", "rec.onnx", "keys.txt"):
                (fake_models / fname).write_bytes(b"stub")

            def _raise_import(_models):
                raise ModuleNotFoundError("No module named 'onnxruntime'")

            backend_no_ort = load_ocr_backend(ROOT, models_dir=fake_models, replay_cls=_raise_import)
            self.assertEqual(backend_no_ort.mode, "unavailable")
            self.assertIn("onnxruntime", backend_no_ort.warning or "")
            self.assertEqual(backend_no_ort.full_frame(np.zeros((720, 1280, 3), dtype=np.uint8)), [])

    def test_ultrawide_2800x1260_pillarbox_insets_templates_and_tile_diag(self):
        # Construct on 1600x720 canvas with 40px pillarbox black bars on both sides, then upscale to 2800x1260.
        canvas = np.full((720, 1600, 3), (45, 55, 65), dtype=np.uint8)
        canvas[:, :40] = 0
        canvas[:, 1560:] = 0

        # Stamp back chevron at active_left=40 (with safe_inset_left=48, back_arrow_point checks active_left too)
        _stamp_back_arrow(canvas, 40)

        # Stamp home.png at 1.25x in top-right safe area
        home_tpl = navigation_template(ROOT)
        assert home_tpl is not None
        home_125 = cv2.resize(home_tpl, (round(47 * 1.25), round(46 * 1.25)), interpolation=cv2.INTER_LINEAR)
        hh, hw = home_125.shape[:2]
        # layout right anchor for (1250, 30) with active_right=1560, safe_inset_right=12 -> min(1560, 1588) - 30 = 1530
        hx = 1530 - hw // 2
        hy = 30 - hh // 2
        canvas[hy:hy + hh, hx:hx + hw] = home_125

        # Stamp free.png in selected_loot region (left-anchored around x=180, y=140)
        free_tpl = _load_template("daily_loot/free.png")
        fh, fw = free_tpl.shape[:2]
        canvas[140:140 + fh, 180:180 + fw] = free_tpl

        # Stamp promo_loot_card.png + promo_loot_zero.png in lower gallery strip
        card_tpl = _load_template("daily_events/promo_loot_card.png")
        zero_tpl = _load_template("daily_events/promo_loot_zero.png")
        ch, cw = card_tpl.shape[:2]
        card_x, card_y = 520, 520
        canvas[card_y:card_y + ch, card_x:card_x + cw] = card_tpl
        card_cx, card_cy = card_x + cw // 2, card_y + ch // 2
        zh, zw = zero_tpl.shape[:2]
        # Verified badge region in locate_loot_tile_points: [cx+22 .. cx+102, cy-104 .. cy-42]
        zx, zy = card_cx + 46, card_cy - 84
        canvas[zy:zy + zh, zx:zx + zw] = zero_tpl

        # Upscale to raw 2800x1260 (exact 20:9 phone) to test CaptureGeometry downscale round-trip
        raw_2800 = cv2.resize(canvas, (2800, 1260), interpolation=cv2.INTER_LINEAR)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            img_path = _write_png(tmp / "phone_20_9.png", raw_2800)
            ocr_path = tmp / "ocr.json"
            ocr_rows = [
                {"text": "42,066+", "box": [835, 16, 110, 28], "confidence": 0.99},
                {"text": "28,620,114+", "box": [1085, 16, 150, 28], "confidence": 0.99},
                {"text": "每日赛事", "box": [120, 74, 140, 34], "confidence": 0.99},
                {"text": "精选奖励", "box": [1320, 140, 140, 32], "confidence": 0.98},
                {"text": "每日车辆战利品", "box": [120, 200, 240, 38], "confidence": 0.99},
                {"text": "活动规则", "box": [120, 255, 120, 30], "confidence": 0.99},
                {"text": "0", "box": [zx + 4, zy + 2, 22, 24], "confidence": 0.99},
            ]
            ocr_path.write_text(json.dumps(ocr_rows, ensure_ascii=False), encoding="utf-8")
            vis_path = tmp / "annotated.png"

            report = diagnose_image(
                img_path,
                root=ROOT,
                safe_inset_left=48,
                safe_inset_right=12,
                ocr_json=ocr_path,
                out_vis=vis_path,
            )

            self.assertEqual(report["geometry"]["raw_size"], [2800, 1260])
            self.assertEqual(report["geometry"]["surface_size"], [1600, 720])
            self.assertEqual(report["geometry"]["canvas_size"], [1600, 720])
            self.assertTrue(report["viewport"]["is_ultrawide"])
            self.assertEqual(report["viewport"]["active_span"], [40, 1560])
            # The 40 px black bars already cover all but 8 px of the left inset and the entire right inset.
            self.assertEqual(report["viewport"]["safe_insets"], {"left": 8, "right": 0})

            probes = report["probes"]
            self.assertIsNotNone(probes["back_arrow_point"])
            self.assertGreater(probes["templates"]["home"]["score"], 0.95)
            self.assertEqual(probes["templates"]["home"]["scale"], 1.25)
            self.assertIsNotNone(probes["templates"]["home"]["strict_point"])
            self.assertGreater(probes["templates"]["free"]["score"], 0.95)
            self.assertGreater(probes["templates"]["promo_loot_card"]["score"], 0.95)
            self.assertGreater(probes["templates"]["promo_loot_zero"]["score"], 0.95)
            self.assertEqual(probes["daily_gallery_tile_diag"]["diag"].get("card_hit"), 1)
            self.assertEqual(probes["daily_gallery_tile_diag"]["diag"].get("zero_badge"), 1)

            # Every PAGE_ROI_TABLE page must be evaluated in L1
            self.assertEqual(set(report["l1"].keys()), set(PAGE_ROI_TABLE.keys()))

            # Annotated PNG must be written cleanly to TemporaryDirectory and match canvas size
            self.assertTrue(vis_path.is_file())
            vis_img = cv2.imdecode(np.fromfile(vis_path, dtype=np.uint8), cv2.IMREAD_COLOR)
            self.assertIsNotNone(vis_img)
            self.assertEqual(vis_img.shape, (720, 1600, 3))
            self.assertGreater(int(np.abs(vis_img.astype(int) - canvas.astype(int)).sum()), 0)

    def test_cli_json_and_human_report_with_home_l2_l1_hit(self):
        frame = np.full((720, 1280, 3), (30, 40, 50), dtype=np.uint8)
        rows = [
            {"text": "42,066+", "box": [665, 16, 110, 28], "confidence": 0.99},
            {"text": "28,620,114+", "box": [855, 16, 145, 28], "confidence": 0.99},
            {"text": "探索赛事", "box": [1030, 520, 140, 34], "confidence": 0.99},
            {"text": "赛季", "box": [290, 655, 70, 32], "confidence": 0.99},
            {"text": "每日赛事", "box": [480, 655, 120, 32], "confidence": 0.99},
            {"text": "多人游戏", "box": [710, 655, 120, 32], "confidence": 0.99},
            {"text": "俱乐部", "box": [920, 655, 90, 32], "confidence": 0.99},
            {"text": "生涯", "box": [1130, 655, 70, 32], "confidence": 0.99},
        ]
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            img_path = _write_png(tmp / "home.png", frame)
            ocr_path = tmp / "home_ocr.json"
            ocr_path.write_text(json.dumps({"rows": rows}, ensure_ascii=False), encoding="utf-8")
            vis_path = tmp / "home_vis.png"

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = diagnose_main([
                    "--image", str(img_path),
                    "--ocr-json", str(ocr_path),
                    "--out-vis", str(vis_path),
                    "--root", str(ROOT),
                    "--json",
                ])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["ocr"]["mode"], "ocr_json")
            self.assertEqual(payload["l2"]["page"], "home")
            self.assertIn("home", payload["l1_hits"])
            self.assertTrue(payload["l1"]["home"]["hit"])
            self.assertTrue(vis_path.is_file())

            text_report = format_report(payload)
            self.assertIn("[PageCatalog L2] page=home", text_report)
            self.assertIn("[PageCatalog L1]", text_report)
            self.assertIn("daily_gallery.tile_diag", text_report)

    def test_portrait_image_degrades_gracefully(self):
        portrait = np.full((2800, 1260, 3), (20, 30, 40), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            img_path = _write_png(tmp / "portrait.png", portrait)
            vis_path = tmp / "portrait_vis.png"
            report = diagnose_image(
                img_path,
                root=ROOT,
                models_dir=tmp / "missing",
                out_vis=vis_path,
            )
            self.assertEqual(report["geometry"]["raw_size"], [1260, 2800])
            self.assertEqual(report["geometry"]["surface_size"], [720, 1600])
            self.assertFalse(report["viewport"]["supported"])
            self.assertIsNone(report["l2"])
            self.assertTrue(vis_path.is_file())


if __name__ == "__main__":
    unittest.main()
