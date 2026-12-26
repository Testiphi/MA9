"""NumPy 1.26 (Android Chaquopy) vs NumPy 2.x (Desktop NEP-50) compatibility & uint8 underflow gates.

Covers three cross-version behavioral seams between desktop (Python 3.12+/NumPy 2.x)
and on-device Android Chaquopy (Python 3.10/NumPy 1.26.2):
1. ``uint8`` scalar & ndarray promotion under NEP 50 (0D ``np.uint8`` +/- Python ``int``
   and out-of-bounds Python integer literals), ensuring ``ma9_agent`` vision code uses
   explicit lossless promotion (``int(...)``, ``int16``, ``int32``, ``float32``).
2. Boolean mask ``.mean()`` / ``np.mean(...)`` dtype, compound channel masks, and zero
   ``RuntimeWarning`` execution across 16:9, 16:10, and 20:9 viewports.
3. Template & frame pixel difference calculations via ``cv2.absdiff`` / signed ``int16`` /
   ``float32`` so darker patches (``patch < template``) never wrap ``-delta`` to ``256 - delta``,
   backed by an AST static guard over ``agent/ma9_agent/``.
"""
from __future__ import annotations

import ast
from pathlib import Path
import sys
import unittest
import warnings

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "agent", ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from ma9_agent.currency_guard import has_blue_token_pixels
from ma9_agent.engine.car_picker.card_reader import _count_card_stars, _pink_empty_ratio
from ma9_agent.engine.car_picker.trial_vision import detect_trial_cards
from ma9_agent.engine.closeup import with_difference
from ma9_agent.engine.evidence import Control
from ma9_agent.engine.receipt_trade import _is_white_continue_button
from ma9_agent.mp_classic_screen import _diamond_shield
from ma9_agent.screen_evidence import back_arrow_point, home_icon_point, navigation_template
from ma9_agent.td_hud_reader import TDRouteIconDetector, read_nitro_bar
from ma9_agent.td_hud_ultrawide import ultrawide_minimap_rim_hits
from ma9_agent.vision import changed_fraction, gold_reflection

AGENT_DIR = ROOT / "agent"
MA9_PACKAGE_DIR = AGENT_DIR / "ma9_agent"
NUMPY_MAJOR = int(np.__version__.split(".", 1)[0])

_SAFE_CAST_MARKERS: tuple[str, ...] = (
    "astype(",
    "int(",
    "float(",
    "mean(",
    "median(",
    "sum(",
    "count_nonzero(",
)


def _collect_local_casts(fn: ast.FunctionDef | ast.AsyncFunctionDef, seed_casts: set[str] = frozenset()) -> set[str]:
    cast_sources: set[str] = set(seed_casts)
    changed = True
    while changed:
        changed = False
        for st in ast.walk(fn):
            if isinstance(st, ast.Assign):
                rhs = ast.unparse(st.value)
                lhs_names = [
                    n.id for tgt in st.targets for n in ast.walk(tgt) if isinstance(n, ast.Name) and n.id != "_"
                ]
                rhs_names = {n.id for n in ast.walk(st.value) if isinstance(n, ast.Name)}
                if any(m in rhs for m in _SAFE_CAST_MARKERS) or (
                    isinstance(st.value, ast.Subscript)
                    and isinstance(st.value.value, ast.Name)
                    and st.value.value.id in cast_sources
                ):
                    before = len(cast_sources)
                    cast_sources.update(lhs_names)
                    changed = changed or (len(cast_sources) > before)
    return cast_sources


