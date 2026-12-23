"""Maintain the reference pictures the garage reader compares card names with.

    python tools/garage_labels.py check
    python tools/garage_labels.py export OUT_DIR
    python tools/garage_labels.py add --frame F.png --card 47 441 399 199 --id car_... \\
        --brand "FORMULA E" --model "GEN 3 EVO" --brand-box 327 553 50 11 --line 328 575 94 9 \\
        --cue gen --part EVO 27 70
    python tools/garage_labels.py compare --base origin/main --frames DIR --ocr rows.json

``add`` turns one reviewed 1280x720 garage frame into a new row, so a car whose
print OCR cannot read needs no new code. ``compare`` runs the garage reader of
another revision and the current one over the same frames and prints every field
that differs. Nothing here talks to a device.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import pprint
import subprocess
import sys
import textwrap

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "agent") not in sys.path:
    sys.path.insert(0, str(ROOT / "agent"))

import cv2
import numpy as np

DATA_DIR = ROOT / "agent/ma9_agent"
DATA = DATA_DIR / "garage_label_data.py"
SHARD_PREFIX = "garage_label_data_p"
MAX_MODULE_LINES = 550
_HEAD = '''"""Garage label pictures and the rows that use them.

Written by ``tools/garage_labels.py``; change it with that tool, not by hand.
``PICTURES`` holds PNG bytes with the digest of their BGR pixels, merged from
``garage_label_data_p*.py`` shards so every module stays under the file-size
guard. Every row of ``WHOLE_LABELS`` is one car recognised by its complete
printed name:

``cue``/``cue_slips``       how the last model line has to begin, and how many letters may differ
``brand_slips``             letters of the brand OCR may have wrong
``brand_confidence``        lowest OCR confidence for the brand line
``small_text``              words the raw reading must (not) contain before tiny print may be compared blurred
``views``                   the same label as seen in reviewed frames; ``parts`` must match one by one
"""
'''
_SHARD_HEAD = '''"""Garage label picture shard {index}.

