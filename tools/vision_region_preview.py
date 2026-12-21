"""Build an offline view of actual MA9 recognition regions, without actions or device access."""
from __future__ import annotations

import argparse
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from ma9_agent import ocr_regions
from ma9_agent.viewport import (MAX_LANDSCAPE_ASPECT, MIN_LANDSCAPE_ASPECT, REF_HEIGHT, REF_WIDTH,
                                ViewportLayout, capture_canvas, template_scales)
from ma9_agent.vision_nodes import VisionNodes, anchors, projected_roi

PRESETS = (
    ("16:9", 1920, 1080), ("Y700", 3040, 1904), ("16:10", 2560, 1600),
    ("3:2", 2160, 1440), ("4:3", 2048, 1536), ("20:9", 2400, 1080), ("21:9", 2520, 1080),
)
TYPES = {"TemplateMatch": "模板", "ColorMatch": "颜色", "OCR": "文字"}
ANCHORS = {"left": "左", "center": "中", "right": "右", "stretch": "展开", "top": "顶", "bottom": "底"}


def leaves(rule):
    """Do not mistake an And/Or container for a full-screen target."""
    if rule["recognition"] in ("And", "Or"):
        for item in rule.get("all_of", rule.get("any_of", ())):
            yield from leaves(item)
    else:
        yield rule


def _preset(name, width, height):
    frame = np.broadcast_to(np.uint8(128), (height, width, 3))
    layout = ViewportLayout.from_frame(frame)
    return [name, layout.canvas_width, layout.canvas_height]


def _layout(width, height):
    return ViewportLayout(width, height, width, height, 0, width)


def data_for(rules, *, samples=()):
    """Group identical projections, keeping actual per-size deltas from the production code."""
    layouts = [_layout(w, REF_HEIGHT) for w in range(REF_WIDTH, round(REF_HEIGHT*MAX_LANDSCAPE_ASPECT)+1)]
    layouts += [_layout(REF_WIDTH, h) for h in range(REF_HEIGHT+1, round(REF_WIDTH/MIN_LANDSCAPE_ASPECT)+1)]
    extras = []
    for path in samples:
        raw = path.read_bytes()
        if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("仅接受原始 PNG")
        frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise ValueError("无法解码样本")
        canvas, original = capture_canvas(frame)
        layout = replace(original, raw_width=canvas.shape[1], raw_height=canvas.shape[0])
        extras.append([sha256(raw).hexdigest(), len(layouts)])
        layouts.append(layout)

    distinct, nodes = {}, {}
    for name, rule in rules.items():
        ids = []
        for part in leaves(rule):
            kind = part["recognition"]
            key = kind, tuple(part.get("roi", (0, 0, REF_WIDTH, REF_HEIGHT))), anchors(part)
            if key not in distinct:
                distinct[key] = len(distinct), part
            index = distinct[key][0]
            if index not in ids:
                ids.append(index)
        if not ids:
            raise ValueError("组合识别缺少区域")
        nodes[name] = ids

    sequences, entries = {}, []
    for (kind, rect, anchor), (_, rule) in distinct.items():
        base = projected_roi(rule, layouts[0])
        seq = tuple(tuple(a-b for a, b in zip(projected_roi(rule, vp), base)) for vp in layouts)
        group = sequences.setdefault(seq, len(sequences))
        label = " · ".join(ANCHORS[t] for t in anchor)
        if kind == "OCR" and base in (ocr_regions.DETAIL, ocr_regions.CURRENCY):
            label = "中至右 · 底" if base[1] else "展开至右 · 顶"
        entries.append([TYPES[kind], label, base, group])
    sizes = [[p.canvas_width, p.canvas_height, p.active_left, p.active_right] for p in layouts]
    return dict(nodes=nodes, entries=entries, sizes=sizes, offsets=list(sequences),
                scales={h: template_scales(h, rounded=True) for h in sorted({s[1] for s in sizes})},
                devices=[_preset(*preset) for preset in PRESETS], samples=extras,
                bounds=[MIN_LANDSCAPE_ASPECT, MAX_LANDSCAPE_ASPECT, REF_WIDTH, REF_HEIGHT])


def build(output, *, samples=()):
    rules = VisionNodes(ROOT / "assets/resource").rules
    data = data_for(rules["nodes"], samples=samples)
    source = Path(__file__).with_suffix(".html").read_text("utf8")
    blob = json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("<", r"\u003c")
    if source.count("/*REGIONS*/null") != 1:
        raise ValueError("页面数据插槽错误")
    with output.open("x", encoding="utf8") as fp:
        fp.write(source.replace("/*REGIONS*/null", blob))
    return {"nodes": len(data["nodes"]), "regions": len(data["entries"]),
            "sizes": len(data["sizes"]), "bytes": output.stat().st_size}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--sample", action="append", type=Path, default=[],
                        help="可选。为带系统黑边的 PNG 计算真实活动区域，只嵌入摘要和几何。")
    args = parser.parse_args()
    print(json.dumps(build(args.output, samples=args.sample)))