def _scan_uncast_uint8_channel_subtractions(source: str, rel: str) -> list[str]:
    """Detect functions splitting raw uint8 channels and subtracting two uncast channels."""
    tree = ast.parse(source, filename=rel)
    violations: list[str] = []
    split_markers = (
        "cv2.split(",
        "moveaxis(",
        "transpose(2",
        "[:, :, 0]",
        "[:, :, 1]",
        "[:, :, 2]",
        "[:,:,0]",
        "[:,:,1]",
        "[:,:,2]",
        "[..., 0]",
        "[..., 1]",
        "[..., 2]",
    )
    funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    local_casts_by_fn = {fn: _collect_local_casts(fn) for fn in funcs}

    # Propagate guaranteed pre-cast arguments into private intra-module helpers (e.g. self._helper(band_f32)).
    private_call_arg0_safe: dict[str, list[bool]] = {}
    for caller in funcs:
        caller_casts = local_casts_by_fn[caller]
        for node in ast.walk(caller):
            if isinstance(node, ast.Call) and node.args:
                callee = (
                    node.func.id
                    if isinstance(node.func, ast.Name)
                    else (node.func.attr if isinstance(node.func, ast.Attribute) else "")
                )
                if callee.startswith("_"):
                    arg0 = node.args[0]
                    arg0_u = ast.unparse(arg0)
                    is_safe = (isinstance(arg0, ast.Name) and arg0.id in caller_casts) or any(
                        m in arg0_u for m in _SAFE_CAST_MARKERS
                    )
                    private_call_arg0_safe.setdefault(callee, []).append(is_safe)

    for fn in funcs:
        seed: set[str] = set()
        if fn.name.startswith("_") and private_call_arg0_safe.get(fn.name) and all(private_call_arg0_safe[fn.name]):
            non_self_args = [a.arg for a in fn.args.args if a.arg not in ("self", "cls")]
            if non_self_args:
                seed.add(non_self_args[0])
        cast_sources = _collect_local_casts(fn, seed)
        raw_channels: set[str] = set()
        for st in ast.walk(fn):
            if isinstance(st, ast.Assign):
                rhs = ast.unparse(st.value)
                lhs_names = [
                    n.id for tgt in st.targets for n in ast.walk(tgt) if isinstance(n, ast.Name) and n.id != "_"
                ]
                if not any(m in rhs for m in _SAFE_CAST_MARKERS) and any(m in rhs for m in split_markers):
                    rhs_names = {n.id for n in ast.walk(st.value) if isinstance(n, ast.Name)}
                    if not (rhs_names & cast_sources):
                        raw_channels.update(lhs_names)
        raw_only = raw_channels - cast_sources
        if not raw_only:
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub):
                left_u, right_u = ast.unparse(node.left), ast.unparse(node.right)
                if any(m in left_u or m in right_u for m in _SAFE_CAST_MARKERS):
                    continue
                if (
                    isinstance(node.left, ast.Name)
                    and isinstance(node.right, ast.Name)
                    and node.left.id in raw_only
                    and node.right.id in raw_only
                ):
                    violations.append(
                        f"{rel}:{node.lineno} ({fn.name}) subtracts raw uint8 channels "
                        f"{node.left.id!r} - {node.right.id!r} without signed/float cast"
                    )
    return violations


