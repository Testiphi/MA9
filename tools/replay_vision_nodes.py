"""Replay the full set of non-OCR MFA image rules on saved 720p frames.

The offline controller rejects all capture and input. Recognition jobs are
submitted directly with stored pixels. No tasks, actions or ADB device run.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.vision_nodes import VisionNodes


def native_recognizer(resource):
    from maa.controller import CustomController
    from maa.define import LoggingLevelEnum
    from maa.resource import Resource
    from maa.tasker import Tasker

    class NoInput(CustomController):
        def connect(self):
            return True

        def request_uuid(self):
            return "ma9-offline-vision"

        def reject(self, *args):
            raise AssertionError("No capture, input or device operations in offline replay")

        touch_down = touch_up = touch_move = click = swipe = reject
        start_app = stop_app = press_key = input_text = shell = screencap = reject

    Tasker.set_log_dir("")
    Tasker.set_stdout_level(LoggingLevelEnum.Error)
    Tasker.set_save_draw(False)
    Tasker.set_reco_image_cache_limit(2)
    res, control, tasker = Resource(), NoInput(), Tasker()
    if not (res.post_bundle(resource).wait().succeeded
            and control.post_connection().wait().succeeded and tasker.bind(res, control)):
        raise RuntimeError("MFA 离线识别初始化失败")

    def recognize(kind, params, frame):
        # Keep the standalone controller/resource alive while the job runs.
        _ = control, res
        task = tasker.post_recognition(kind, params, frame).get(wait=True)
        if not task or not task.nodes or task.nodes[0].recognition is None:
            raise RuntimeError("原生引擎没有返回识别记录")
        return task.nodes[0].recognition

    return recognize


def reference(resource):
    from maa.pipeline import JAnd, JRecognitionType
    recognize = native_recognizer(resource)

    def read(name, rule, frame):
        children = rule["all_of"] if name == "服务器错误关闭" else [name]
        detail = recognize(JRecognitionType.And, JAnd(all_of=children), frame)
        return tuple(detail.box) if detail.hit else None

    return read


def compare_locations(engine, frame, name, old, new):
    """Audit different box choices against the same unmodified target pixels."""
    rule = engine.rules["nodes"][name]
    while rule["recognition"] == "And":
        rule = rule["all_of"][rule.get("box_index", 0)]
    if (rule["recognition"] != "TemplateMatch" or old[2:] != new[2:]
            or max(abs(a-b) for a, b in zip(old, new)) > 2):
        return {"stronger_same_target": False}

    def similarity(box):
        x, y, w, h = box
        patch = frame[y:y+h, x:x+w]
        scores = []
        for key in rule["template"]:
            data = np.fromfile(engine.images / key, np.uint8)
            sample = cv2.imdecode(data, cv2.IMREAD_COLOR)
            if sample is not None and sample.shape == patch.shape:
                scores.append(float(cv2.matchTemplate(patch, sample, cv2.TM_CCOEFF_NORMED)[0,0]))
        return max(scores, default=-1.)

    before, after = similarity(old), similarity(new)
    return {"old_score": before, "new_score": after,
            "stronger_same_target": after > before >= rule["threshold"]}


def replay(folder, *, root=ROOT):
    resource = root / "assets/resource"
    engine = VisionNodes(resource)
    native = reference(resource)
    groups = defaultdict(list)
    nodes = engine.rules["nodes"]
    for name, node in nodes.items():
        if node["recognition"] != "OCR":
            groups[json.dumps(node, sort_keys=True)].append(name)
    native_ms, shared_ms = [], []
    changed, moved = [], []
    counts = defaultdict(int)
    frame_count = 0
    for path in sorted(folder.glob("*.png")):
        frame = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None or frame.shape != (720,1280,3):
            continue
        frame_count += 1
        for names in groups.values():
            name = names[0]
            start = perf_counter()
            old = native(name, nodes[name], frame)
            middle = perf_counter()
            new = engine.recognize(name, frame).box
            end = perf_counter()
            native_ms.append((middle-start)*1e3)
            shared_ms.append((end-middle)*1e3)
            if old:
                for key in names:
                    counts[key] += 1
            if (old is None) != (new is None):
                changed.append(dict(image=path.name, node=name, old=old, new=new))
            elif old != new:
                moved.append(dict(image=path.name, node=name, old=old, new=new,
                                  **compare_locations(engine, frame, name, old, new)))
    if not frame_count or not counts:
        raise ValueError("没有 720p 画面或缺少所有正例")
    return dict(frames=frame_count, distinct_rules=len(groups),
                named_nodes=sum(map(len, groups.values())), actual_comparisons=len(shared_ms),
                equivalent_comparisons=frame_count*sum(map(len, groups.values())),
                native_named_hits=sum(counts.values()), changed=changed, moved=moved,
                native_median_ms=round(median(native_ms),4), shared_median_ms=round(median(shared_ms),4),
                native_total_s=round(sum(native_ms)/1000,3), shared_total_s=round(sum(shared_ms)/1000,3),
                named_hits=counts, vision_sha256=rules_hash(engine.rules))


def template_specs(rules):
    """Yield each distinct template+window, independent of compound node aliases."""
    specs = {}

    def visit(node):
        for key in ("all_of", "any_of"):
            for child in node.get(key, []):
                visit(child)
        if node["recognition"] == "TemplateMatch":
            for path in node["template"]:
                ref = tuple(node.get("roi", (0,0,1280,720)))
                specs[(path,ref)] = max(specs.get((path,ref),0.), node["threshold"])

    for node in rules["nodes"].values():
        visit(node)
    return specs


def layout_matrix(resource):
    """Synthetic placement test, not an assertion that a real game uses these anchors."""
    from ma9_agent.viewport import capture_canvas, template_scales
    from ma9_agent.vision_nodes import projected_roi
    engine = VisionNodes(resource)
    specs = template_specs(engine.rules)
    images = {name: cv2.imdecode(np.fromfile(engine.images/name,np.uint8),cv2.IMREAD_COLOR)
              for name in {name for name,ref in specs}}
    layouts, failures = [], []
    for width,height,bars in ((1280,720,0), (1280,802,0), (1280,854,0), (1280,960,0),
                              (1600,720,0), (1680,720,0), (1680,720,200)):
        frame = np.full((height,width,3), 27, np.uint8)
        if bars:
            frame[:,:bars] = frame[:,-bars:] = 0
        frame,layout = capture_canvas(frame)
        for scale in template_scales(height):
            passed, over = 0, 0
            for (key,ref),gate in sorted(specs.items()):
                leaf = dict(recognition="TemplateMatch",template=[key],roi=ref,threshold=gate)
                x,y,w,h = projected_roi(leaf,layout)
                template = images[key]
                bh,bw = template.shape[:2]
                sample = cv2.resize(template,None,fx=scale,fy=scale,interpolation=cv2.INTER_LINEAR)
                sh,sw = sample.shape[:2]
                over += int(sw>w or sh>h)
                # Use the original centre, translated back only at a screen edge.
                sx = max(0,min(width-sw,x+w//2-sw//2))
                sy = max(0,min(height-sh,y+h//2-sh//2))
                patch = frame[sy:sy+sh,sx:sx+sw]
                original = patch.copy()
                patch[:] = sample
                result = engine._evaluate(leaf,frame,layout,None)
                patch[:] = original
                if (result.hit and result.box == (sx,sy,sw,sh)
                        and x+bw//2 <= sx+sw//2 <= x+w-bw+bw//2
                        and y+bh//2 <= sy+sh//2 <= y+h-bh+bh//2):
                    passed += 1
                else:
                    failures.append(dict(layout=len(layouts),template=key,roi=ref,match=result.box))
            layouts.append(dict(width=width,height=height,bars=bars,scale=round(scale,6),
                                checks=len(specs),old_window_too_small=over,passed=passed))
    return dict(synthetic=True,templates=len(images),regions=len(specs),layouts=layouts,
                checks=sum(row["checks"] for row in layouts),failures=failures)


def rules_hash(rules):
    data = json.dumps(rules, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
    return sha256(data.encode("utf8")).hexdigest()


def template_branches(node):
    """Independent template requirements for each branch of an unobserved rule."""
    kind = node["recognition"]
    if kind == "Or":
        for child in node["any_of"]:
            yield from template_branches(child)
    elif kind == "And":
        for children in product(*(template_branches(c) for c in node["all_of"])):
            yield sum(children, [])
    elif kind == "TemplateMatch":
        for key in node["template"]:
            yield [dict(node, template=[key])]
    else:
        raise ValueError(f"缺少 {kind} 的真实样本，不能用模板合成")


def missing_groups(engine, report):
    if (report.get("vision_sha256") != rules_hash(engine.rules) or report.get("changed") != []
            or not report.get("named_hits") or not report.get("frames")):
        raise ValueError("先用当前识别资源完成原图对照")
    groups = defaultdict(list)
    for name, node in engine.rules["nodes"].items():
        if node["recognition"] != "OCR" and not report["named_hits"].get(name):
            groups[json.dumps(node, sort_keys=True)].append(name)
    return list(groups.values())


def missing_matrix(resource, report):
    """Synthetic controls never count as live evidence or permit any operation."""
    from ma9_agent.vision_nodes import projected_roi
    from ma9_agent.viewport import layout_of_frame, template_scales
    engine = VisionNodes(resource)
    groups = missing_groups(engine, report)
    native = reference(resource) if groups else None
    layouts, failures = [], []

    @lru_cache(maxsize=256)
    def sample(key, scale):
        image = cv2.imdecode(np.fromfile(engine.images / key, np.uint8), cv2.IMREAD_COLOR)
        return cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)

    for w, h in ((1280,720), (1280,802), (1280,854), (1280,960), (1600,720)):
        frame = np.full((h,w,3), 27, np.uint8)
        layout = layout_of_frame(frame)
        for scale in template_scales(h):
            positive = removed = references = 0
            for names in groups:
                name = names[0]
                node = engine.rules["nodes"][name]
                for branch in template_branches(node):
                    frame.fill(27)
                    parts = []
                    for leaf in branch:
                        x,y,r,s = projected_roi(leaf, layout)
                        key = leaf["template"][0]
                        tile = sample(key, scale)
                        sh,sw = tile.shape[:2]
                        ox = min(w-sw, max(0, x+r//2-sw//2))
                        oy = min(h-sh, max(0, y+s//2-sh//2))
                        patch = frame[oy:oy+sh,ox:ox+sw]
                        patch[:] = tile
                        parts.append((patch, key))
                    # Check the full branch, then remove exactly one control each time.
                    for patch, key in [(None, None), *parts]:
                        if key is not None:
                            backup = patch.copy()
                            patch[:] = 27
                        actual = engine.recognize(name, frame).box
                        compare = (w,h) == (1280,720)
                        old = native(name, node, frame) if compare else None
                        references += int(compare)
                        if bool(actual) != (key is None) or (compare and bool(old) != bool(actual)):
                            failures.append(dict(layout=len(layouts), node=name, missing=key,
                                                 shared=actual, native=old))
                        elif key is None:
                            positive += 1
                        else:
                            removed += 1
                        if key is not None:
                            patch[:] = backup
            layouts.append(dict(width=w, height=h, scale=round(scale,6), positives=positive,
                                missing_control_rejections=removed, native_comparisons=references))
    return dict(synthetic=True, vision_sha256=report["vision_sha256"], unobserved=groups,
                distinct_rules=len(groups), named_nodes=sum(map(len, groups)), layouts=layouts,
                positives=sum(x["positives"] for x in layouts),
                missing_control_rejections=sum(x["missing_control_rejections"] for x in layouts),
                native_comparisons=sum(x["native_comparisons"] for x in layouts), failures=failures)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--frames", type=Path, default=ROOT / "captures")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--layout-matrix",action="store_true",help="在合成画布上验证各个比例与模板中心边界")
    mode.add_argument("--missing-from", type=Path, help="对原图报告中尚无正例的模板节点做组合与逐项遮挡测试")
    cli.add_argument("--report", type=Path, required=True)
    options = cli.parse_args()
    if options.report.exists():
        cli.error("请选择未使用的报告文件名")
    if options.missing_from:
        result = missing_matrix(ROOT/"assets/resource", json.loads(options.missing_from.read_bytes()))
    elif options.layout_matrix:
        result = layout_matrix(ROOT/"assets/resource")
    else:
        result = replay(options.frames)
    with options.report.open("x", encoding="utf8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
    print(json.dumps({k: len(v) if isinstance(v, (dict, list)) else v for k,v in result.items()}))
    if options.layout_matrix or options.missing_from:
        return int(bool(result["failures"]))
    return int(bool(result["changed"] or any(not item["stronger_same_target"] for item in result["moved"])))


if __name__ == "__main__":
    raise SystemExit(main())
