"""Compare both packaged OCR readers on stored vehicle plates or named OCR nodes.

Requires the desktop Maa SDK, OpenCV and an optional local ONNX Runtime.
The expected labels are from the capture names, never from another model.
No frame or player name is saved to the report.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "tools")]

from ma9_agent.vehicle_screen import normalize_vehicle_key as key
from ma9_agent.vision import ocr_rows
from ma9_agent.viewport import to_height_720p
from replay_android_ocr import AndroidReplayOcr
from replay_vision_nodes import native_recognizer

# The model line scrolls on long names. Even a complete-looking "PANAMERA
# TURBO" is missing a final S. A partial model is never an identity label.
MARQUEES = {
    "DS Automobiles DS E-Tense Performance", "Lamborghini Huracan Super Trofeo EVO",
    "Mercedes-Benz Mercedes-AMG GT Black Series", "Mitsubishi Lancer Evolution",
    "Nissan 370Z Nismo Neon Edition", "Porsche Panamera Turbo S",
}
LONG_MAKES = ("DS Automobiles", "Aston Martin", "Bentley Mulliner")


def label_regions(path, image):
    """Annotated 720p capture set only. This is not a vehicle selection rule."""
    if image.shape != (720, 1280, 3):
        raise ValueError(f"unexpected fixture shape: {path.name}")
    title = path.stem.split("_")[2]
    make = next((m for m in LONG_MAKES if title.startswith(m + " ")), title.split(" ")[0])
    model = None if title in MARQUEES else title[len(make)+1:]
    for text, top, h in ((make, 111, 20), (model, 135, 25)):
        if not text:
            continue
        # The two white plate backgrounds have distinct widths in each image.
        white = image[top:top+h, 173:410].min(axis=2) > 205
        columns = np.flatnonzero(white.sum(axis=0) > h*.63)
        if not len(columns) or columns[0] > 4:
            raise ValueError(f"missing annotated plate: {path.name}")
        yield text, (174, top, int(columns[-1]), h)


def load_pinned_frame(case):
    path = (ROOT / case["path"]).resolve()
    if ROOT not in path.parents or path.suffix.lower() != ".png" or Path(case["path"]).is_absolute():
        raise ValueError("样本路径无效")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != case["sha256"]:
        raise ValueError("样本已变化")
    image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("样本图片解码失败")
    return to_height_720p(image)


def engines(resource, models):
    from maa.pipeline import JOCR, JRecognitionType
    recognize = native_recognizer(resource)

    def desktop(frame, roi, *, only_rec=False, model=""):
        detail = recognize(JRecognitionType.OCR, JOCR(roi=roi, only_rec=only_rec, model=model), frame)
        return ocr_rows(detail.all_results)

    return desktop, AndroidReplayOcr(models)


def compare_plates(folder, readers):
    records, clipped = [], 0
    paths = sorted(folder.glob("多人游戏_车辆详情_*png"))
    if not paths:
        raise ValueError("缺少车辆详情原图")
    for path in paths:
        image = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        fields = list(label_regions(path, image))
        clipped += int(len(fields) == 1)
        for label, roi in fields:
            for model in ("", "english_v4"):
                values = []
                for engine in readers:
                    rows = engine(image, roi, model=model, only_rec=True)
                    values.append(rows[0]["text"] if len(rows) == 1 else "")
                d, m = map(key, values)
                records.append(dict(frame=path.stem, roi=roi, label=label, model=model or "default",
                                    desktop=values[0], mobile=values[1], desktop_ok=d == key(label),
                                    mobile_ok=m == key(label), agree=d == m))
    counts = dict(frames=len(paths), omitted_scrolling_fields=clipped)
    for model in ("default", "english_v4"):
        group = [row for row in records if row["model"] == model]
        counts[model] = dict(fields=len(group), **{
            field: sum(row[field] for row in group) for field in ("desktop_ok", "mobile_ok", "agree")})
    return dict(counts=counts, records=records)


def expected_reference(resource):
    # Use the original visual parameters directly. The packaged task graph
    # intentionally omits the SDK sample containing one of the text rules.
    from maa.pipeline import JOCR, JRecognitionType
    infer = native_recognizer(resource)

    def reference(node, frame):
        param = JOCR(roi=tuple(node.get("roi", (0,0,1280,720))),
                     expected=[node["expected"]], threshold=node.get("threshold", .3),
                     only_rec=node.get("only_rec", False))
        return bool(infer(JRecognitionType.OCR, param, frame).hit)

    return reference


def compare_nodes(cases, readers, rules, reference=None):
    """Replay named rules on the same canvas. Keep routing and raw player text out."""
    from collections import Counter, defaultdict
    from ma9_agent.screen_evidence import compact
    from ma9_agent.viewport import capture_canvas
    if len(readers) != 2 or len(rules) != 2 or rules[0].rules != rules[1].rules:
        raise ValueError("双端识别规则或读取器不匹配")
    nodes = {k: n for k,n in rules[0].rules["nodes"].items() if n["recognition"] == "OCR"}
    if not cases or not nodes or len({c["sha256"] for c in cases}) != len(cases):
        raise ValueError("缺少 OCR 节点、原图或包含重复原图")
    coverage, canvases = defaultdict(Counter), Counter()
    different, decisions, inputs, native_errors = [], [], [], []
    for index, case in enumerate(cases):
        image, _ = load_pinned_frame(case)
        frame, _ = capture_canvas(image)
        size = (frame.shape[1], frame.shape[0])
        canvases["%dx%d" % size] += 1
        samples = [{}, {}]
        for name, node in nodes.items():
            entries = []
            for reader, engine, cache in zip(readers,rules,samples):
                calls = []

                def read(pixels, roi, *, only_rec):
                    key = roi, only_rec
                    calls.append(key)
                    if key not in cache:
                        cache[key] = reader(pixels, roi, only_rec=only_rec)
                    return cache[key]

                result = engine.recognize(name, frame, ocr=read)
                if len(calls) != 1:
                    raise ValueError("OCR 节点未按预期发起一次读取")
                entries.append((calls[0],result))
            first, second = (item[1] for item in entries)
            counter = coverage[name]
            counter["frames"] += 1
            counter["desktop_hit"] += int(first.hit)
            counter["android_hit"] += int(second.hit)
            marker = dict(index=index, node=name)
            if entries[0][0] != entries[1][0]:
                inputs.append(marker)
            # Empty expected text just requests rows. A hit on those six
            # nodes says nothing about the correctness of the amount/identity.
            if first.hit != second.hit:
                target = decisions if node.get("expected") else different
                target.append(dict(**marker, desktop=first.hit))
            if node.get("expected") and reference is not None and size == (1280,720):
                old = reference(node, frame)
                counter["native_checks"] += 1
                if old != first.hit:
                    native_errors.append(marker)
            if node.get("only_rec"):
                texts = [tuple(compact(t.text) for t in r.all_results) for r in (first,second)]
                counter["same_line"] += int(texts[0] == texts[1])
                counter["same_nonempty_line"] += int(bool(texts[0]) and texts[0] == texts[1])
    return dict(counts=dict(frames=len(cases), canvases=canvases, nodes=len(nodes),
                            comparisons=len(nodes)*len(cases), different_requests=len(inputs),
                            different_decisions=len(decisions), different_row_presence=len(different),
                            desktop_native_differences=len(native_errors)),
                coverage=coverage, different_requests=inputs, different_decisions=decisions,
                different_row_presence=different, desktop_native_differences=native_errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portable", type=Path, required=True, help="隔离的桌面验收包")
    parser.add_argument("--mobile", type=Path, default=ROOT / "android/app/src/main/assets/ma9_bundle")
    parser.add_argument("--captures", type=Path, default=ROOT / "captures")
    parser.add_argument("--nodes", type=Path, help="回放带摘要的非重复原图清单，对照所有 OCR 节点")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.report and args.report.exists():
        parser.error("请选择未使用的报告文件名")
    resource = (args.portable / "resource").resolve()
    readers = engines(resource, args.mobile / "ocr")
    if args.nodes:
        from ma9_agent.vision_nodes import VisionNodes
        registries = (VisionNodes(resource), VisionNodes(args.mobile/"assets/resource"))
        result = compare_nodes(json.loads(args.nodes.read_bytes()), readers, registries, expected_reference(resource))
    else:
        result = compare_plates(args.captures, readers)
    if args.report:
        with args.report.open("x", encoding="utf8") as out:
            json.dump(result, out, ensure_ascii=False, indent=2)
    print(json.dumps(result["counts"], ensure_ascii=False))
    if args.nodes and any(result[k] for k in ("different_requests","different_decisions","desktop_native_differences")):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
