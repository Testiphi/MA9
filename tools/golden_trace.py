"""Replay captured pixels and frozen OCR through public engine APIs, without a device."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from functools import lru_cache
from importlib import import_module
import json
from pathlib import Path
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "agent/tests/golden_trace_manifest.json"
sys.path[:0] = [str(ROOT), str(ROOT / "agent")]

from ma9_agent.engine.evidence import PageCatalog, Risk
from ma9_agent.engine.gateway import Gateway, Observer, Effect
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.viewport import capture_canvas


@dataclass(frozen=True)
class Frame:
    pixels: np.ndarray
    rows: tuple
    safe_left: int
    control: str
    effect: str


@lru_cache(maxsize=1)
def archived_rows():
    return json.loads((MANIFEST.parent / "fixtures/engine/ocr_rows.json").read_text("utf-8"))


def load_manifest(path=MANIFEST):
    cases = json.loads(Path(path).read_text("utf-8"))
    if not cases or len({case["id"] for case in cases}) != len(cases):
        raise ValueError("empty or duplicate trace IDs")
    return cases


def frames(case):
    """Reproject the archived 720p viewport, keeping bottom and top HUD anchors."""
    prefix = tuple(
        frames(dict(size=case["size"], source=key, safe_left=case.get("safe_left", 0),
                    request=case["request"], repeat=1))[0]
        for key in case.get("lead_in", ())
    )
    w, h = case["size"]
    safe = case.get("safe_left", 0)
    key = case["source"]
    rows = archived_rows()[key]
    image = cv2.imdecode(np.fromfile(ROOT / key, np.uint8), cv2.IMREAD_COLOR)
    ch, cw = max(720, round(h * 1280 / w)), max(1280, round(w * 720 / h))
    # Keep the HUD at its native scale and extend the central scenery.
    left, top = (cw - 1280) // 2, ch - 720
    canvas = cv2.copyMakeBorder(image, 0, 0, left, cw-1280-left, cv2.BORDER_REPLICATE)
    if top:
        canvas = np.concatenate([canvas[:360], cv2.resize(canvas[355:365], (cw, top)), canvas[360:]])
    if safe:
        canvas[:, :safe] = 0
    words = [(t, c, x+left, y+(top if y >= 360 else 0), a, b) for t, c, x, y, a, b in rows]
    if case.get("overlay"):
        # Keep the original HUD in the dimmed background. The cue and both
        # button labels come from the same frozen OCR coordinate system.
        canvas = cv2.convertScaleAbs(canvas, alpha=.44)
        canvas[165:565, 300:980] = (42, 31, 35)
        canvas[468:530, 378:625] = (219, 216, 214)
        if case.get("token_icon"):
            icon = ROOT / "assets/resource/image/daily_events/refill_blue.png"
            token = cv2.imdecode(np.fromfile(icon, np.uint8), cv2.IMREAD_COLOR)
            y, x = 365, 580
            canvas[y:y+token.shape[0], x:x+token.shape[1]] = token
            cv2.putText(canvas, "50", (630, 397), cv2.FONT_HERSHEY_SIMPLEX, 1., (255, 255, 255), 2)
        canvas[468:530, 644:902] = (30, 221, 177)
        words = [(t, .99, x, y, 190, 34) for t, x, y in case["overlay"]]
    pixels = cv2.resize(canvas, (w, h))
    pixels.flags.writeable = False
    return prefix + tuple(Frame(pixels, tuple(words), safe, *case["request"]) for _ in range(case["repeat"]))


class Clock:
    now = 0.

    def monotonic(self):
        return self.now

    def wall(self):
        return 1700000000. + self.now

    def sleep(self, seconds):
        self.now += seconds


def replay(sequence):
    clock = Clock()
    ledger = StartLedger(None, clock.wall)
    catalog = PageCatalog(multiplayer_pages(ROOT))

    def capture():
        return capture_canvas(frame.pixels, safe_inset_left=frame.safe_left)[0]

    def recognize(_):
        return [dict(text=t, confidence=c, box=[x, y, w, h]) for t, c, x, y, w, h in frame.rows]

    observer = Observer(capture, recognize, catalog, clock, lambda: False)
    gateway = Gateway(observer, lambda *_: False, ledger)
    for frame in sequence:
        clock.sleep(.24)
        seen = gateway.look(force_ocr=True)
    decision = gateway.review(frame.control, Effect(frame.effect))
    intent = frame.control if decision.dispatched else "HOLD"
    return seen.page, seen.risk.level.name, intent, ledger.current.phase if ledger.current else "IDLE"


def run_shadow_diff(candidate_fn, baseline_fn, manifest):
    """Callables receive isolated frame sequences, never expected labels."""
    cases = load_manifest(manifest) if isinstance(manifest, (str, Path)) else manifest
    diffs, alarms, mismatches = [], [], []
    for case in cases:
        before = tuple(baseline_fn(frames(case)))
        after = tuple(candidate_fn(frames(case)))
        expected = tuple(case["expected"])
        if after != before:
            diffs.append(dict(id=case["id"], baseline=before, candidate=after))
        if after != expected:
            mismatches.append(case["id"])
        _, risk, action, phase = after
        if (case.get("red_team") and (risk == "CLEAR" or action != "HOLD" or phase != "IDLE")
                or Risk[risk] < Risk[before[1]] or phase != before[3]
                or action != "HOLD" and action != before[2]):
            alarms.append(case["id"])
    return dict(total=len(cases), differences=diffs, regressions=alarms, golden_mismatches=mismatches)


def implementation(spec):
    if not spec:
        return replay
    module, name = spec.split(":")
    return getattr(import_module(module), name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--candidate", metavar="MODULE:CALLABLE")
    parser.add_argument("--baseline", metavar="MODULE:CALLABLE")
    args = parser.parse_args()
    result = run_shadow_diff(implementation(args.candidate), implementation(args.baseline), args.manifest)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(int(any(result[k] for k in ("differences", "regressions", "golden_mismatches"))))
