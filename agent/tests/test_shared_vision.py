"""Same canvas, same evidence, identical decisions in both hosts."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock

import cv2
import numpy as np

from ma9_agent.android_host import decode_ocr_json
from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort, StoragePaths
from ma9_agent.selection_runtime import ocr_roi, read_ocr_region
from ma9_agent.vision import match_template, ocr_rows


class SharedVisionTests(TestCase):
    def test_conflicting_and_weak_text_survives_both_hosts(self):
        data = [(" 免费 ", .97), ("$", .19), ("购买", .02), ("确认", .99)]
        roi = (-1, 700, 31, 105)
        box = (2., 703., 19.8, 18.)
        rows = [dict(text=t, confidence=v, box=box) for t, v in data]
        android = AndroidContextBridge(CallableDevicePort(capture_fn=lambda: None,
                    ocr_fn=lambda f, r: rows if r == (0, 700, 30, 102) else []))
        desktop = MagicMock()
        desktop.run_recognition_direct.return_value = SimpleNamespace(all_results=[
            SimpleNamespace(text=t, score=v, box=box) for t, v in data])
        frame = np.zeros((802, 1280, 3), np.uint8)
        expected = [dict(text=t.strip(), confidence=v, box=[2, 703, 20, 18]) for t, v in data]
        self.assertEqual(ocr_roi(desktop, frame, roi), expected)
        self.assertEqual(ocr_roi(android, frame, roi), expected)
        self.assertEqual(tuple(desktop.run_recognition_direct.call_args.args[1].roi), (0, 700, 30, 102))

    def test_corrupt_row_cannot_remove_veto_and_authorize(self):
        good = dict(text="免费", confidence=.99, box=[1, 2, 35, 22])
        for bad in (dict(confidence=float("nan")), dict(confidence=1.2), dict(box=[2, 2, 0, 3]),
                    dict(box=[1, float("inf"), 30, 20])):
            words = [good, {**good, "text": "购买", **bad}]
            for read in (ocr_rows, lambda rows: decode_ocr_json(rows, strict=True)):
                with self.assertRaises(ValueError):
                    read(words)

    def test_constant_template_and_broken_assets_cannot_authorize(self):
        frame = np.full((720, 1280, 3), 95, np.uint8)
        with TemporaryDirectory() as d:
            root = Path(d) / "模板"
            root.mkdir()
            cv2.imencode(".png", np.full((15, 20, 3), (141, 35, 96), np.uint8))[1].tofile(root/"solid.png")
            (root/"bad.png").write_bytes(b"")
            for name in ("solid.png", "bad.png", "absent.png", "../other.png"):
                self.assertFalse(match_template(frame, root, name)[0])

    def test_scaled_rule_can_see_the_full_control_without_accepting_a_new_center(self):
        from ma9_agent.vision import _scale_window
        rng = np.random.default_rng(129)
        with TemporaryDirectory() as d:
            canvas = np.zeros((960,1280,3),np.uint8)
            for h,w in ((25,38),(24,39)):
                src = rng.integers(0,256,(h,w,3),dtype=np.uint8)
                cv2.imencode(".png",src)[1].tofile(Path(d)/"control.png")
                scaled = cv2.resize(src,None,fx=960/720,fy=960/720)
                sh,sw = scaled.shape[:2]
                ref = 644,710,w,h
                left,top,right,bottom = _scale_window((644,710,644+w,710+h),(h,w),(sh,sw),canvas.shape)
                self.assertEqual((right-left,bottom-top),(sw,sh))
                self.assertEqual((left+sw//2,top+sh//2),(644+w//2,710+h//2))
                for dx,dy in ((0,0),(-1,0),(0,1),(1,0),(0,-1)):
                    canvas[:] = 0
                    canvas[top+dy:bottom+dy,left+dx:right+dx] = scaled
                    result = match_template(canvas,d,"control.png",ref,.99,unique=True,fixed_centers=True)
                    self.assertEqual(result[0],not (dx or dy))
                    self.assertFalse(match_template(canvas,d,"control.png",ref,.99)[0])

    def test_template_path_and_scales_are_shared(self):
        storage = StoragePaths.desktop(Path(__file__).resolve().parents[2])
        mobile = AndroidContextBridge(CallableDevicePort(capture_fn=lambda: None,
                                      ocr_fn=lambda *_: []), storage=storage)
        path = "navigation/duel/detail_select_text.png"
        tpl = cv2.imread(str(storage.image_root / path))
        for height, scale in ((720, 1.), (802, 1.), (802, (802/720)**.5), (802, 802/720)):
            frame = np.zeros((height, 1280, 3), np.uint8)
            sample = cv2.resize(tpl, None, fx=scale, fy=scale)
            h, w = sample.shape[:2]
            y = height - 85
            frame[y:y+h, 1100:1100+w] = sample
            roi = (1020, height-110, 240, 105)
            result = match_template(frame, storage.image_root, path, roi, .97)
            self.assertEqual(result, mobile.match_template(frame, path, roi, .97))
            self.assertTrue(result[0])
            self.assertEqual(result[2], (1100, y, w, h))



class SharedPipelineTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from ma9_agent.vision_nodes import VisionNodes
        cls.root = Path(__file__).resolve().parents[2]
        cls.storage = StoragePaths.desktop(cls.root)
        cls.engine = VisionNodes(cls.storage.image_root.parent)

    def test_english_keys_stage_identical_bytes_from_lf_and_crlf_checkouts(self):
        from hashlib import sha256
        from tools.prepare_android_bundle import _stage_english_keys

        pinned = b"A\r\nb\r\n \r\n"
        digest = sha256(pinned).hexdigest()
        with TemporaryDirectory() as folder:
            src = Path(folder) / "keys.txt"
            dst = Path(folder) / "english_v4/keys.txt"
            for raw, submodule in ((b"A\nb\n \n", True), (pinned, True), (pinned, False)):
                with self.subTest(raw=raw, submodule=submodule):
                    src.write_bytes(raw)
                    size = _stage_english_keys(src, dst, digest, from_submodule=submodule)
                    self.assertEqual((size, dst.read_bytes()), (len(pinned), pinned))
                    self.assertEqual(src.read_bytes(), raw)

    def test_english_keys_reject_altered_tokens_or_noncanonical_desktop_files(self):
        from hashlib import sha256
        from tools.prepare_android_bundle import _stage_english_keys

        digest = sha256(b"A\r\nb\r\n \r\n").hexdigest()
        with TemporaryDirectory() as folder:
            src = Path(folder) / "keys.txt"
            dst = Path(folder) / "english_v4/keys.txt"
            for raw, submodule in ((b"A\nb\n \n", False), (b"A\r\nb\n \n", True),
                                   (b"A\nB\n \n", True), (b"A\nb\n\n", True), (b"A\nb\n ", True)):
                with self.subTest(raw=raw, submodule=submodule):
                    src.write_bytes(raw)
                    with self.assertRaisesRegex(ValueError, "asset mismatch: keys.txt"):
                        _stage_english_keys(src, dst, digest, from_submodule=submodule)
                    self.assertFalse(dst.exists())

    def test_two_packages_use_identical_observation_only_nodes(self):
        import json
        from tools.build_baseline_package import copy_pipelines
        from tools.prepare_android_bundle import stage_android_bundle
        from ma9_agent.mp_observation import OCR_NODES
        from ma9_agent.vision_rules import FILENAME
        with TemporaryDirectory() as directory:
            root = Path(directory)
            copy_pipelines(root / "portable")
            from tools.offline_assets import model_checkout
            meta = stage_android_bundle(self.root, root / "mobile", model_root=model_checkout(self.root))
            from ma9_agent.ocr_models import verified_ocr_models, ENGLISH_OCR_PINS
            bundle = root / "mobile/assets/ma9_bundle"
            named = bundle / "ocr/english_v4"
            self.assertEqual({f.name for f in named.iterdir()}, {"keys.txt", "rec.onnx"})
            self.assertEqual(meta["named_ocr_sha256"], {"english_v4": ENGLISH_OCR_PINS})
            self.assertEqual(verified_ocr_models(bundle), meta["named_ocr_sha256"])
            (named / "keys.txt").write_text("changed", "utf8")
            with self.assertRaises(ValueError):
                verified_ocr_models(bundle)
            desktop = root / "portable/resource" / FILENAME
            android = root / "mobile/assets/ma9_bundle/assets/resource" / FILENAME
            self.assertEqual(desktop.read_bytes(), android.read_bytes())
            self.assertEqual(json.loads(desktop.read_bytes()), self.engine.rules)
            self.assertGreaterEqual(meta["vision"]["templates"], 184)
            self.assertGreaterEqual(meta["vision"]["nodes"], 514)
            for key in ("action", "custom_action", "next", "target", "attach", "on_error", "DirectHit"):
                self.assertNotIn(f'"{key}"', desktop.read_text("utf8"))
            for roi, key in OCR_NODES.items():
                node = self.engine.rules["nodes"][key]
                self.assertEqual(tuple(node["roi"]), roi)
                self.assertEqual(node.get("only_rec", False), key == "MPReadEntryToken")

    def test_host_specific_recognition_is_confined_to_the_two_entry_points(self):
        import ast
        names = {"post_recognition", "post_recognition_direct", "run_recognition", "run_recognition_direct"}
        leaks = []
        for path in sorted((self.root / "agent/ma9_agent").rglob("*.py")):
            if path.name in {"selection_runtime.py", "vision_nodes.py"}:
                continue
            source = path.read_text("utf-8-sig")
            if not any(token in source for token in names):
                continue
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in names:
                    leaks.append((path.name, node.lineno))
        self.assertEqual(leaks, [], "Use vision_nodes.recognize or selection_runtime.ocr_roi")

    def test_mp_readers_follow_the_same_layout_as_the_packaged_nodes(self):
        from ma9_agent import ocr_regions as fields
        from ma9_agent.viewport import layout_of_frame
        from ma9_agent.vision_nodes import projected_roi
        # (W,H,pillarbox,expected left edge of fuel/PLAY strip,expected right)
        for w,h,bars,start,end in [(1280,720,0,450,1260), (1280,802,0,426,1260),
                                  (1280,960,0,426,1260), (1600,720,0,610,1580),
                                  (1680,720,200,650,1460)]:
            frame = np.full((h,w,3), 65, np.uint8)
            if bars:
                frame[:,:bars] = frame[:,-bars:] = 0
            layout = layout_of_frame(frame)
            for ref, name in fields.OCR_NODES.items():
                roi = fields.on_frame(frame,ref)
                node = self.engine.rules["nodes"][name]
                self.assertEqual(roi, projected_roi(node,layout))
                requests = []
                self.engine.recognize(name,frame,ocr=lambda f,r,**opts: requests.append((r,opts)) or [])
                self.assertEqual(requests,[(roi, {"only_rec": ref == fields.TOKEN_ROI})])
                if (w,h) == (1280,720):
                    self.assertEqual(roi,ref)
            self.assertEqual(fields.on_frame(frame,fields.FULL),(0,0,w,h))
            self.assertEqual(fields.on_frame(frame,fields.DETAIL),(start,h-140,end-start,130))
            self.assertEqual(fields.on_frame(frame,fields.TOKEN_ROI),(w-bars-594,12,106,36))
            self.assertEqual(fields.on_frame(frame,fields.CAR_LIST),(bars,190+(h-720)//2,w-2*bars,480))
            x,y,width,height = fields.on_frame(frame,fields.CURRENCY)
            for anchor in ("right","stretch"):
                left,_,rw,_ = layout.roi_xywh_to_canvas((690,10,320,42),anchor)
                self.assertLessEqual(x,left)
                self.assertGreaterEqual(x+width,left+rw)

    def test_unsupported_recognition_does_not_silently_change_behavior(self):
        from ma9_agent.vision_rules import _visual
        base = dict(recognition="TemplateMatch", template="safe.png", roi=[1,2,30,40], threshold=.91)
        for change in (dict(inverse=True), dict(green_mask=True), dict(threshold=0),
                       dict(roi=[1,2,35,-3]), dict(template="../invalid.png")):
            with self.assertRaises(ValueError):
                _visual({**base, **change}, set())

    def test_no_partial_server_proof_and_no_routing_or_color_swap(self):
        from ma9_agent.vision_nodes import projected_roi
        from ma9_agent.viewport import layout_of_frame
        for h, w in ((720, 1280), (802,1280), (720,1600), (960,1280)):
            frame = np.full((h,w,3), 15, np.uint8)
            engine = self.engine
            key = "服务器错误关闭"
            for index, node in enumerate(engine.rules["nodes"][key]["all_of"]):
                x, y, width, height = projected_roi(node, layout_of_frame(frame))
                tpl = cv2.imread(str(engine.images / node["template"][0]))
                th, tw = tpl.shape[:2]
                self.assertTrue(th <= height and tw <= width)
                frame[y:y+th,x:x+tw] = tpl
                self.assertEqual(engine.recognize(key, frame).hit, index == 1)
            self.assertFalse(engine.recognize("MyTask4", frame).hit)
            self.assertFalse(engine.recognize("not_a_real_node", frame).hit)
            node = dict(recognition="ColorMatch", method=4, roi=[589,502,20,13],
                        lower=[180,240,0], upper=[210,255,40], count=120)
            layout = layout_of_frame(frame)
            x, y, _, _ = projected_roi(node, layout)
            frame[y:y+6,x:x+20] = (12,250,190)
            self.assertTrue(engine._evaluate(node, frame, layout, None).hit)
            frame[y,x] = 0
            self.assertFalse(engine._evaluate(node, frame, layout, None).hit)
            frame[y:y+6,x:x+20] = (190,250,12)
            self.assertFalse(engine._evaluate(node, frame, layout, None).hit)

    def test_nonunique_or_modified_template_is_not_a_target(self):
        import hashlib
        with TemporaryDirectory() as folder:
            rng = np.random.default_rng(24)
            image = rng.integers(0, 256, (60,160,3), dtype=np.uint8)
            sample = image[:20,:20].copy()
            raw = cv2.imencode(".png",sample)[1].tobytes()
            (Path(folder)/"ok.png").write_bytes(raw)
            def read(digest=hashlib.sha256(raw).hexdigest()):
                return match_template(image, folder, "ok.png", unique=True, digest=digest)[0]
            self.assertTrue(read())
            self.assertFalse(read("00" * 32))
            image[25:45,100:120] = sample
            self.assertFalse(read())
            image[25:45,100:120] = 0
            self.assertTrue(read())
            (Path(folder) / "ok.png").write_bytes(raw + b"altered")
            self.assertFalse(read())
            (Path(folder) / "ok.png").unlink()
            self.assertFalse(read())

    def test_duel_guarded_select_uses_template_bright_color_and_positive_ocr(self):
        from ma9_agent.duel_vehicle_runtime import (GuardedDuelScan, SELECT_BUTTON_TEMPLATE,
                                                   _select_button_ready)
        template = cv2.imread(str(self.storage.image_root / SELECT_BUTTON_TEMPLATE))
        rows = [{"text": "选择", "confidence": .96, "box": [1090,650,52,28]}]
        for h,w in ((720,1280),(802,1280),(720,1600)):
            frame = np.full((h,w,3), 45, np.uint8)
            source = AndroidContextBridge(CallableDevicePort(capture_fn=lambda: frame,
                        ocr_fn=lambda *_: rows), storage=self.storage)
            calls = []
            context = GuardedDuelScan(source, lambda: frame, lambda f, roi: calls.append(roi) or rows)
            x,y=w-190,h-85
            frame[h-95:h-30,w-235:w-45] = (0,255,175)
            self.assertFalse(_select_button_ready(context,frame))
            th,tw=template.shape[:2]
            frame[y:y+th,x:x+tw]=template
            self.assertTrue(_select_button_ready(context,frame))
            self.assertEqual(calls[-1], (w-260,h-110,240,100))
            rows[0]["text"]="购买"
            self.assertFalse(_select_button_ready(context,frame))
            rows[0]["text"]="选择"
            frame[h-95:h-30,w-235:w-45] //= 2
            self.assertFalse(_select_button_ready(context,frame))


class OcrPathTests(TestCase):
    def test_named_model_reaches_both_engines_without_a_silent_fallback(self):
        from ma9_agent.android_host import _bridge_ocr
        image = np.zeros((802, 1280, 3), np.uint8)
        box = (174, 135, 63, 25)
        bridge = MagicMock()
        bridge.ocrCropBgr.return_value = '[{"text":"J50","box":[0,0,63,25],"confidence":0.92}]'
        mobile = AndroidContextBridge(CallableDevicePort(capture_fn=lambda: image,
            ocr_fn=lambda *args, **kwargs: _bridge_ocr(bridge, *args, **kwargs)))
        desktop = MagicMock()
        desktop.run_recognition_direct.return_value = SimpleNamespace(all_results=[
            SimpleNamespace(text="J50", box=box, score=.92)])
        for host in (mobile, desktop):
            self.assertEqual(read_ocr_region(host, image, box, model="english_v4", only_rec=True),
                             [dict(text="J50", box=list(box), confidence=.92)])
            with self.assertRaises(ValueError):
                read_ocr_region(host, image, box, model="not_registered")
        self.assertEqual(bridge.ocrCropBgr.call_count, 1)
        self.assertEqual(bridge.ocrCropBgr.call_args.args[1:], (1280, 802, *box, True, "english_v4"))
        params = desktop.run_recognition_direct.call_args.args[1]
        self.assertEqual((params.model, params.only_rec), ("english_v4", True))
        with self.assertRaises(RuntimeError):
            _bridge_ocr(SimpleNamespace(), image, box, model="english_v4")

    def test_full_and_non_counter_reads_do_not_scan_the_letterbox(self):
        from ma9_agent.mp_observation import FrameReader, FULL
        from unittest.mock import patch
        frame = np.zeros((720, 1600, 3), np.uint8)
        context = CallableDevicePort(capture_fn=lambda: frame, ocr_fn=lambda f, r: [])
        reader = FrameReader(lambda _: frame, ocr_roi, lambda: None)
        with patch("ma9_agent.mp_observation.layout_of_frame", side_effect=AssertionError):
            reader.read(context, frame, FULL)
            reader.read(context, frame, (0, 190, 1600, 480))

    def test_only_transfers_crop_and_restores_offset_once(self):
        from ma9_agent.android_host import _bridge_ocr
        f = np.zeros((802,1280,3), np.uint8)
        f[13:15,689:691] = [3,77,119]
        roi = (686,12,106,36)
        bridge = MagicMock()
        bridge.ocrCropBgr.return_value = '[{"text":"59,072","box":[1,2,100,28],"confidence":0.97}]'
        rows = _bridge_ocr(bridge,f,roi,only_rec=True)
        self.assertEqual(rows[0]["box"],[687,14,100,28])
        bridge.ocrCropBgr.assert_called_once_with(f[12:48,686:792].tobytes(),1280,802,*roi,True,"")
        bridge.ocrBgr.assert_not_called()
        bridge.ocrCropBgr.return_value = '[{"text":"确认","box":[680,12,100,28],"confidence":0.94}]'
        with self.assertRaises(ValueError):
            _bridge_ocr(bridge,f,roi,only_rec=True)

    def test_same_frame_full_alias_cache_and_new_capture_reset(self):
        from ma9_agent.mp_observation import FrameReader, FULL
        from ma9_agent.viewport import full_frame_roi
        for h,w in ((720,1280),(802,1280),(720,1600)):
            f = np.zeros((h,w,3), np.uint8)
            calls, lines = [], []
            context = AndroidContextBridge(CallableDevicePort(capture_fn=lambda: f,
                ocr_fn=lambda _, roi, **opt: (lines if opt.get("only_rec") else calls).append(roi) or []))
            reader = FrameReader(lambda _: f, ocr_roi, lambda: None)
            for i in range(2):
                reader.capture(context)
                reader.read(context,f,FULL)
                reader.read(context,f,full_frame_roi(f))
                reader.read(context,f,(w-594,12,106,36))
                self.assertIs(reader.clean_frame(context), f)
                self.assertEqual(calls, [(0,0,w,h)]*(i+1))
                self.assertEqual(lines, [(w-594,12,106,36)]*(i+1))

    def test_line_read_aborts_on_stop_or_conflict(self):
        from ma9_agent.mp_event_runtime import read_digits
        image = np.zeros((720,1280,3),np.uint8)
        roi = (22,10,36,24)
        good = dict(text="１０",confidence=.88,box=roi)
        line = MagicMock(return_value=[good])
        port = CallableDevicePort(capture_fn=lambda: image, ocr_fn=line)
        self.assertEqual(read_digits(port,image,roi),"10")
        line.return_value = [good,dict(good,text="购买",confidence=.1)]
        self.assertIsNone(read_digits(port,image,roi))
        stopped = CallableDevicePort(capture_fn=lambda: image,ocr_fn=line, stop_fn=lambda:True)
        with self.assertRaises(RuntimeError):
            read_digits(stopped,image,roi)
        self.assertEqual(line.call_count,2)