Written by ``tools/garage_labels.py``; change it with that tool, not by hand.
Imported and merged by ``garage_label_data.py``.
"""
'''


def store(pixels, source) -> dict:
    ok, png = cv2.imencode(".png", pixels, [cv2.IMWRITE_PNG_COMPRESSION, 9])
    if not ok:
        raise ValueError("picture cannot be encoded")
    return {"shape": list(pixels.shape), "sha256": hashlib.sha256(pixels.tobytes()).hexdigest(),
            "source": dict(source), "png": base64.b64encode(png.tobytes()).decode("ascii")}


def _render_picture_entry(name: str, entry: dict) -> list[str]:
    source = pprint.pformat(entry["source"], width=108, sort_dicts=False)
    out = [
        f"    {name!r}: {{",
        f"        'shape': {entry['shape']!r},",
        f"        'sha256': {entry['sha256']!r},",
        "        'source': " + textwrap.indent(source, " " * 18).lstrip() + ",",
        "        'png': (",
    ]
    out += [f"            {entry['png'][i:i + 96]!r}" for i in range(0, len(entry["png"]), 96)]
    out += ["        ),", "    },"]
    return out


def _render_shard(index: int, entries: list[tuple[str, dict]]) -> str:
    out = [_SHARD_HEAD.format(index=index), "PICTURES = {"]
    for name, entry in entries:
        out += _render_picture_entry(name, entry)
    out += ["}", ""]
    return "\n".join(out)


def render_modules(pictures, rows, *, max_lines: int = MAX_MODULE_LINES) -> dict[str, str]:
    """Render ``garage_label_data.py`` and its ``garage_label_data_p*.py`` shards."""
    shards: list[list[tuple[str, dict]]] = []
    current: list[tuple[str, dict]] = []
    for name in sorted(pictures):
        item = (name, pictures[name])
        candidate = [*current, item]
        if current and len(_render_shard(len(shards) + 1, candidate).splitlines()) > max_lines:
            shards.append(current)
            current = [item]
        else:
            current = candidate
        if len(_render_shard(len(shards) + 1, current).splitlines()) > max_lines:
            raise ValueError(f"{name}: single picture entry exceeds {max_lines} lines")
    if current:
        shards.append(current)

    modules: dict[str, str] = {}
    imports: list[str] = []
    merges: list[str] = []
    for index, entries in enumerate(shards, start=1):
        stem = f"{SHARD_PREFIX}{index}"
        modules[f"{stem}.py"] = _render_shard(index, entries)
        imports.append(f"from .{stem} import PICTURES as _PICTURES_P{index}")
        merges.append(f"    **_PICTURES_P{index},")

    out = [_HEAD]
    if imports:
        out += imports + ["", "PICTURES = {", *merges, "}"]
    else:
        out += ["PICTURES = {}"]
    out += ["", "WHOLE_LABELS = " + pprint.pformat(rows, width=118, sort_dicts=False), ""]
    index_text = "\n".join(out)
    if len(index_text.splitlines()) > max_lines:
        raise ValueError(f"{DATA.name}: exceeds {max_lines} lines")
    modules[DATA.name] = index_text
    return modules


def write_modules(pictures, rows, *, directory: Path = DATA_DIR, max_lines: int = MAX_MODULE_LINES) -> dict[str, str]:
    modules = render_modules(pictures, rows, max_lines=max_lines)
    expected = set(modules)
    for stale in sorted(directory.glob(f"{SHARD_PREFIX}*.py")):
        if stale.name not in expected:
            stale.unlink()
    for filename, text in modules.items():
        (directory / filename).write_text(text, encoding="utf-8", newline="\n")
    return modules


def layout_problems(pictures, rows, *, directory: Path = DATA_DIR, max_lines: int = MAX_MODULE_LINES) -> list[str]:
    """Verify the on-disk shard modules match rendered output and stay under the line cap."""
    try:
        expected = render_modules(pictures, rows, max_lines=max_lines)
    except ValueError as error:
        return [str(error)]
    found: list[str] = []
    existing = {p.name for p in directory.glob(f"{SHARD_PREFIX}*.py")}
    if (directory / DATA.name).is_file():
        existing.add(DATA.name)
    for extra in sorted(existing - set(expected)):
        found.append(f"{extra}: unexpected stale shard module")
    for filename, text in sorted(expected.items()):
        path = directory / filename
        if not path.is_file():
            found.append(f"{filename}: missing generated module")
            continue
        actual = path.read_text("utf-8")
        line_count = len(actual.splitlines())
        if line_count > max_lines:
            found.append(f"{filename}: {line_count} lines > limit {max_lines}")
        if actual != text:
            found.append(f"{filename}: out of sync with tools/garage_labels.py")
    return found


def tables():
    from ma9_agent import garage_label_data as data
    return data.PICTURES, data.WHOLE_LABELS


def read_image(path):
    image = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"cannot read image: {path}")
    return image


def catalog():
    return json.loads((ROOT / "data/generated/vehicle_catalog.json").read_text("utf-8-sig"))["vehicles"]


def problems(pictures, rows, cars) -> list[str]:
    """Everything that would make a stored label unusable or ambiguous."""
    from ma9_agent import garage_labels, global_garage_screen as screen
    found, used = [], set()
    for name, entry in pictures.items():
        try:
            garage_labels.decode(entry)
        except ValueError as error:
            found.append(f"{name}: {error}")
    if found:
        return found
    for row in rows:
        car = [item for item in cars if item["id"] == row["id"]]
        if len(car) != 1 or car[0]["title"] != row["title"] or car[0]["class"] != row["grade"]:
            found.append(f"{row['id']}: title or grade is not the catalog's")
        if screen._key(row["title"]) != screen._key(row["brand"] + row["model"]):
            found.append(f"{row['id']}: brand and model do not make up the title")
        for view in row["views"]:
            used.update(view["pictures"].values())
            shape = pictures[view["pictures"]["core"]]["shape"]
            if pictures[view["pictures"]["outer"]]["shape"][:2] != [shape[0] + 4, shape[1] + 4]:
                found.append(f"{row['id']}: outer picture is not the label with a two pixel margin")
            if any(not 0 <= a < b <= shape[1] for a, b in view["parts"].values()):
                found.append(f"{row['id']}: a part lies outside the label")
            if len(view["row_offsets"]) != row["name_rows"] - 1:
                found.append(f"{row['id']}: one offset per model line is required")
    bound = [garage_labels.bind(row, pictures) for row in rows]
    for one in bound:
        for other in bound:
            if one["id"] == other["id"]:
                continue
            for a in one["views"]:
                for b in other["views"]:
                    if all(m >= n for m, n in zip(a["outer_pixels"].shape, b["core_pixels"].shape)):
                        score, _ = garage_labels.find(a["outer_pixels"], b["core_pixels"])
                        if score >= .9:
                            found.append(f"{one['id']} looks like {other['id']}: {score:.3f}")
    return found


def new_row(frame, *, card, car, brand, model, brand_box, lines, cue, parts=(), cue_slips=0, brand_slips=0,
            brand_picture=False, reference=None, name=None):
    """Build a row from one reviewed frame, or refuse it."""
    from ma9_agent import global_garage_screen as screen
    frame = screen.normalize(frame)
    x0, y0 = min(b[0] for b in lines), min(b[1] for b in lines)
    x1, y1 = max(b[0] + b[2] for b in lines), max(b[1] + b[3] for b in lines)
    left, top, right, bottom = screen._field_roi(card, "name")
    if not (left <= x0 - 2 and top <= y0 - 2 and x1 + 2 <= right and y1 + 2 <= bottom):
        raise ValueError("the label and its margin must lie inside the card's name field")
    stem = name or "_".join(screen._key(word) for word in car["title"].split()[-3:])
    source = dict(reference or {}, card=list(card))
    crops = {"core": (x0, y0, x1, y1), "outer": (x0 - 2, y0 - 2, x1 + 2, y1 + 2)}
    if brand_picture:
        crops["brand"] = (brand_box[0], brand_box[1], brand_box[0] + brand_box[2], brand_box[1] + brand_box[3])
    pictures = {f"{stem}_{part}": store(frame[b:d, a:c], {"view_of": car["id"]})
                for part, (a, b, c, d) in crops.items()}
    view = dict(source=source, reference_roi=[x0, y0, x1, y1],
                row_offsets=[[b[0] - x0, b[1] - y0, b[2], b[3]] for b in lines],
                parts={key: [a, b] for key, a, b in parts},
                pictures={part: f"{stem}_{part}" for part in crops})
    row = dict(id=car["id"], title=car["title"], grade=car["class"], brand=brand, model=model,
               name_rows=1 + len(lines), cue=cue, cue_slips=cue_slips, brand_slips=brand_slips,
               brand_confidence=.9, small_text=None, views=[view])
    return row, pictures


def proves(frame, row, pictures, cars):
    """The production matcher has to accept the new row on its own frame."""
    from unittest.mock import patch
    from ma9_agent import garage_labels, global_garage_screen as screen
    view = row["views"][0]
    x, y = view["reference_roi"][:2]
    texts = row["model"].split()
    if row["name_rows"] > 2:  # the last line has to start with the cue
        cut = next((i for i, word in enumerate(texts) if screen._key(word).startswith(row["cue"][:3])), 1)
        texts = [" ".join(texts[:cut]), " ".join(texts[cut:])]
    else:
        texts = [" ".join(texts)]
    words = [dict(text=t, confidence=.95, box=[x + a, y + b, w, h])
             for t, (a, b, w, h) in zip(texts, view["row_offsets"])]
    brand = dict(text=row["brand"], confidence=.95, box=list(row["brand_box"]))
    with patch.object(screen, "_WHOLE_LABELS", (garage_labels.bind(row, pictures),)):
        return screen._remaining_complete_label_image_identity(
            screen.normalize(frame), [brand, *words], view["source"]["card"], cars,
            dict(value=row["grade"], source="ocr_badge", confidence=.95))


def reader(revision, name="_compared_garage_screen"):
    """The garage reader of another revision, running on today's helpers."""
    code = subprocess.run(["git", "-C", str(ROOT), "show", f"{revision}:agent/ma9_agent/global_garage_screen.py"],
                          check=True, capture_output=True).stdout
    spec = importlib.util.spec_from_loader("ma9_agent." + name, loader=None)
    module = importlib.util.module_from_spec(spec)
    module.__package__ = "ma9_agent"
    module.__file__ = f"{revision}:global_garage_screen.py"
    sys.modules[spec.name] = module
    exec(compile(code, module.__file__, "exec"), module.__dict__)
    return module


