"""Compile the recognition fields of MA9's MFA pipelines, without any actions.

This module deliberately uses only the standard library. Both packagers can
run it before the embedded Python interpreter or the native SDK is staged.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

# All generated multiplayer rounds use the same guard. Package it once.
SERVER_GUARD = {"recognition": "And", "box_index": 0, "all_of": [
        {"recognition": "TemplateMatch", "template": "navigation/loop/server_close.png", "roi": [1060, 210, 65, 70], "threshold": 0.9},
        {"recognition": "TemplateMatch", "template": "navigation/loop/server_title.png", "roi": [180, 215, 185, 65], "threshold": 0.9}]}
SCHEMA = 1
FILENAME = "vision_rules.json"
# Any new recognition field needs a matching implementation before release.
_CONTROL = frozenset(("action", "custom_action", "target", "max_hit", "next",
                      "timeout", "begin", "end", "duration", "rate_limit",
                      "repeat", "repeat_delay", "pre_delay", "post_delay"))
_FIELDS = {
    "And": ("all_of", "box_index"),
    "Or": ("any_of",),
    "OCR": ("roi", "expected", "only_rec", "threshold"),
    "ColorMatch": ("roi", "method", "lower", "upper", "count"),
    "TemplateMatch": ("roi", "template", "threshold"),
}


def _visual(node, images):
    kind = node["recognition"]
    if kind not in _FIELDS:
        raise ValueError(f"unsupported visual node {kind}")
    unexpected = node.keys() - _CONTROL - {"recognition", *_FIELDS[kind]}
    if unexpected:
        raise ValueError(f"unsupported {kind} attributes {sorted(unexpected)}")
    result = {"recognition": kind}
    for field in _FIELDS[kind]:
        if field in node:
            result[field] = node[field]
    if kind in ("And", "Or"):
        children = "all_of" if kind == "And" else "any_of"
        result[children] = [_visual(child, images) for child in node[children]]
        if not 0 <= node.get("box_index", 0) < len(result[children]):
            raise ValueError(f"invalid {kind} group")
        return result
    roi = node.get("roi", (0, 0, 1280, 720))
    x, y, w, h = roi
    if min(x, y) < 0 or min(w, h) <= 0 or x+w > 1280 or y+h > 720:
        raise ValueError(f"invalid reference region {roi}")
    if kind == "TemplateMatch":
        names = node["template"]
        if isinstance(names, str):
            names = [names]
        if not names or not 0 < node["threshold"] <= 1:
            raise ValueError("invalid template or threshold")
        for name in names:
            if (not isinstance(name, str) or not name or "\\" in name or ":" in name
                    or name.startswith("/") or any(s in ("", ".", "..") for s in name.split("/"))):
                raise ValueError("invalid template path")
            images.add(name)
        result["template"] = names
    if kind == "ColorMatch" and (node["method"] != 4 or not 0 < node["count"] <= w*h):
        raise ValueError("unsupported color match")
    return result


def compile_rules(resource):
    resource = Path(resource)
    nodes, images = {}, set()
    for path in sorted((resource / "pipeline").rglob("*.json")):
        for name, node in json.loads(path.read_text("utf-8-sig")).items():
            kind = node.get("recognition")
            if kind in (None, "DirectHit") or (path.name == "my_task.json" and kind == "Custom"):
                continue  # routing and the SDK sample are never visual proof
            if name in nodes:
                raise ValueError(f"duplicate recognition {name}")
            try:
                nodes[name] = _visual(node, images)
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"{path.name} / {name}: {exc}") from exc
    if "服务器错误关闭" in nodes:
        raise ValueError("duplicate dynamic server guard")
    nodes["服务器错误关闭"] = _visual(SERVER_GUARD, images)
    if not images or len(nodes) == 1:
        raise ValueError("empty visual resource set")
    # Fail the build if a template was moved, including on case-insensitive hosts.
    image_dir = resource / "image"
    available = {p.relative_to(image_dir).as_posix() for p in image_dir.rglob("*") if p.is_file()}
    if images - available:
        raise FileNotFoundError(f"missing templates {sorted(images - available)}")
    return {"schema": SCHEMA, "nodes": nodes,
            "images": {key: hashlib.sha256((image_dir / key).read_bytes()).hexdigest()
                       for key in sorted(images)}}


def stage_rules(resource, destination):
    compiled = compile_rules(resource)
    content = (json.dumps(compiled, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
               + "\n").encode("utf8")
    path = Path(destination) / FILENAME
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(content)
    return {"nodes": len(compiled["nodes"]), "templates": len(compiled["images"]),
            "bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