class NumpyNep50CompatTests(unittest.TestCase):
    def test_uint8_scalar_and_array_promotion_nep50_vs_126_and_safe_idioms(self) -> None:
        """Characterize NEP-50 vs NumPy 1.26 uint8 scalar rules and verify lossless idioms."""
        s_lo = np.uint8(10)
        s_hi = np.uint8(250)
        arr_u8 = np.array([10, 250], dtype=np.uint8)

        if NUMPY_MAJOR >= 2:
            # Under NEP 50, 0D uint8 scalar +/- weak Python int stays uint8 and wraps on overflow/underflow.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                sub_res = s_lo - 20
                add_res = s_hi + 10
            self.assertEqual(sub_res.dtype, np.uint8)
            self.assertEqual(int(sub_res), 246)
            self.assertEqual(add_res.dtype, np.uint8)
            self.assertEqual(int(add_res), 4)
            with self.assertRaises(OverflowError):
                _ = s_lo + 300
            with self.assertRaises(OverflowError):
                _ = arr_u8 + (-5)
        else:
            # Under NumPy 1.26 value-based promotion, 0D uint8 +/- Python int promotes to signed int,
            # and 1D uint8 + out-of-range Python int promotes to int16.
            sub_res = s_lo - 20
            add_res = s_hi + 10
            self.assertEqual(int(sub_res), -10)
            self.assertEqual(int(add_res), 260)
            self.assertEqual((s_lo + 300), 310)
            promoted = arr_u8 + (-5)
            self.assertEqual(promoted.dtype, np.int16)
            self.assertEqual(promoted.tolist(), [5, 245])

        # Safe cross-version idioms MUST produce identical results and zero RuntimeWarnings on both 1.26 and 2.x.
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            self.assertEqual(int(s_lo) - 20, -10)
            self.assertEqual(int(s_hi) + 10, 260)
            self.assertEqual((arr_u8.astype(np.int16) - 20).tolist(), [-10, 230])
            self.assertEqual((arr_u8.astype(np.int16) + 300).tolist(), [310, 550])
            self.assertEqual(
                np.subtract(np.array([10, 200], dtype=np.uint8), np.array([30, 50], dtype=np.uint8), dtype=np.int16).tolist(),
                [-20, 150],
            )

    def test_vision_channel_subtractions_resist_uint8_underflow_wraparound(self) -> None:
        """Adversarial pixel colors that wrap under naive uint8 subtraction stay false-positive-free."""
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)

            # 1. closeup.with_difference: darker 'after' (10) vs bright 'before' (240) -> 128 + 3*(-230) -> 0 (not 206).
            before = np.full((60, 80, 3), 240, dtype=np.uint8)
            after = np.full((60, 80, 3), 10, dtype=np.uint8)
            combined, places = with_difference(before, after, [(10, 10, 50, 40)])
            self.assertEqual(len(places), 2)
            self.assertEqual(combined.dtype, np.uint8)
            self.assertEqual(combined[60 + 20, 25].tolist(), [0, 0, 0])
            self.assertEqual(combined[60 + 2, 2].tolist(), [128, 128, 128])

            # 2. td_hud_ultrawide.ultrawide_minimap_rim_hits:
            # Purple/magenta ring (R=200, G=20, B=225) has R - B = -25 (naive uint8 wraps to 231 >= 75!).
            uw_purple = np.zeros((720, 1600, 3), dtype=np.uint8)
            uw_purple[244:286, 124:176] = (225, 20, 200)  # BGR purple ring
            uw_purple[250:280, 130:170] = (30, 180, 220)  # BGR yellow arrow core
            self.assertEqual(ultrawide_minimap_rim_hits(uw_purple, bgr=True), 0)

            uw_red = uw_purple.copy()
            uw_red[244:286, 124:176] = (30, 20, 215)  # BGR genuine red ring (R - B = 185 >= 75)
            uw_red[250:280, 130:170] = (30, 180, 220)
            self.assertGreater(ultrawide_minimap_rim_hits(uw_red, bgr=True), 0)

            # 3. receipt_trade._is_white_continue_button:
            # Neon cyan-green button (B=235, G=250, R=10) would wrap R - G = 16 <= 25 in naive uint8!
            btn = Control("继续", (1100, 650), (100, 36))
            neon_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
            neon_frame[635:665, 1052:1120] = (235, 250, 10)  # 70% neon cyan-green (non-neutral)
            neon_frame[635:665, 1120:1148] = (245, 245, 245)  # ~29% white (< 42%)
            self.assertFalse(_is_white_continue_button(neon_frame, btn))

            # Even with 45% white + 55% neon cyan-green, true signed abs(R - G) = 240 > 25 rejects it.
            mixed_neon = np.zeros((720, 1280, 3), dtype=np.uint8)
            mixed_neon[635:665, 1052:1096] = (245, 245, 245)  # ~46% white
            mixed_neon[635:665, 1096:1148] = (235, 250, 10)  # ~54% neon cyan-green
            self.assertFalse(_is_white_continue_button(mixed_neon, btn))

            white_btn = np.zeros((720, 1280, 3), dtype=np.uint8)
            white_btn[635:665, 1052:1148] = (242, 242, 242)
            white_btn[645:655, 1085:1115] = (35, 35, 35)
            self.assertTrue(_is_white_continue_button(white_btn, btn))

            # 4. card_reader._pink_empty_ratio, _count_card_stars, & currency_guard.has_blue_token_pixels
            near_miss_pink = np.full((24, 68, 3), (110, 80, 190), dtype=np.uint8)  # R - G = 110 < 120
            real_pink = np.full((24, 68, 3), (110, 40, 210), dtype=np.uint8)  # R - G = 170 >= 120
            self.assertEqual(_pink_empty_ratio(near_miss_pink), 0.0)
            self.assertEqual(_pink_empty_ratio(real_pink), 1.0)

            card_frame = np.full((720, 1280, 3), 30, dtype=np.uint8)
            box = (100, 200, 454, 227)
            # Slot 0 & 1: gold lit stars (R=245, G=215, B=80 -> R - B = 165 >= 25)
            # Slot 2 & 3: bright pale blue-white unlit pixels (R=215, G=210, B=215 -> R - B = 0 < 25)
            for idx in range(4):
                cx = 100 + 17 + 19 * idx
                bgr = (80, 215, 245) if idx < 2 else (215, 210, 215)
                card_frame[212:225, cx - 5 : cx + 6] = bgr
            self.assertEqual(_count_card_stars(card_frame, box, 4), 2)

            token_frame = np.full((720, 1280, 3), (165, 130, 75), dtype=np.uint8)  # B - R = 90 < 95
            self.assertEqual(has_blue_token_pixels(token_frame, (100, 100, 40, 40)), (False, 0))
            token_frame[100:140, 100:140] = (210, 130, 40)  # B - R = 170 >= 95
            detected, hits = has_blue_token_pixels(token_frame, (100, 100, 40, 40))
            self.assertTrue(detected)
            self.assertGreater(hits, 0)

            # 5. td_hud_reader float32 HUD pipeline (nitro bar & route slots) under strict RuntimeWarning=error
            hud_frame = np.full((720, 1280, 3), 24, dtype=np.uint8)
            nitro = read_nitro_bar(hud_frame, bgr=True)
            self.assertEqual(nitro.nitro_stage, "empty")
            icons, sel_idx = TDRouteIconDetector().detect(hud_frame, bgr=True)
            self.assertEqual((icons, sel_idx), ([], -1))

    def test_boolean_mask_mean_and_channel_thresholds_consistency(self) -> None:
        """Boolean mask .mean() dtype, value, and multi-aspect vision readers match across 1.26 & 2.x."""
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)

            patch = np.zeros((20, 40, 3), dtype=np.uint8)
            patch[:5, :, :] = (120, 210, 240)  # 25% bright gold sweep: R>224, G>180, B>95
            b, g, r = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
            mask = (r > 224) & (g > 180) & (b > 95)
            self.assertEqual(mask.dtype, np.bool_)
            mean_val = mask.mean()
            self.assertIsInstance(mean_val, np.floating)
            self.assertAlmostEqual(float(mean_val), 0.25, places=6)
            self.assertAlmostEqual(float(np.mean(mask)), 0.25, places=6)
            self.assertTrue(gold_reflection(b, g, r))
            self.assertFalse(gold_reflection(b[:0], g[:0], r[:0]))

            # Verify back_arrow_point & detect_trial_cards across 16:9, 16:10, and 20:9 canvases.
            for h, w in ((720, 1280), (802, 1280), (720, 1600)):
                canvas = np.full((h, w, 3), 28, dtype=np.uint8)
                x0 = 0
                canvas[:48, x0 : x0 + 58] = (248, 248, 248)
                for dx, dy in ((32, 28), (42, 16), (42, 40)):
                    canvas[dy : dy + 4, x0 + dx : x0 + dx + 4] = (18, 18, 18)
                self.assertIsNotNone(back_arrow_point(canvas), (h, w))
                self.assertEqual(detect_trial_cards(canvas), [])

    def test_template_pixel_diff_absdiff_and_symmetric_frame_diff(self) -> None:
        """Template L1 verification (cv2.absdiff) handles darker patches without uint8 underflow."""
        # Contrast naive uint8 subtraction vs cv2.absdiff / int16 when patch is 1..6 codes darker than template.
        tpl_synth = np.full((16, 16, 3), 100, dtype=np.uint8)
        darker_synth = np.full((16, 16, 3), 94, dtype=np.uint8)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            naive_wrapped_diff = float(np.abs(darker_synth - tpl_synth).mean())
        self.assertEqual(naive_wrapped_diff, 250.0)  # Demonstrates the classic uint8 underflow hazard (256 - 6)

        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            safe_absdiff = float(cv2.absdiff(darker_synth, tpl_synth).mean())
            safe_int16_diff = float(np.abs(darker_synth.astype(np.int16) - tpl_synth.astype(np.int16)).mean())
            self.assertEqual(safe_absdiff, 6.0)
            self.assertEqual(safe_int16_diff, 6.0)

            # Symmetric changed_fraction: darker->brighter and brighter->darker must give identical fractions.
            left = np.full((32, 32, 3), 40, dtype=np.uint8)
            right = np.full((32, 32, 3), 50, dtype=np.uint8)
            self.assertEqual(changed_fraction(left, right, threshold=40), 0.0)
            self.assertEqual(changed_fraction(right, left, threshold=40), 0.0)

            right_big = left.copy()
            right_big[:, :16] = 100  # |40 - 100| = 60 > 40 on half the image
            self.assertAlmostEqual(changed_fraction(left, right_big, threshold=40), 0.5, places=6)
            self.assertAlmostEqual(changed_fraction(right_big, left, threshold=40), 0.5, places=6)

            # Real navigation/home.png template stamped 6 code-values darker at (1250, 30) still passes diff < 14.
            home_tpl = navigation_template(ROOT)
            self.assertIsNotNone(home_tpl)
            assert home_tpl is not None
            dim_home = np.clip(home_tpl.astype(np.int16) - 6, 0, 255).astype(np.uint8)
            frame = np.full((720, 1280, 3), 24, dtype=np.uint8)
            th, tw = dim_home.shape[:2]  # (46, 47) -> center offset (23, 23)
            x0, y0 = 1250 - tw // 2, 30 - th // 2
            frame[y0 : y0 + th, x0 : x0 + tw] = dim_home
            self.assertEqual(home_icon_point(frame, home_tpl), (1250, 30))

            # _diamond_shield casts patch to float32 before (B - G); negative B - G (green > blue) never wraps to +200.
            green_heavy = np.zeros((720, 1280, 3), dtype=np.uint8)
            green_heavy[288:344, 70:119] = (20, 230, 20)  # B - G = -210 (naive uint8 wraps to +46 ~ shield values!)
            self.assertFalse(_diamond_shield(green_heavy))

    def test_ast_no_uncast_uint8_channel_subtraction_in_ma9_agent(self) -> None:
        """Static AST gate ensuring no vision module subtracts raw uint8 channels without promotion."""
        violations: list[str] = []
        for path in sorted(MA9_PACKAGE_DIR.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            rel = path.relative_to(AGENT_DIR).as_posix()
            violations.extend(_scan_uncast_uint8_channel_subtractions(path.read_text("utf-8"), rel))
        self.assertEqual(violations, [])

        # Self-test: scanner catches uncast cv2.split / slice channel subtraction, allows int16-cast patch.
        buggy = (
            "def bad(patch):\n"
            "    b, g, r = cv2.split(patch)\n"
            "    return ((b - r) > 35).mean()\n"
        )
        self.assertEqual(len(_scan_uncast_uint8_channel_subtractions(buggy, "buggy.py")), 1)

        clean = (
            "def good(patch):\n"
            "    p16 = patch.astype(np.int16)\n"
            "    b, g, r = cv2.split(p16)\n"
            "    return ((b - r) > 35).mean()\n"
        )
        self.assertEqual(_scan_uncast_uint8_channel_subtractions(clean, "clean.py"), [])

        mixed_helper_callers = (
            "def _helper(band):\n"
            "    r, b = band[:, :, 0], band[:, :, 2]\n"
            "    return ((b - r) > 50).mean()\n"
            "def safe_caller(img):\n"
            "    return _helper(img.astype(np.float32))\n"
            "def unsafe_caller(raw_img):\n"
            "    return _helper(raw_img)\n"
        )
        self.assertEqual(len(_scan_uncast_uint8_channel_subtractions(mixed_helper_callers, "mixed.py")), 1)


if __name__ == "__main__":
    unittest.main()