FLAGS = dict(enable_pixel_badge_c=True, enable_pixel_badge_bas=True, enable_badge_r_refutation=True,
             enable_short_model_identity=True, enable_image_brand_identity=True, enable_model_image_identity=True)


def differences(a, b, where="") -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        return [line for key in sorted(set(a) | set(b), key=str)
                for line in (differences(a[key], b[key], f"{where}.{key}") if key in a and key in b
                             else [f"{where}.{key}: only in {'base' if key in a else 'current'}"])]
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) == len(b):
        return [line for i, pair in enumerate(zip(a, b)) for line in differences(*pair, f"{where}[{i}]")]
    return [] if type(a) is type(b) and a == b else [f"{where}: {a!r} -> {b!r}"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check")
    export = commands.add_parser("export")
    export.add_argument("folder", type=Path)
    add = commands.add_parser("add")
    add.add_argument("--frame", type=Path, required=True)
    add.add_argument("--card", type=int, nargs=4, required=True)
    for option in ("--id", "--brand", "--model", "--cue"):
        add.add_argument(option, required=True)
    add.add_argument("--brand-box", type=int, nargs=4, required=True)
    add.add_argument("--line", type=int, nargs=4, action="append", required=True, help="one per printed model line")
    add.add_argument("--part", nargs=3, action="append", default=[], metavar=("NAME", "X0", "X1"),
                     help="columns of the label that must also match alone, such as an edition")
    add.add_argument("--brand-picture", action="store_true")
    add.add_argument("--write", action="store_true", help="save; without it the row is only checked")
    compare = commands.add_parser("compare")
    compare.add_argument("--base", required=True)
    compare.add_argument("--frames", type=Path, required=True)
    compare.add_argument("--ocr", type=Path, required=True, help='{"frame.png": [{"text","confidence","box"}]}')
    args = parser.parse_args(argv)
    pictures, rows = tables()
    if args.command == "check":
        found = problems(pictures, rows, catalog()) + layout_problems(pictures, rows)
        print("\n".join(found) or f"{len(pictures)} pictures, {len(rows)} whole labels: ok")
        return bool(found)
    if args.command == "export":
        args.folder.mkdir(parents=True, exist_ok=True)
        for name, entry in pictures.items():
            (args.folder / f"{name}.png").write_bytes(base64.b64decode(entry["png"]))
        print(f"{len(pictures)} pictures -> {args.folder}")
        return 0
    if args.command == "add":
        cars, frame = catalog(), read_image(args.frame)
        car = next((item for item in cars if item["id"] == args.id), None)
        if car is None:
            parser.error("unknown car id")
        row, added = new_row(
            frame, card=args.card, car=car, brand=args.brand, model=args.model, brand_box=args.brand_box,
            lines=args.line, cue=args.cue, parts=[(n, int(a), int(b)) for n, a, b in args.part],
            brand_picture=args.brand_picture,
            reference=dict(image=args.frame.name, png_sha256=hashlib.sha256(args.frame.read_bytes()).hexdigest()))
        if set(added) & set(pictures) or any(item["id"] == row["id"] for item in rows):
            parser.error("this car already has a label")
        identity, evidence = proves(frame, dict(row, brand_box=args.brand_box), added, cars)
        found = problems({**pictures, **added}, [*rows, row], cars)
        if identity is None or found:
            print(json.dumps(evidence, ensure_ascii=False, indent=1, default=str))
            print("\n".join(found) or "the reader does not accept this label on its own frame")
            return 1
        if args.write:
            write_modules({**pictures, **added}, [*rows, row])
        print(f"{car['title']}: {'saved' if args.write else 'ok, add --write to save'}")
        return 0
    from ma9_agent import global_garage_screen as current
    base, cars = reader(args.base), catalog()
    observations = json.loads(args.ocr.read_text("utf-8-sig"))
    changed = cards = 0
    for name, words in observations.items():
        frame = read_image(args.frames / name)
        pages = [module.read_page(frame, words, cars, **FLAGS) for module in (base, current)]
        cards += len(pages[1]["cards"])
        for line in differences(*pages):
            changed += 1
            print(f"{name}{line}")
    print(f"{len(observations)} frames, {cards} cards, {changed} differences")
    return bool(changed)


if __name__ == "__main__":
    raise SystemExit(main())
