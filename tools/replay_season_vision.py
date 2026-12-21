"""Paired, input-free replay of season decisions, including the real detail re-reads."""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "tools")]

from ma9_agent import n74, season_entry, season_special
from ma9_agent.daily_events import Hub
from ma9_agent.viewport import bind_capture, capture_overlay
from ma9_agent.daily_loot import read_balances
from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort, StoragePaths
from replay_vision_ocr import engines, load_pinned_frame


def _forbid(*args, **kwargs):
    raise AssertionError("只读回放禁止执行输入动作")


def _with_capsule(image, reader, box):
    """Replay the capture-time MA9 capsule only on that image, never a derived crop."""
    if not box:
        return reader
    if len(box) != 4 or any(type(x) is not int for x in box):
        raise ValueError("胶囊边界无效")
    l, t, r, b = box
    if not (0 <= l < r <= image.shape[1] and 0 <= t < b <= 128
            and 0 < r-l <= 420 and 0 < b-t <= 48):
        raise ValueError("胶囊范围越界")
    bind_capture(image, overlay=tuple(box))

    def read(frame, roi, *, only_rec=False, model=""):
        bounds = capture_overlay(frame)
        if not bounds:
            return reader(frame, roi, only_rec=only_rec, model=model)
        x, y, w, h = roi
        if only_rec and l < x+w and r >= x and t < y+h and b >= y:
            return []
        def covered(row):
            x, y, w, h = row["box"]
            return l <= x+w//2 <= r and t <= y+h//2 <= b
        return [row for row in reader(frame, roi, only_rec=only_rec, model=model) if not covered(row)]
    return read


def _session(case, image, reader, bundle, data):
    reader = _with_capsule(image, reader, case.get("capsule"))
    port = CallableDevicePort(capture_fn=lambda: image, ocr_fn=reader, tap_fn=_forbid,
                              swipe_fn=_forbid, touch_down_fn=_forbid, touch_up_fn=_forbid,
                              touch_move_fn=_forbid, supports_multitouch=False)
    ctx = AndroidContextBridge(port, storage=StoragePaths.android(bundle, data))
    cls = {"special_event": season_special.SpecialEventSession,
           "weekend_rampage": season_special.WeekendRampageSession}[case["kind"]]
    log = data / "debug" / case["kind"] / "readonly"
    log.mkdir(parents=True, exist_ok=True)
    args = SimpleNamespace(event="hunt", mode="preview", rounds=0, evidence=False, refill=False)
    session = cls(ctx, data, log, args)
    session.base_state_dir = log.parent
    session.featured_car = session.target_car = session.expected_total = None
    session.level = case.get("stage", 1)
    session._star_samples = []
    session.settling = False
    if case.get("role") == "detail":
        # The real session has already read its hub meter before opening a car.
        session.base = Hub(session.event_code + "-" + str(session.level), case["cost"],
                           case["tickets"], None, ())
    session.read()
    if session.bundle_root != bundle or session.root != data:
        raise AssertionError("运行目录和资源目录不匹配")
    return session


def observe(case, session):
    """Do not log raw text, account balances or local directory names."""
    f, rows = session.frame, session.rows
    balance = read_balances(f, rows)
    role = case["role"]
    fields = dict(wallet=bool(balance))
    points = {}
    if role == "menu":
        hero, sidebar = {}, {}
        for kind in season_entry.KIND_SUBTITLES:
            header = season_entry.observe_hero(rows, f, session.vehicles, kind=kind)
            card = season_entry.find_sidebar_card(
                rows, session.vehicles, kind=kind, frame=f,
                read_line=lambda roi: session.reader.read(session.ctx, f, roi, only_rec=True))
            if header:
                hero[kind] = [header.car, header.cta]
                points["hero_" + kind] = header.cta_point
            if card:
                sidebar[kind], points["card_" + kind] = card
        fields.update(hero=hero, sidebar=sidebar,
                      multiplayer=season_entry.is_mp_weekend_showdown(rows, frame=f))
    elif role == "overview":
        progress = session.overview() if session.is_overview() else None
        levels = {}
        if progress is not None:
            for stage, left in n74.stage_cards(rows, frame=f).items():
                levels[str(stage)] = [
                    (bool(season_special.stage_card_padlocked(f, left))
                     if season_special.stage_gate_visible(session.layout(), left) else None),
                    season_special.required_conditions(rows, left, max_total=progress[1], frame=f),
                ]
        fields.update(progress=progress, stages=levels, featured=session.featured_car)
    elif role == "conditions":
        allowed = bool(session.condition_page())
        if allowed:
            try:
                allowed = bool(balance and session.check_page() == balance)
            except RuntimeError:
                allowed = False
        gates = {}
        goals = season_special.season_conditions(rows, f, session.directory, required_stars=gates)
        fields.update(allowed=allowed, goals=goals, gates=gates)
        if case.get("static_strip"):
            session.long_strip_reset = False
            fields["strip"] = list(session.scan().items()) if allowed else []
            fields["strip"] = [[label, count] for label, count in fields["strip"]]
    elif role == "detail":
        session.base = Hub(session.event_code + "-" + str(session.level), case["cost"],
                           case["tickets"], balance, ())
        ready = session.observe_detail(case["car"]) if balance else None
        fields["detail"] = None if ready is None else [
            ready.car, ready.rating, ready.fuel, ready.capacity, ready.tickets,
            *session._last_detail_meta,
        ]
    else:
        raise ValueError("未知样本类型")
    if hasattr(session, "state") and not session.state.is_relative_to(session.base_state_dir):
        raise AssertionError("断点路径越界")
    return fields, points


def replay(cases, backends):
    if (not cases or len(set(c["sha256"] for c in cases)) != len(cases)
            or set(backends) != {"desktop", "android"}):
        raise ValueError("需要非空、无重复样本和双端识别器")
    records, errors, max_delta = [], [], 0
    for i, case in enumerate(cases):
        image, _ = load_pinned_frame(case)
        pair = {}
        for name, (bundle, reader) in backends.items():
            with TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
                s = _session(case, image.copy(), reader, bundle.resolve(), Path(tmp).resolve())
                fields, points = observe(case, s)
            if not case.get("expected") or fields.keys() != case["expected"].keys():
                raise ValueError(f"第 {i} 张缺少完整的独立期望值")
            for k, expected in case["expected"].items():
                if fields[k] != expected:
                    errors.append([i, name, k])
            pair[name] = dict(fields=fields, points=points)
        a, b = (pair[name]["points"] for name in ("desktop", "android"))
        if a.keys() != b.keys():
            errors.append([i, "both", "points"])
        for key in a.keys() & b.keys():
            shift = max(abs(u-v) for u,v in zip(a[key], b[key]))
            max_delta = max(shift, max_delta)
            if shift > 3:
                errors.append([i, "both", key])
        records.append(dict(index=i, role=case["role"], **pair))
    return dict(frames=len(cases), errors=errors, max_point_delta=max_delta, records=records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("--portable", type=Path, required=True)
    parser.add_argument("--mobile", type=Path, default=ROOT / "android/app/src/main/assets/ma9_bundle")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    desktop, android = engines(args.portable.resolve() / "resource", args.mobile.resolve() / "ocr")
    cases = json.loads(args.fixtures.read_bytes())
    report = replay(cases, dict(desktop=(args.portable, desktop), android=(args.mobile, android)))
    with args.report.open("x", encoding="utf8") as dst:
        json.dump(report, dst, ensure_ascii=False, indent=2)
    print(json.dumps({k:v for k,v in report.items() if k != "records"}, ensure_ascii=False))
    return int(bool(report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
