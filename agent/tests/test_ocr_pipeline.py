"""Exercise the native OCR byte contract without Android, a model or a device."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent.ocr_pipeline import (
    BridgeOcr, DETECT_THRESHOLD, PAIR, detect_regions, request_roi, scaled_input, unpack_pairs,
)
from ma9_agent.vision import InvalidOcr
from tools.replay_android_ocr import AndroidReplayOcr


def packed(indices, scores):
    pairs = np.empty(len(indices), dtype=PAIR)
    pairs["index"], pairs["score"] = indices, scores
    return pairs.tobytes()


def native_bridge(value=.99):
    def points(pixels, w, h, threshold):
        assert (w, h, threshold) == (64, 32, DETECT_THRESHOLD)
        assert len(pixels) == w*h*3
        mask = np.zeros((h,w),np.uint8)
        mask[10:20,12:24] = 1
        indices = np.flatnonzero(mask)
        return packed(indices, [.91]*len(indices))
    return SimpleNamespace(ocrDetectBgr=Mock(side_effect=points),
                           ocrLinesBgr=Mock(return_value=packed([1,1,0,2], [value,value,.92,value])))


class OcrPipelineChecks(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.models = self.root / "ocr"
        self.models.mkdir()
        (self.models / "keys.txt").write_text("购\n买\n", "utf8")
        self.frame = np.zeros((110,190,3), np.uint8)
        self.roi = (46,21,64,32)

    def test_transfer_and_reading_offsets_match_the_onnx_replay(self):
        source = native_bridge()
        reader = BridgeOcr(source, self.models)
        direct = AndroidReplayOcr.__new__(AndroidReplayOcr)
        direct.det, direct.rec = Mock(), Mock()
        direct.vocab = ["","购","买"," "]
        mask = np.zeros((1,1,32,64),np.float32)
        mask[0,0,10:20,12:24] = .91
        direct.det.run.return_value = [mask]
        direct.rec.run.return_value = [np.eye(4, dtype=np.float32)[[1,1,0,2]][None] * .99]
        native = reader(self.frame,self.roi)
        self.assertEqual(native,direct(self.frame,self.roi))
        self.assertEqual(native[0]["text"],"购买")
        self.assertEqual(native[0]["box"],[55,28,18,16])
        raw,widths,padded,model,classes = source.ocrLinesBgr.call_args.args
        self.assertEqual((widths,padded,model,classes), ([54],56,"",4))
        self.assertEqual(len(raw), 48*54*3)
        self.assertFalse(reader(self.frame,self.roi,exclude=(60,10,70,50)))

    def test_clipped_lines_must_stop_and_no_weak_veto_is_lost(self):
        source = native_bridge(.18)
        reader = BridgeOcr(source,self.models)
        self.assertEqual(reader(self.frame,self.roi,only_rec=True,exclude=(50,40,80,100)),[])
        source.ocrLinesBgr.assert_not_called()
        result = reader(self.frame,self.roi,only_rec=True)
        self.assertEqual(result[0]["text"],"购买")
        self.assertAlmostEqual(result[0]["confidence"], .18)
        self.assertEqual(result[0]["box"],list(self.roi))
        source.ocrDetectBgr.assert_not_called()
        self.assertEqual(request_roi(self.frame,(-3,5,12,9)), (0,5,9,9))
        for roi in [(-3,5,12,9),(200,3,32,24),(1,1,0,9),(0,100,20,11)]:
            with self.assertRaises(InvalidOcr):
                reader(self.frame,roi,only_rec=True)
        self.assertEqual(source.ocrLinesBgr.call_count,1)

    def test_small_map_uses_linear_pixels_and_no_aspect_stretch_of_original(self):
        rng = np.random.default_rng(4801)
        for h,w in [(720,1280),(802,1280),(720,1600),(960,1280)]:
            frame = rng.integers(0,256,(h,w,3),dtype=np.uint8)
            small = scaled_input(frame)
            self.assertEqual(small.shape[1],960)
            self.assertEqual(small.shape[0]%32,0)
            self.assertTrue(np.array_equal(small,cv2.resize(frame,small.shape[1::-1],interpolation=cv2.INTER_LINEAR)))
            self.assertLessEqual(abs(small.shape[0] - h*960/w),16)
            self.assertLess(small.nbytes, frame.nbytes)
        box = np.zeros((64,160,3),np.uint8)
        self.assertIs(scaled_input(box),box)

    def test_detector_noise_and_a_weakly_read_price_are_different(self):
        mask = np.zeros((32,64),np.uint8)
        mask[9:14,5:8] = 1
        mask[18:24,20:46] = 2
        points = np.flatnonzero(mask)
        scores = np.where(mask.ravel()[points] == 1,.5001,.61).astype(np.float32)
        self.assertEqual(len(list(detect_regions(points,scores,(64,32),(64,32),threshold=.5))),2)
        boxes = list(detect_regions(points,scores,(64,32),(64,32)))
        self.assertEqual(len(boxes),1)
        bridge = native_bridge(.02)
        bridge.ocrDetectBgr = lambda *_: packed(points,scores)
        result = BridgeOcr(bridge,self.models)(self.frame,self.roi)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]["text"],"购买")
        self.assertAlmostEqual(result[0]["confidence"],.02)

    def test_detector_roundoff_never_turns_into_a_word(self):
        backend = object.__new__(AndroidReplayOcr)
        backend.det = Mock()
        output = np.array([-5.9604645e-8, .2999, .30, 1.000001], np.float32).reshape(1, 1, 2, 2)
        backend.det.run.return_value = (output,)
        image = np.zeros((2, 2, 3), np.uint8)
        points, values = backend.detect(image)
        np.testing.assert_array_equal(points, [2, 3])
        np.testing.assert_array_equal(values, np.float32([.30, 1.]))
        for bad in (-.00001, 1.00002, np.inf, -np.inf, np.nan):
            output[0, 0, 0, 0] = bad
            with self.assertRaises(ValueError):
                backend.detect(image)

    def test_invalid_outputs_do_not_become_empty_success(self):
        for raw in (b"x",b"",b"12345678"):
            with self.assertRaises(InvalidOcr):
                unpack_pairs(raw,2)
        for points in ([-1],[2000],[3,3],[25,20]):
            with self.assertRaises(InvalidOcr):
                list(detect_regions(np.array(points),np.ones(len(points)),(32,32),(50,50)))
        source = native_bridge()
        for result in (packed([4],[.99]),packed([1],[np.nan]),packed([2],[1.32])):
            source.ocrLinesBgr.return_value = result
            with self.assertRaises(InvalidOcr):
                BridgeOcr(source,self.models)(self.frame,self.roi,only_rec=True)

    def test_capture_owns_its_overlay_not_later_ui_state_or_a_zoom(self):
        from ma9_agent.android_host import run_chaquopy_task
        source = native_bridge()
        meta = [190,110,760,0,0,50,30,86,45]
        source.captureFrameMeta = lambda: meta
        source.takeLastRgbaBytes = lambda: bytes(190*110*4)
        source.getSafeInsetLeft = source.getSafeInsetRight = lambda: 0
        source.getSupportsMultitouch = lambda: False
        with patch("ma9_agent.android_host.AndroidHostSession") as session:
            run_chaquopy_task(str(self.root),str(self.root/"data"),"screen_probe","{}",source)
        hooks = session.call_args.kwargs
        source.isStopping = lambda: False
        frame = hooks["capture_fn"]()
        meta[:] = meta[:5]
        self.assertEqual(hooks["ocr_fn"](frame,self.roi,only_rec=True),[])
        source.ocrLinesBgr.assert_not_called()
        self.assertTrue(hooks["ocr_fn"](frame[:65,:150],self.roi,only_rec=True))
        self.assertTrue(hooks["ocr_fn"](hooks["capture_fn"](),self.roi,only_rec=True))
        self.assertFalse(hooks["ocr_fn"](frame,self.roi,only_rec=True))
        self.assertTrue(hooks["ocr_fn"](frame.copy(),self.roi,only_rec=True))

    def test_small_capture_maps_exclusion_outwards_once_and_releases_it(self):
        import gc
        import weakref
        from ma9_agent import viewport
        raw = np.zeros((540,960,3),np.uint8)
        viewport.bind_capture(raw,overlay=(100,21,200,45))
        canvas,layout = viewport.capture_canvas(raw,safe_inset_left=18)
        self.assertEqual(canvas.shape,(720,1280,3))
        self.assertEqual(viewport.capture_overlay(canvas),(133,28,267,60))
        self.assertEqual(viewport.capture_overlay(raw),(100,21,200,45))
        self.assertEqual(viewport.layout_of_frame(canvas).safe_inset_left,18)
        self.assertEqual(viewport.layout_of_frame(canvas).raw_width,1280)
        self.assertEqual(layout.raw_width,960)
        self.assertIsNone(viewport.capture_overlay(canvas[:]))
        self.assertIsNone(viewport.capture_overlay(canvas.copy()))
        key,owner=id(canvas),weakref.ref(canvas)
        del canvas
        gc.collect()
        self.assertIsNone(owner())
        self.assertNotIn(key,viewport._CAPTURES)

    def test_dark_edge_outliers_do_not_define_content_on_non_contiguous_rgba(self):
        from ma9_agent.viewport import detect_pillarbox_span
        rng = np.random.default_rng(5628)
        for w,h in ((1600,720),(1680,720),(2520,1080)):
            pixels = rng.integers(0,11,(h,w*2,4),dtype=np.uint8)[:,::2]
            pixels[:,:,3]=255
            pixels[h//2,83,0] = pixels[h//3,w-68,2] = 11
            pixels[2,7,1] = pixels[h-3,w-13,0] = 245
            band = pixels[int(h*.10):int(h*.90),:,:3]
            peaks = band.max(axis=(0,2))
            self.assertTrue(np.array_equal(peaks,band.max(axis=0).max(axis=1)))
            self.assertEqual(detect_pillarbox_span(pixels), (0, w))
            pixels[:, 83:w-67, :3] = 34
            pixels[h//2-22:h//2+23, 3:7, :3] = 150
            self.assertEqual(detect_pillarbox_span(pixels), (83, w-67))

    def test_wide_controller_scans_pillars_once_per_capture_even_if_buffer_reused(self):
        from ma9_agent import viewport
        from ma9_agent.device_port import CallableDevicePort
        raw = np.full((720,1600,3),95,np.uint8)
        raw[:,:80] = raw[:,-80:] = 0
        port = CallableDevicePort(capture_fn=lambda: raw, ocr_fn=lambda *_: [])
        with patch.object(viewport,"detect_pillarbox_span",wraps=viewport.detect_pillarbox_span) as scan:
            first=port.capture()
            for _ in range(5):
                self.assertEqual(viewport.layout_of_frame(first).active_left,80)
                self.assertIs(viewport.to_height_720p(first)[0],first)
            self.assertEqual(scan.call_count,1)
            raw[:] = 85
            second=port.capture()
            self.assertIs(first,second)
            self.assertEqual(viewport.layout_of_frame(second).active_left,0)
            self.assertEqual(scan.call_count,2)
            copy = raw.copy()
            viewport.layout_of_frame(copy)
            viewport.layout_of_frame(copy)
            self.assertEqual(scan.call_count,4)
