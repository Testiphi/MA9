"""Offline route round trips and the in-race-only input boundary."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.append(str(Path(__file__).resolve().parents[2] / "android/app/src/main/python"))
sys.path.append(str(Path(__file__).resolve().parents[2] / "tools"))

import ma9_companion as companion
import route_share as cli
from ma9_agent import route_direct_test as direct
from ma9_agent.engine import route_share as rs
from ma9_agent.engine.loot_routes import weekly_routes, route_for_car
from ma9_agent.loot_replay import DEFAULT_LOOT_WEEK, load_loot_rules, strategy_label, track_resources
from ma9_agent.race_strategy_schema import RaceStrategyCatalog, validate_strategy_bundle_v2
from realign_strategies_v2 import realign_track
from test_td_hud_reader import _render_progress_frame


ROOT = Path(__file__).resolve().parents[2]
KEY = "高地穿梭/高原峡谷"


def code_for(*points):
    doc = dict(city="高地穿梭", track="高原峡谷", event_id=23, status="scouted",
               nitro_policy=dict(auto_sw=False, auto_perfect_blue=False), actions=list(points))
    return rs.encode_share_code(rs.build_strategy_share_payload(doc, title="测试路线"))


def manage(tmp, op, **fields):
    return json.loads(companion.manage(tmp / "bundle", tmp, op, json.dumps(fields)))


def test_editor_round_trip_and_cleanup(tmp_path):
    code = code_for(dict(progress_gte=18, action="hold_drift", id="turn", until_progress_gte=23,
                         max_duration_ms=550, exit_nitro="blue", not_after=20))
    info = manage(tmp_path, "inspect_actions", code=code)
    assert info["ok"] and info["track_key"] == KEY and info["track"] == "高原峡谷"
    assert info["actions"] == [dict(index=0, action="hold_drift", duration_ms=550, progress=18., lane=None)]
    assert set(info["valid_actions"]) == rs.VALID_STRATEGY_V2_ACTIONS
    assert not (tmp_path / rs.ROUTE_SHARE_STATE_REL).exists()
    manage(tmp_path, "import", code=code)
    assert manage(tmp_path, "inspect_actions", track_key=KEY) == info
    bad = [None, [], {}, dict(action="tap", progress=5), dict(action="click", progress=0),
           dict(action=[], progress=10), dict(action="tap", progress=1, target=[-1, 5])]
    bad.extend(dict(action="nitro_sw", progress=p) for p in (-1, 101, "3", True, float("nan"), float("inf")))
    good = [dict(info["actions"][0], progress=33.8, duration_ms=9000),
            dict(action="swipe_right", progress=4, duration_ms=-12), dict(action="nitro_cut", progress=4)]
    saved = manage(tmp_path, "save_actions", track_key=KEY, actions=bad+good)
    assert saved["ok"] and saved["cleaned_dropped"] == len(bad) and saved["step_count"] == 3
    assert saved["code"].startswith("MA9R1:") and saved["code"] != code
    decoded = rs.decode_share_code(saved["code"])
    assert decoded.payload["meta"]["title"] == "测试路线"
    actions = decoded.payload["strategy"]["actions"]
    assert [p["progress_gte"] for p in actions] == [4, 4, 34]
    assert actions[0]["max_duration_ms"] == 100 and actions[0]["action"] == "swipe_right"
    assert actions[2] == dict(action="hold_drift", progress_gte=34, until_progress_gte=39,
                              max_duration_ms=8000, not_after=36, exit_nitro="blue", id="turn")
    assert rs.export_route_override(tmp_path, KEY) == saved["code"]
    before = (tmp_path / rs.ROUTE_SHARE_STATE_REL).read_bytes()
    for fields in [dict(actions=bad), dict(actions=[]), dict(actions=good, sha256=info["sha256"])]:
        with pytest.raises(ValueError):
            manage(tmp_path, "save_actions", track_key=KEY, **fields)
    assert (tmp_path / rs.ROUTE_SHARE_STATE_REL).read_bytes() == before
    assert rs.export_route_override(tmp_path, KEY) == saved["code"]


def test_disabled_edit_and_cli(tmp_path, capsys):
    manage(tmp_path, "import", code=code_for(dict(progress_gte=3, action="nitro_blue")))
    manage(tmp_path, "toggle", track_key=KEY, enabled=False)
    args = ["--data-root", str(tmp_path), "--bundle-root", str(tmp_path/"bundle"), "--selection"]
    assert cli.main(["save_actions", *args, json.dumps(dict(
        track_key=KEY, actions=[dict(action="nitro_pair", duration_ms=400, progress=0)]))]) == 0
    code = json.loads(capsys.readouterr().out)["code"]
    assert cli.main(["inspect_actions", *args, json.dumps(dict(track_key=KEY))]) == 0
    assert json.loads(capsys.readouterr().out)["actions"][0]["duration_ms"] == 400
    assert not (tmp_path / "route_overrides").exists()
    assert not cli.list_route_overrides(tmp_path)[0]["enabled"]
    assert direct._saved(tmp_path) is None
    assert direct._saved(tmp_path, KEY, explicit=True)["actions"][0]["pair_delay_ms"] == 400
    manage(tmp_path, "toggle", track_key=KEY, enabled=True)
    assert rs.export_route_override(tmp_path, KEY) == code


def test_weekly_calibration_and_override(tmp_path, caplog):
    _, catalog, digests = track_resources(ROOT, tmp_path)
    validate_strategy_bundle_v2(catalog)
    gauntlet = json.loads((ROOT / rs.STRATEGY_BUNDLE_RELS["gauntlet"]).read_bytes())
    validate_strategy_bundle_v2(gauntlet)
    for i, (city, track, event) in enumerate(DEFAULT_LOOT_WEEK):
        doc = catalog["tracks"][city][track]
        assert doc["event_id"] == event
        assert doc["status"] == ("scouted" if i == 5 else "verified_live")
        assert doc["status"] in strategy_label(doc)
    saturday = catalog["tracks"]["高地穿梭"]["高原峡谷"]
    assert saturday == gauntlet["tracks"]["高地穿梭"]["高原峡谷"] and 23 in digests
    assert "当前为探索级路线，可在路线页微调覆盖" in strategy_label(saturday)
    assert all(a["exit_nitro"] != "none" for a in saturday["actions"] if a["action"] == "hold_drift")
    aligned = deepcopy(saturday)
    realign_track(aligned)
    assert aligned == saturday
    stock = json.loads((ROOT / rs.STRATEGY_BUNDLE_RELS["all"]).read_bytes())
    rules = load_loot_rules(ROOT, tmp_path)
    weekly = weekly_routes(RaceStrategyCatalog(stock), rules)
    with caplog.at_level("INFO", logger="ma9.RCR"):
        route = route_for_car(weekly["高地穿梭", "高原峡谷"], {}, "loading_ocr", rules)
    assert route.doc == saturday and route.replay is None
    assert "当前为探索级路线，可在路线页微调覆盖" in caplog.text
    bundle = tmp_path / "bundle"
    for name, source in (("gauntlet", gauntlet), ("all", stock)):
        path = bundle / rs.STRATEGY_BUNDLE_RELS[name]
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = source["tracks"]["高地穿梭"]["高原峡谷"]
        path.write_text(json.dumps(dict(schema_version=2, format=source["format"], total_tracks=1,
                                        tracks={"高地穿梭": {"高原峡谷": doc}})), encoding="utf8")
    info = companion.inspect_actions(bundle, tmp_path, dict(track_key=KEY))
    assert info["actions"][-1]["progress"] == 96
    info["actions"][-1]["progress"] = 97
    companion.save_actions(bundle, tmp_path, info)
    _, edited, digests = track_resources(bundle, tmp_path)
    assert edited["tracks"]["高地穿梭"]["高原峡谷"]["actions"][-1]["progress_gte"] == 97
    assert 23 not in digests


class Controller:
    def __init__(self):
        self.calls = []

    def post_click(self, x, y, contact=0):
        self.calls.append(("click", x, y, contact))
        return SimpleNamespace(succeeded=True)

    def post_touch_down(self, x, y, contact):
        self.calls.append(("down", x, y, contact))

    def post_touch_up(self, contact):
        self.calls.append(("up", contact))

    def post_swipe(self, *args, contact):
        self.calls.append(("swipe", *args, contact))
        return SimpleNamespace(succeeded=True)


def run_frames(tmp, monkeypatch, frames, options=None):
    """Feed synthetic HUD pixels to the real reader, tracker, scheduler and actuator."""
    controller = Controller()
    context = SimpleNamespace(tasker=SimpleNamespace(controller=controller, stopping=False))
    frames = iter(frames)
    rows = []

    def capture(ctx):
        nonlocal rows
        item = next(frames)
        rows = []
        if isinstance(item, int):
            frame = _render_progress_frame(item)
            frame[53, (51, 71)] = 255
            frame[98, (1071, 1255)] = frame[127, (1071, 1255)] = (90, 0, 230)
        else:
            frame = np.zeros((720, 1280, 3), dtype=np.uint8)
            rows = [dict(text=label, confidence=.99, box=[450, 140+i*50, 120, 32])
                    for i, label in enumerate(item)]
            if "游戏暂停" in item:
                for y in (216, 317, 422, 528, 634):
                    frame[y, (979, 1209)] = 255
                rows[1]["box"] = [1020, 200, 140, 32]
        return frame

    monkeypatch.setattr(direct, "frame_of", capture)
    monkeypatch.setattr(direct, "ocr_roi", lambda *args: rows)
    monkeypatch.setattr(direct, "sleep", lambda _: None)
    result = direct.run_in_race_route_test(context, ROOT, tmp, tmp, options)
    return result, controller.calls


def test_hud_only_release_at_finish(tmp_path, monkeypatch):
    code = code_for(dict(progress_gte=1, action="nitro_yellow"),
                    dict(progress_gte=2, action="swipe_left"),
                    dict(progress_gte=3, action="hold_drift", max_duration_ms=2000),
                    dict(progress_gte=99, action="nitro_orange"))
    (ok, msg), calls = run_frames(tmp_path, monkeypatch, [[], 0, 1, 2, 3, 99], dict(route_code=code))
    assert ok and "99%" in msg
    assert calls == [("click", 1082, 545, 2), ("swipe", 760, 360, 460, 360, 140, 3),
                     ("down", 198, 545, 1), ("up", 1)]


def test_loot_variant_keeps_timing_and_uses_td_targets(tmp_path, monkeypatch):
    code = rs.export_route_share(ROOT, kind=rs.KIND_DAILY_LOOT, event_id=45, variant_key="ktm_1738")["code"]
    cli.import_route_share(code, ROOT, tmp_path)
    info = companion.inspect_actions(ROOT, tmp_path, dict(code=code))
    info["actions"] = info["actions"][2:]
    info["actions"][0]["progress"] = 2
    saved = companion.save_actions(ROOT, tmp_path, info)
    decoded = rs.decode_share_code(saved["code"])
    assert decoded.variant_key == "ktm_1738"
    first = decoded.payload["loot"]["actions"][0]
    assert first == dict(rs.decode_share_code(code).payload["loot"]["actions"][2], progress=2)
    first.update(ms=0, anchor_ms=0, xy=[1, 1], end=[2, 2])
    (ok, msg), calls = run_frames(tmp_path, monkeypatch, [0, 2, 100],
                                  dict(route_code=rs.encode_share_code(decoded.payload)))
    assert ok and "100%" in msg
    assert calls == [("swipe", 520, 360, 820, 360, round(first["duration_ms"]), 3)]


def test_cut_and_spin_stop_on_hud_loss(tmp_path, monkeypatch):
    code = code_for(dict(progress_gte=1, action="nitro_cut"), dict(progress_gte=2, action="double_tap_360"))
    (ok, _), calls = run_frames(tmp_path, monkeypatch, [0, 1, 2, ["购买门票"]], dict(route_code=code))
    assert not ok
    assert calls == [("down", 198, 545, 1), ("up", 1), ("click", 198, 545, 1), ("click", 198, 545, 1)]


@pytest.mark.parametrize("page", [["开始比赛"], ["购买", "补票"], ["比赛结果", "继续"],
                                  ["游戏暂停", "继续游戏", "购买门票"]])
def test_no_input_outside_race(tmp_path, monkeypatch, page):
    code = code_for(dict(progress_gte=0, action="nitro_yellow"))
    (ok, _), calls = run_frames(tmp_path, monkeypatch, [page], dict(route_code=code))
    assert not ok and calls == []


def test_pause_and_settlement(tmp_path, monkeypatch):
    code = code_for(dict(progress_gte=1, action="hold_drift"), dict(progress_gte=2, action="tap", target=[11, 5]))
    manage(tmp_path, "import", code=code)
    pause = ["游戏暂停", "返回游戏", "退出比赛"]
    frames = [0, 1, pause, pause, 2, 2, ["比赛结果", "购买", "继续"]]
    (ok, msg), calls = run_frames(tmp_path, monkeypatch, frames, dict(track_key=KEY))
    assert ok and "结算" in msg
    assert calls[:3] == [("down", 198, 545, 1), ("up", 1), ("click", 1090, 216, 0)]
    assert [c for c in calls if c[0] == "click"] == [("click", 1090, 216, 0)]


def test_loading_and_unknown_track(tmp_path, monkeypatch):
    (ok, msg), calls = run_frames(tmp_path, monkeypatch, [0, 1])
    assert not ok and "路线页" in msg and not calls
    loading = ["高地穿梭", "高原峡谷"]
    (ok, msg), calls = run_frames(tmp_path, monkeypatch, [loading, loading, 0, 1, 99])
    assert ok and KEY in msg and calls
    manage(tmp_path, "import", code=code_for(dict(progress_gte=51, action="swipe_right")))
    (ok, msg), calls = run_frames(tmp_path, monkeypatch, [50, 51, 99])
    assert ok and KEY in msg and calls == [("swipe", 520, 360, 820, 360, 140, 3)]
