"""Replay fixed, labelled navigation frames through both OCR engines. No input adapter."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "tools")]

from ma9_agent.common_popups import classify_common_popup, PopupActionKind
from ma9_agent.free_rewards import FreeRewardsSession
from ma9_agent.nav_index import identify_screen
from ma9_agent.reward_controls import free_pack, mission_claim, random_toss, reward_control
from ma9_agent.viewport import full_frame_roi
from replay_vision_ocr import engines, load_pinned_frame


def inspect_frame(frame, reader):
    rows = reader(frame, full_frame_roi(frame))
    obs = identify_screen(frame, rows, root=ROOT, read_line=lambda roi: reader(frame, roi, only_rec=True))
    data = obs.discovered
    tab = data.get("active_tab")
    free = free_pack(frame, rows, obs, tab, FreeRewardsSession.DEFAULT_SHOP_TABS)
    claim = mission_claim(frame, rows, obs)
    toss = random_toss(frame, rows, obs)
    # This is a hypothetical in-session preview. Handoff cannot open a pack.
    reward = reward_control(frame, rows, obs, allow_pack=True)
    points = {target.kind: target.point for target in (free, claim, toss, reward) if target is not None}
    det = classify_common_popup(rows, frame=frame)
    popup = None
    if det and det.target and det.action in (PopupActionKind.CLICK_TARGET, PopupActionKind.CLICK_CLOSE_X):
        popup = det.reason
        points["popup"] = det.target
    protected = obs.node_id.startswith("race.") or obs.node_id in {
        "unknown", "modal.account_conflict", "modal.season_welcome",
    }
    navigation_leak = protected and bool(
        obs.has_home_icon or obs.has_back_arrow or obs.has_top_bar or obs.modal_close_x or obs.anchors
    )
    # Do not export raw OCR strings from player profiles or private overlays.
    fields = dict(node=obs.node_id, tab=tab if tab in FreeRewardsSession.DEFAULT_SHOP_TABS else None,
                  free_buttons=len(data.get("free_buttons", ())), free=bool(free), claim=bool(claim),
                  toss=bool(toss), random_coins=data.get("random_coins") if toss else None,
                  reward=reward.kind if reward else None, popup=popup, navigation_leak=navigation_leak)
    return fields, points


def replay(cases, readers):
    if not cases or len({c["sha256"] for c in cases}) != len(cases) or len(readers) != 2:
        raise ValueError("样本不能为空或重复，必须同时使用两端引擎")
    records, differences, movement = [], [], []
    by_host = {}
    for name in ("desktop", "android"):
        by_host[name] = dict(pages=0, labels=0, unknown=0, misses=[], targets=Counter())
    for idx, case in enumerate(cases):
        frame, _ = load_pinned_frame(case)
        expected = case["expected"]
        if not expected.get("node"):
            raise ValueError("样本缺少页面标注")
        pair = {}
        for (name, counts), reader in zip(by_host.items(), readers):
            fields, points = inspect_frame(frame, reader)
            counts["pages"] += fields["node"] == expected["node"]
            counts["unknown"] += fields["node"] == "unknown"
            counts["targets"].update(points.keys())
            wrong = [k for k, v in expected.items() if fields[k] != v]
            counts["labels"] += len(expected)-len(wrong)
            # An unlabelled business action is also a failure on a negative page.
            for field in ("claim", "toss", "free", "reward"):
                if fields[field] and field not in expected:
                    wrong.append(field)
            if fields["navigation_leak"]:
                wrong.append("navigation_leak")
            # A raw colour candidate must never leak an unrelated dismiss action.
            if fields["popup"] and "popup" not in expected and case.get("check_popups"):
                wrong.append("popup")
            if expected["node"] == "unknown" and points:
                wrong.append("transition")
            if wrong:
                counts["misses"].append(dict(index=idx, fields=wrong))
            pair[name] = dict(fields=fields, points=points)
        a, b = pair.values()
        changed = sorted(k for k, v in a["fields"].items() if b["fields"][k] != v)
        for key, pt in a["points"].items():
            other = b["points"].get(key)
            if other is None:
                continue
            shift = max(abs(i-j) for i, j in zip(pt, other))
            if shift:
                movement.append(dict(index=idx, control=key, pixels=shift))
            if shift > 6:
                changed.append(key + "_point")
        if changed:
            differences.append(dict(index=idx, fields=changed))
        records.append(dict(index=idx, **pair))
    return dict(frames=len(cases), labels=sum(len(c["expected"]) for c in cases),
                hosts=by_host, differences=differences, movement=movement, records=records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("--portable", type=Path, required=True)
    parser.add_argument("--mobile", type=Path, default=ROOT / "android/app/src/main/assets/ma9_bundle")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("报告已存在，请使用新文件名")
    cases = json.loads(args.fixtures.read_bytes())
    readers = engines((args.portable / "resource").resolve(), args.mobile / "ocr")
    result = replay(cases, readers)
    with args.report.open("x", encoding="utf8") as fd:
        json.dump(result, fd, ensure_ascii=False, indent=2)
    print(json.dumps(dict(frames=result["frames"], differences=len(result["differences"]),
                          pages={key: group["pages"] for key, group in result["hosts"].items()},
                          misses={key: len(group["misses"]) for key, group in result["hosts"].items()})))
    return int(bool(result["differences"]) or any(group["misses"] for group in result["hosts"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
