"""The local preview must report the same geometry that the packaged rules use."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import cv2
import numpy as np

from ma9_agent.viewport import ViewportLayout, capture_canvas, layout_of_frame, template_scales
from ma9_agent.vision_nodes import VisionNodes, projected_roi
from tools.vision_region_preview import ROOT, build, data_for, leaves


def decode(data, index, size):
    _, _, base, group = data["entries"][index]
    delta = data["offsets"][group][size]
    return tuple(b+d for b, d in zip(base, delta))


class RegionPreviewChecks(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = VisionNodes(ROOT/"assets/resource").rules["nodes"]
        cls.data = data_for(cls.rules)

    def test_all_preset_regions_follow_the_real_recursive_evaluator(self):
        data = self.data
        self.assertEqual(set(self.rules), set(data["nodes"]))
        for label, w, h in data["devices"]:
            layout = ViewportLayout(w, h, w, h, 0, w)
            slot = data["sizes"].index([w, h, 0, w])
            self.assertEqual(data["scales"][h], template_scales(h, rounded=True))
            for name, rule in self.rules.items():
                actual = {decode(data, i, slot) for i in data["nodes"][name]}
                expected = {projected_roi(n, layout) for n in leaves(rule)}
                self.assertEqual(actual, expected, (label, name))

    def test_exact_pixel_projection_including_odd_widths(self):
        for label in ("MPReadCurrency", "MPReadDetail", "MPReadBanner", "MPReadList",
                      "每日赛事_已选中", "通用弹窗_逐级返回", "语言切换_选择简体中文"):
            for slot, dim in enumerate(self.data["sizes"]):
                layout = ViewportLayout(*dim[:2], *dim)
                actual = {decode(self.data, i, slot) for i in self.data["nodes"][label]}
                self.assertEqual(actual, {projected_roi(n, layout) for n in leaves(self.rules[label])})

    def test_measure_barred_png_without_embedding_path_pixels_or_actions(self):
        frame = np.full((720, 1600, 3), 85, np.uint8)
        frame[:, :155] = frame[:, -165:] = 0
        raw = cv2.imencode(".png", frame)[1].tobytes()
        with TemporaryDirectory() as folder:
            cap = Path(folder)/"private-name.png"
            cap.write_bytes(raw)
            output = Path(folder)/"screen.html"
            build(output, samples=(cap,))
            source = output.read_text("utf8")
            self.assertNotIn(cap.name, source)
            self.assertNotIn("data:image", source)
            self.assertIn("connect-src 'none'", source)
            data = json.loads(source.split("const D=", 1)[1].split(";\n", 1)[0])
            digest, slot = data["samples"][0]
            self.assertEqual(digest, sha256(raw).hexdigest())
            canvas, _ = capture_canvas(frame)
            layout = layout_of_frame(canvas)
            self.assertEqual(data["sizes"][slot], [1600, 720, 155, 1435])
            for name in ("MPReadCurrency", "通用弹窗_逐级返回", "每日赛事_已选中"):
                self.assertEqual(decode(data, data["nodes"][name][0], slot),
                                 projected_roi(self.rules[name], layout))
            with self.assertRaises(FileExistsError):
                build(output)
