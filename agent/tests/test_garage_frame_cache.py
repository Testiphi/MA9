"""Exercise real saved PNGs in a temporary folder, without an SDK controller."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from ma9_agent.garage_frame_cache import FrameCache
from ma9_agent.user_garage_processing import write


class GarageFrameCacheTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.photos = self.path / "source"
        self.photos.mkdir()
        self.dest = self.path / "session"
        self.frames = []
        for n in range(1, 6):
            image = np.full((720, 1280, 3), n, np.uint8)
            self.frames.append(self.frame(n, image))
        self.binding = dict(scan_id="test", catalog_sha256="catalog", processing_sha256="processor",
                            named_ocr_model_sha256={"english_v4": {"keys.txt": "keys"}})

    def frame(self, n, bgr):
        data = cv2.imencode(".png", bgr)[1].tobytes()
        path = self.photos / f"{n}.png"
        path.write_bytes(data)
        return dict(image=str(path), ordinal=n, native_job_id=n*10, png_sha256=hashlib.sha256(data).hexdigest(),
                    pixel_sha256=hashlib.sha256(bgr).hexdigest())

    @contextmanager
    def opened(self, *, binding=None, writer=write, stopping=lambda: False):
        cache = FrameCache(self.dest, self.photos, self.binding if binding is None else binding,
                           write=writer, stopping=stopping)
        try:
            yield cache
        finally:
            cache.close()

    def run_cold(self, count=1, **opts):
        with self.opened(**opts) as cache:
            for frame, stem, image, binding, page in cache.read_ordered(self.frames[:count]):
                ordinal = frame["ordinal"]
                self.assertIsNone(page)
                self.assertEqual(int(image[0, 0, 1]), ordinal)
                cache.save(stem, binding, full=[], atlas={}, merged=[], page={"index": ordinal}, roi=[])

    def lookup(self, **opts):
        with self.opened(**opts) as cache:
            return list(cache.read_ordered(self.frames[:1]))[0][-1]

    def test_order_survives_out_of_order_decode_and_io_stays_off_sdk_thread(self):
        caller = threading.get_ident()
        calls = []

        def checkpoint(path, payload, **kwargs):
            calls.append((path.name, threading.get_ident()))
            return write(path, payload, **kwargs)

        def stopping():
            self.assertEqual(caller, threading.get_ident())
            return False

        self.run_cold(5, writer=checkpoint, stopping=stopping)
        self.assertTrue(all(thread != caller for _, thread in calls))
        self.assertEqual([name for name, _ in calls if name.endswith(".meta.json")],
                         [f"frame-{i:04d}.meta.json" for i in range(1, 6)])
        with self.opened(stopping=stopping) as cache:
            read = cache._read
            signal = threading.Event()

            def out_of_order(frame):
                if frame["ordinal"] == 1:
                    self.assertTrue(signal.wait(5))
                result = read(frame)
                if frame["ordinal"] == 2:
                    signal.set()
                return result

            cache._read = out_of_order
            self.assertEqual([v[-1]["index"] for v in cache.read_ordered(self.frames)], [1, 2, 3, 4, 5])

    def test_every_part_is_verified_even_when_page_is_readable(self):
        self.run_cold()
        self.assertEqual(self.lookup(), {"index": 1})
        for part in ("full", "atlas", "merged", "roi", "page"):
            with self.subTest(part=part):
                path = self.dest / "cache" / f"frame-0001.{part}.json"
                saved = path.read_bytes()
                path.write_bytes(b'{"index": 99}')
                self.assertIsNone(self.lookup())
                path.unlink()
                self.assertIsNone(self.lookup())
                path.write_bytes(saved)
        self.assertEqual(self.lookup(), {"index": 1})

    def test_torn_or_wrong_shape_checkpoint_is_a_miss_and_can_be_rebuilt(self):
        self.run_cold()
        marker = self.dest / "cache/frame-0001.meta.json"
        page = self.dest / "cache/frame-0001.page.json"
        meta = json.loads(marker.read_bytes())
        for invalid in (b"{", b"[]", b"null", b"\xff", json.dumps(dict(meta, files=None)).encode()):
            with self.subTest(marker=invalid[:8]):
                marker.write_bytes(invalid)
                self.assertIsNone(self.lookup())
                self.run_cold()
                self.assertEqual(self.lookup(), {"index": 1})
        for invalid in (b"{", b"[]", b"null", b"\xff"):
            with self.subTest(page=invalid):
                page.write_bytes(invalid)
                meta["files"][page.name] = hashlib.sha256(invalid).hexdigest()
                write(marker, meta)
                self.assertIsNone(self.lookup())
                self.run_cold()
                self.assertEqual(self.lookup(), {"index": 1})

    def test_the_same_png_under_another_job_is_not_a_hit(self):
        self.run_cold()
        self.frames[0]["native_job_id"] += 1
        self.assertIsNone(self.lookup())

    def test_hits_recheck_both_source_hashes_and_reject_foreign_paths(self):
        self.run_cold()
        original = self.frames[0]
        for field in ("png_sha256", "pixel_sha256"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.frames[0] = dict(original, **{field: "0"*64})
                self.lookup()
        other = self.path / "outside.png"
        other.write_bytes(Path(original["image"]).read_bytes())
        self.frames[0] = dict(original, image=str(other))
        with self.assertRaisesRegex(ValueError, "outside"):
            self.lookup()
        self.frames[0] = self.frame(1, np.zeros((360, 640, 3), np.uint8))
        with self.assertRaisesRegex(ValueError, "frozen BGR"):
            self.lookup()

    def test_different_session_input_model_and_catalog_are_never_cache_hits(self):
        self.run_cold()
        for name in self.binding:
            with self.subTest(name=name):
                self.assertIsNone(self.lookup(binding=dict(self.binding, **{name: "other"})))
        self.frames[0] = self.frame(1, np.zeros((720, 1280, 3), np.uint8))
        self.assertIsNone(self.lookup())

    def test_failed_last_write_cannot_publish_a_complete_marker(self):
        def failing_writer(path, value, **kwargs):
            if path.name.endswith(".roi.json"):
                raise OSError("test checkpoint failure")
            return write(path, value, **kwargs)

        with self.assertRaisesRegex(OSError, "checkpoint failure"):
            self.run_cold(writer=failing_writer)
        self.assertFalse((self.dest / "cache/frame-0001.meta.json").exists())
        self.assertIsNone(self.lookup())
        self.run_cold()
        self.assertEqual(self.lookup(), {"index": 1})

    def test_verify_payload_before_it_can_be_signed_by_the_marker(self):
        read = Path.read_bytes

        def wrong_readback(path):
            return b"{}" if path.name.endswith(".page.json") else read(path)

        with patch.object(Path, "read_bytes", wrong_readback):
            with self.assertRaisesRegex(OSError, "readback mismatch"):
                self.run_cold()
        self.assertFalse((self.dest / "cache/frame-0001.meta.json").exists())
        self.assertIsNone(self.lookup())

    def test_adjacent_links_keep_order_mutual_rivals_rows_and_empty_gaps(self):
        rng = np.random.default_rng(27)
        tile = rng.integers(0, 255, (44, 80, 3), dtype=np.uint8)
        strip = rng.integers(0, 255, (39, 112, 3), dtype=np.uint8)
        one = (0, 500, tile, strip)
        two = (0, 216, tile, strip)
        with self.opened() as stream:
            self.assertEqual(stream.compare({0: one}), [])
            self.assertEqual(stream.compare({1: two}), [])
            self.assertEqual([(a, b) for a, b, *_ in stream.compare({2: one, 3: one})], [(0, 1)])
            self.assertEqual(stream.compare({4: two}), [])  # two equal right rivals
            self.assertEqual(stream.compare({5: (1, 216, tile, strip)}), [])  # two equal left rivals
            self.assertEqual(stream.compare({6: (1, 718, tile, strip)}), [])  # row changed
            self.assertEqual(stream.compare({}), [])  # over 500 pixels
            self.assertEqual(stream.compare({7: one}), [])  # no bridging an empty frame
            self.assertEqual(stream.compare({8: two}), [])
            self.assertEqual([(a, b) for a, b, *_ in stream.finish_comparisons()], [(7, 8)])
            self.assertEqual(stream.finish_comparisons(), [])

    def test_last_comparison_error_is_observed_before_export(self):
        with self.opened() as stream, patch("ma9_agent.garage_frame_cache._match_adjacent",
                                           side_effect=RuntimeError("comparison failure")):
            stream.compare({0: ()})
            stream.compare({1: ()})
            with self.assertRaisesRegex(RuntimeError, "comparison failure"):
                stream.finish_comparisons()

    def test_stop_after_a_completed_frame_preserves_only_its_submitted_checkpoint(self):
        stopped = False
        with self.opened(stopping=lambda: stopped) as cache:
            pages = cache.read_ordered(self.frames)
            _, stem, _, binding, _ = next(pages)
            cache.save(stem, binding, full=[], atlas={}, merged=[], page={"index": 1}, roi=[])
            stopped = True
            with self.assertRaisesRegex(RuntimeError, "processing_cancelled"):
                next(pages)
        self.assertEqual(self.lookup(), {"index": 1})
        self.assertFalse((self.dest / "cache/frame-0002.meta.json").exists())

    def test_cancellation_does_not_request_or_publish_another_page(self):
        stopped = False
        with self.opened(stopping=lambda: stopped) as cache:
            pages = cache.read_ordered(self.frames)
            frame, stem, _, binding, _ = next(pages)
            self.assertEqual(frame["ordinal"], 1)
            stopped = True
            with self.assertRaisesRegex(RuntimeError, "processing_cancelled"):
                cache.save(stem, binding, full=[], atlas={}, merged=[], page={}, roi=[])
            with self.assertRaisesRegex(RuntimeError, "processing_cancelled"):
                next(pages)
        self.assertFalse(self.dest.exists())
        with self.opened(stopping=lambda: True) as cache:
            with self.assertRaisesRegex(RuntimeError, "processing_cancelled"):
                list(cache.read_ordered([{}]))
