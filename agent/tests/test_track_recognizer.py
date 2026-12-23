"""Offline unit tests for bilingual Multiplayer track recognition (track_recognizer.py)."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
import json

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ma9_agent.race_strategy_schema import load_race_strategies
from ma9_agent.track_recognizer import (
    CN_CITY_TO_EN_HEADERS,
    EN_HEADER_TO_CN_CITY,
    TrackRecognizer,
    canonical_city_of,
    detect_mp_match_phase,
    detect_mp_track_from_ocr,
    is_mp_track_banner_lit,
    is_non_track_noise_text,
    is_region_header_name,
    load_multiplayer_extra_tracks,
    normalize_track_text,
    recognize_mp_track_before_race,
    record_unmatched_mp_track,
    strip_leading_region_header,
)


ROOT = Path(__file__).resolve().parents[2]
BUNDLE_PATH = ROOT / "data/generated/gauntlet_strategies_v2.json"
ALL_261_BUNDLE_PATH = ROOT / "data/generated/all_261_strategies_v2.json"
MP_178_BUNDLE_PATH = ROOT / "data/generated/multiplayer_strategies_v2.json"
MP_TRACKS_PATH = ROOT / "data/sources/multiplayer_tracks.json"
CAPTURES = ROOT / "captures"


def _read_img(path: Path) -> np.ndarray:
    return cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)


def _make_banner_frame(lit: bool = True, hud_alive: bool = False) -> np.ndarray:
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    frame[:] = (90, 46, 2)  # dark blue searching background (BGR)
    if lit:
        frame[57:88, 123:260] = 255
        frame[92:132, 123:245] = 255
        frame[135:161, 123:224] = (84, 0, 255)
    if hud_alive:
        # Top-left pause button two white bars at (51,53) and (71,53) with dark center gap at (60,53)
        frame[45:62, 48:55] = (255, 255, 255)
        frame[45:62, 68:75] = (255, 255, 255)
        frame[45:62, 57:64] = (10, 10, 10)
    return frame


class TrackRecognizerTest(unittest.TestCase):
    def test_osaka_banner_variant_requires_city_and_reviewed_alias(self):
        from ma9_agent.mp_runtime import strategy_decision
        title = "欢迎来到櫻花港"
        for name in ("multiplayer", "all_261"):
            catalog = load_race_strategies(ROOT / f"data/generated/{name}_strategies_v2.json")
            reader = TrackRecognizer(catalog)
            hit = reader.recognize_from_lines(["樱花港", title, "1圈"], banner_lit=True)
            self.assertEqual((hit.city, hit.track, hit.raw_text), ("樱花港", "WELCOME TO OSAKA", title))
            self.assertEqual(hit.method, "exact_cn_variant_with_city")
            doc, reason = strategy_decision(catalog, hit, True, ("scouted", "verified_live"))
            self.assertEqual((reason, doc["event_id"]), ("matched", 294))
            for rows in ([title], ["花都疾驰", title], ["樱花港", title+"夜间"], ["樱花港", "来到櫻花港"]):
                self.assertFalse(reader.recognize_from_lines(rows).in_strategy_catalog)
        self.assertFalse(TrackRecognizer().recognize_from_lines(["樱花港", title]).in_strategy_catalog)

    def test_harbor_run_city_specific_alias(self):
        from ma9_agent.mp_runtime import strategy_decision
        for name in ("multiplayer", "all_261"):
            catalog = load_race_strategies(ROOT / f"data/generated/{name}_strategies_v2.json")
            reader = TrackRecognizer(catalog)
            plain = reader.recognize_from_lines(["HARBOR RUN", "1圈"])
            self.assertEqual((plain.city, plain.track), ("海港博物馆", "SAN DIEGO HARBOR RUN"))
            for city, title, expected in (
                ("海港博物馆", "HARBOR RUN", "SAN DIEGO HARBOR RUN"),
                ("海港博物馆", "码头漂移", "DOCKSIDE DRIFT"),
                ("海港博物馆", "港湾疾驰", "SAN DIEGO HARBOR RUN"),
                ("雄鹰之城", "HARBOR RUN", "HARBOR RUN"),
            ):
                with self.subTest(bundle=name, title=title):
                    rec = reader.recognize_from_lines([city, title, "1圈"])
                    doc, result = strategy_decision(catalog, rec, True, ("scouted", "verified_live"))
                    self.assertEqual(result, "matched")
                    self.assertEqual((doc["city"], doc["track"]), (city, expected))
                    self.assertTrue(doc["actions"])

    def test_localized_variants_use_same_city_strategies(self):
        from ma9_agent.mp_runtime import strategy_decision
        overrides = json.loads((ROOT / "data/sources/mp_track_alias_evidence.json").read_bytes())["overrides"]
        self.assertEqual(len(overrides), 13)
        catalog = load_race_strategies(ALL_261_BUNDLE_PATH)
        reader = TrackRecognizer(catalog)
        for r in overrides:
            with self.subTest(city=r["city"], alias=r["alias"]):
                rec = reader.recognize_from_lines([r["city"], r["alias"], "1圈"])
                self.assertTrue(rec.in_strategy_catalog)
                doc, result = strategy_decision(catalog, rec, True, ("scouted", "verified_live"))
                self.assertEqual(result, "matched")
                self.assertEqual((doc["city"], doc["track"], doc["event_id"]),
                                 (r["city"], r["track"], r["strategy_event"]))
                self.assertTrue(doc["actions"])

    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = load_race_strategies(BUNDLE_PATH)
        cls.extra = load_multiplayer_extra_tracks(MP_TRACKS_PATH)
        cls.recognizer = TrackRecognizer(cls.catalog, extra_tracks=cls.extra)

    def test_banner_pixel_probe_synthetic(self) -> None:
        self.assertTrue(is_mp_track_banner_lit(_make_banner_frame(lit=True), bgr=True))
        self.assertFalse(is_mp_track_banner_lit(_make_banner_frame(lit=False), bgr=True))
        # Missing pink bar fails fail-closed
        partial = _make_banner_frame(lit=True)
        partial[135:161, 123:224] = 0
        self.assertFalse(is_mp_track_banner_lit(partial, bgr=True))

    def test_banner_requires_aligned_strips_not_probe_pixels(self):
        frame = _make_banner_frame(False)
        for y in (72, 110, 149):
            frame[y, 126] = 255 if y != 149 else (84, 0, 255)
        self.assertFalse(is_mp_track_banner_lit(frame))
        for left in (107, 123, 146):
            for height in (33, 40, 57, 69, 80, 93):
                with self.subTest(left=left, height=height):
                    frame = _make_banner_frame(False)
                    y = 108 - height // 2
                    frame[y-35:y-4, left:left+110] = 240
                    frame[y:y+height, left:left+155] = 245
                    lap = y + height + 4
                    frame[lap:lap+25, left:left+95] = (80, 10, 234)
                    self.assertTrue(is_mp_track_banner_lit(frame))
                    frame[lap:lap+25] = 0
                    frame[lap:lap+25, left+18:left+113] = (80, 10, 234)
                    self.assertFalse(is_mp_track_banner_lit(frame))

    def test_banner_pixel_probe_real_captures(self) -> None:
        searching = CAPTURES / "多人游戏_匹配中.png"
        if searching.is_file():
            self.assertFalse(is_mp_track_banner_lit(_read_img(searching), bgr=True))
        for name in (
            "多人游戏_赛道加载_神山垭口_坠落.png",
            "多人游戏_赛道加载_沙漠高速_沙漠狂奔.png",
        ):
            p = CAPTURES / name
            if p.is_file():
                with self.subTest(capture=name):
                    self.assertTrue(is_mp_track_banner_lit(_read_img(p), bgr=True))

    def test_match_phase_classification(self) -> None:
        self.assertEqual(
            detect_mp_match_phase([{"text": "搜索玩家中...", "confidence": 0.99}], frame=_make_banner_frame(False)),
            "searching_players",
        )
        self.assertEqual(
            detect_mp_match_phase([{"text": "SEARCHING FOR PLAYERS", "confidence": 0.99}], frame=_make_banner_frame(False)),
            "searching_players",
        )
        self.assertEqual(
            detect_mp_match_phase([{"text": "神山垭口", "confidence": 0.98}], frame=_make_banner_frame(True)),
            "track_banner_ready",
        )
        self.assertEqual(
            detect_mp_match_phase([{"text": "等待其他玩家", "confidence": 0.95}], frame=_make_banner_frame(False)),
            "waiting_players",
        )

    def test_noise_rejection_cn_and_en(self) -> None:
        for noise in (
            "搜索玩家中",
            "经典系列赛",
            "白金联赛",
            "第1圈",
            "1 LAP",
            "01:23",
            "PLATINUM II",
            "WAITING FOR PLAYERS",
            "CLASSIC",
            "1ST",
            "1234",
        ):
            with self.subTest(noise=noise):
                self.assertTrue(is_non_track_noise_text(noise))
        for real in ("沙漠狂奔", "坠落", "千禧之城", "THE PEARL OF THE ORIENT", "PUDONG RISE"):
            with self.subTest(real=real):
                self.assertFalse(is_non_track_noise_text(real))

    def test_region_headers_and_strip(self) -> None:
        self.assertEqual(len(CN_CITY_TO_EN_HEADERS), 22)
        self.assertEqual(canonical_city_of("PORT PEARL"), "明珠港口")
        self.assertEqual(canonical_city_of("SHANGHAI"), "明珠港口")
        self.assertEqual(canonical_city_of("NEW YORK"), "摩登城市")
        self.assertEqual(canonical_city_of("OSAKA"), "樱花港")
        self.assertEqual(canonical_city_of("MOUNT FUJI"), "富士山")
        self.assertEqual(canonical_city_of("SAN DIEGO HARBOR"), "海港博物馆")
        self.assertTrue(is_region_header_name("神山垭口"))
        self.assertTrue(is_region_header_name("THE HIMALAYAS"))

        city, rest = strip_leading_region_header("PORT PEARL PUDONG RISE")
        self.assertEqual(city, "明珠港口")
        self.assertEqual(rest, "PUDONG RISE")

        city2, rest2 = strip_leading_region_header("神山垭口 坠落")
        self.assertEqual(city2, "神山垭口")
        self.assertEqual(rest2, "坠落")

    def test_all_83_gauntlet_tracks_cn_and_en(self) -> None:
        self.assertEqual(self.catalog.total_tracks, 83)
        checked = 0
        for city, city_map in self.catalog.bundle["tracks"].items():
            for track, doc in city_map.items():
                checked += 1
                res_cn = self.recognizer.recognize_from_lines([city, track], banner_lit=True)
                self.assertTrue(res_cn.matched, f"CN miss: {city}/{track}")
                self.assertEqual((res_cn.city, res_cn.track), (city, track))
                self.assertTrue(res_cn.in_strategy_catalog)

                en_name = doc.get("en_route_name")
                if en_name:
                    en_hdr = CN_CITY_TO_EN_HEADERS[city][0]
                    res_en = self.recognizer.recognize_from_lines([en_hdr, en_name], banner_lit=True)
                    self.assertTrue(res_en.matched, f"EN miss: {en_hdr} / {en_name}")
                    self.assertEqual((res_en.city, res_en.track), (city, track))
        self.assertEqual(checked, 83)

    def test_multiplayer_only_tracks_graceful_fallback(self) -> None:
        # 1. Listed in multiplayer_tracks.json (not in 83-track Gauntlet bundle)
        ocr_himalaya = [
            {"text": "神山垭口", "confidence": 0.99, "box": [125, 58, 120, 28]},
            {"text": "坠落", "confidence": 0.98, "box": [125, 96, 80, 32]},
            {"text": "1圈", "confidence": 0.97, "box": [125, 138, 60, 22]},
        ]
        res1 = detect_mp_track_from_ocr(ocr_himalaya, self.recognizer, frame=_make_banner_frame(True))
        self.assertTrue(res1.matched)
        self.assertEqual((res1.city, res1.track), ("神山垭口", "坠落"))
        self.assertFalse(res1.in_strategy_catalog)

        # 2. Completely unlisted MP track under known city -> known_city_unlisted_track
        ocr_nevada = [
            {"text": "沙漠高速", "confidence": 0.99, "box": [125, 58, 120, 28]},
            {"text": "沙漠狂奔", "confidence": 0.99, "box": [125, 96, 130, 32]},
        ]
        res2 = detect_mp_track_from_ocr(ocr_nevada, self.recognizer, frame=_make_banner_frame(True))
        self.assertTrue(res2.matched)
        self.assertEqual((res2.city, res2.track), ("沙漠高速", "沙漠狂奔"))
        self.assertEqual(res2.method, "known_city_unlisted_track")
        self.assertFalse(res2.in_strategy_catalog)

    def test_two_line_stitch_and_custom_alias(self) -> None:
        # Two-line split track name in EN
        res = self.recognizer.recognize_from_lines(["PORT PEARL", "THE PEARL OF", "THE ORIENT"])
        self.assertTrue(res.matched)
        self.assertEqual(res.city, "明珠港口")

        # Custom alias hotfix
        rec_alias = TrackRecognizer(
            self.catalog,
            custom_aliases={"MY BROKEN OCR": ("明珠港口", "东方明珠")},
        )
        hit = rec_alias.match_text("my broken ocr")
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertEqual((hit.city, hit.track), ("明珠港口", "东方明珠"))
        self.assertEqual(hit.method, "custom_alias_exact")

    def test_polling_loop_waits_for_banner_and_exits_on_hud(self) -> None:
        frames = iter([_make_banner_frame(False), _make_banner_frame(True)])
        clock = [0.0]

        def fake_mono() -> float:
            clock[0] += 0.2
            return clock[0]

        def fake_ocr(_ctx, _frame, _roi):
            return [
                {"text": "沙漠高速", "confidence": 0.98, "box": [125, 58, 120, 28]},
                {"text": "沙漠狂奔", "confidence": 0.98, "box": [125, 96, 130, 32]},
            ]

        res = recognize_mp_track_before_race(
            object(),
            self.recognizer,
            timeout_s=5.0,
            poll_interval_s=0.1,
            capture_fn=lambda _ctx: next(frames),
            ocr_fn=fake_ocr,
            monotonic=fake_mono,
            sleep=lambda _s: None,
        )
        self.assertTrue(res.matched)
        self.assertEqual((res.city, res.track), ("沙漠高速", "沙漠狂奔"))

        # Early exit if race HUD starts before banner is seen
        hud_res = recognize_mp_track_before_race(
            object(),
            self.recognizer,
            timeout_s=5.0,
            capture_fn=lambda _ctx: _make_banner_frame(lit=False, hud_alive=True),
            ocr_fn=fake_ocr,
            monotonic=fake_mono,
            sleep=lambda _s: None,
        )
        self.assertFalse(hud_res.matched)
        self.assertEqual(hud_res.method, "race_hud_started")

    def test_all_261_and_178_mp_bundles_and_probes(self) -> None:
        import json
        import tempfile

        cat_all = load_race_strategies(ALL_261_BUNDLE_PATH)
        cat_mp = load_race_strategies(MP_178_BUNDLE_PATH)
        self.assertEqual(cat_all.total_tracks, 261)
        self.assertEqual(cat_mp.total_tracks, 178)

        rec_all = TrackRecognizer(cat_all)
        allowed = ("scouted", "verified_live")
        for city, track, expected_track in (
            ("神山垭口", "坠落", "坠落"),
            ("神山垭口", "DIPPING DOWN", "坠落"),
            ("神山垭口", "山崩", "山崩"),
            ("西部牧场", "铁道迷", "铁道迷"),
            ("热带天堂", "地狱谷", "地狱谷"),
            ("狮城", "FESTIVAL RUSH", "FESTIVAL RUSH"),
            ("富士山", "BULLET TRAIN SPRINT", "BULLET TRAIN SPRINT"),
        ):
            with self.subTest(probe=(city, track)):
                doc = cat_all.get(city, track, allowed_statuses=allowed)
                self.assertIsNotNone(doc)
                assert doc is not None
                self.assertEqual(doc["track"], expected_track)
                hit = rec_all.recognize_from_lines([city, track], banner_lit=True)
                self.assertTrue(hit.matched)
                self.assertEqual((hit.city, hit.track), (city, expected_track))
                self.assertTrue(hit.in_strategy_catalog)

        # Unlisted CN banner under a known city gets logged cleanly for alias backfill
        unlisted = rec_all.recognize_from_lines(["狮城", "嘉年华冲刺"], banner_lit=True)
        self.assertTrue(unlisted.matched)
        self.assertFalse(unlisted.in_strategy_catalog)
        with tempfile.TemporaryDirectory() as tmp:
            log_file = record_unmatched_mp_track(Path(tmp) / "unmatched.jsonl", unlisted)
            rows = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["city"], "狮城")
            self.assertEqual(rows[0]["ocr_track"], "嘉年华冲刺")


if __name__ == "__main__":
    unittest.main()
