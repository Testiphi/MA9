"""Account hints, task entry points and local recorded top-bar evidence."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np
import pytest

from ma9_agent.engine import account_memo as memo, bridge, bridge_priority_options as priority
from ma9_agent.engine import cycle_bridge, loot_cycle_bridge
from ma9_agent.engine.account_memo_boundaries import BEIJING
from ma9_agent.engine.evidence import Observation, Sighting
from ma9_agent.engine.menu_evidence import extract_garage_total_cars_from_texts, home_garage_total
from ma9_agent.engine.observer import Observer

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("MA9_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MA9_ACCOUNT_MEMO_PATH", raising=False)
    monkeypatch.delenv("MA9_CAR_PRIORITY_JSON", raising=False)
    monkeypatch.setattr(priority, "_ACTIVE", {})
    return memo.get_account_memo_store()


def test_storage_precedence(tmp_path, monkeypatch):
    path = tmp_path / "snapshot.json"
    assert memo.resolve_account_memo_path() == tmp_path / "state/account_memo.json"
    monkeypatch.setenv("MA9_ACCOUNT_MEMO_PATH", str(path))
    assert memo.resolve_account_memo_path() == path
    assert memo.resolve_account_memo_path(tmp_path / "test") == tmp_path / "test/state/account_memo.json"
    assert memo.get_account_memo_store() is memo.get_account_memo_store(path)


def test_android_bundle_and_data_are_separate(tmp_path, monkeypatch, isolated):
    from ma9_agent.engine import account_memo_boundaries as boundaries

    monkeypatch.setattr(boundaries, "__file__", str(tmp_path / "files/chaquopy/pkg/engine/test.py"))
    data = tmp_path / "no_backup/ma9_bundle/data"
    (data / "generated").mkdir(parents=True)
    catalog = data / "generated/vehicle_catalog.json"
    catalog.write_text('{"vehicles":[{"id":"x","title":"Example","class":"C"}]}', encoding="utf8")
    assert isolated.record_owned_vehicle(title="EXAMPLE")["class"] == "C"
    assert isolated.path == tmp_path / "state/account_memo.json"


@pytest.mark.parametrize("raw", [b"{", b"\xff", b"[]", b'{"schema_version":2}', b'{"schema_version":true}'])
def test_corrupt_and_atomic(isolated, raw):
    path = isolated.path
    clean = isolated.export_snapshot()
    assert clean["schema_version"] == 1 and not clean["owned_vehicles"]
    path.parent.mkdir()
    path.write_bytes(raw)
    assert isolated.export_snapshot()["event_memo"] == {}
    with patch("os.replace", wraps=os.replace) as replace:
        isolated.record_event_memo("hunt", "a", "pass_locked", "未开通")
    tmp, target = replace.call_args.args
    assert target == path and tmp.parent == path.parent
    assert tmp.name.startswith(f"account_memo.json.tmp.{os.getpid()}.")
    assert "未开通" in path.read_text("utf8") and not tmp.exists()
    with patch("os.replace", side_effect=PermissionError):
        isolated.mark_pass_active()
    assert not tmp.exists() and isolated.should_skip_event("hunt", "a")[0]


def test_concurrent_instances_and_external_clear(isolated):
    def add(i):
        memo.AccountMemoStore(isolated.path).record_owned_vehicle(vehicle_id=str(i))
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(add, range(12)))
    assert len(isolated.get_owned_vehicle_ids()) == 12
    isolated.path.unlink()
    assert not isolated.get_owned_vehicle_ids()


def test_beijing_boundaries():
    line = datetime(2026, 12, 31, 15, 30, tzinfo=BEIJING)
    assert memo.compute_weekly_maint_epoch(line.timestamp() - 1) == "2026-12-24T15:30+08:00"
    assert memo.compute_weekly_maint_epoch(line.astimezone(timezone.utc)) == "2026-12-31T15:30+08:00"
    assert memo.compute_game_day_key(datetime(2027, 1, 1, 7, 59, 59)) == "2026-12-31"
    assert memo.compute_game_day_key(datetime(2027, 1, 1, 8)) == "2027-01-01"


@pytest.mark.parametrize("hour,minute", [(8, 0), (15, 30)])
def test_expiry_on_load_and_read(isolated, hour, minute):
    line = datetime(2026, 12, 31, hour, minute, tzinfo=BEIJING)
    old = line - timedelta(microseconds=1)
    car = isolated.record_owned_vehicle(title="三菱", now=old)
    assert car["id"] == "car_abab42cb1bd625c9" and car["class"] == "D"
    isolated.mark_pass_inactive_today(now=old)
    isolated.record_mp_league_sweep("青铜", True, 0, now=old)
    for status in ("pass_locked", "garage_ineligible", "reward_exhausted"):
        isolated.record_event_memo("HUNT", f"  {status}  A ", status, now=old)
        hit, log = isolated.should_skip_event("hunt", f"{status} a", now=old)
        assert hit and log.startswith("[记忆跳过]")
    assert isolated.get_mp_league_has_90pct("bronze", now=old) is False
    new = memo.AccountMemoStore(isolated.path)
    assert new.should_skip_event("hunt", "pass_locked a", now=line) == (False, "")
    assert isolated.get_mp_league_has_90pct("青铜", now=line) is None
    stored = json.loads(isolated.path.read_bytes())
    assert stored["pass_profile"]["status"] == "unknown"
    assert stored["event_memo"] == stored["mp_league_has_90pct"] == {}
    assert car["id"] in stored["owned_vehicles"]


def test_leagues_and_partial_sweeps(isolated):
    for cn, league in zip("青铜 白银 黄金 白金 传奇".split(), "bronze silver gold platinum legend".split()):
        assert memo.normalize_league_key(cn) == league
        isolated.record_mp_league_sweep(cn, False, 0)
        isolated.record_mp_league_sweep(cn, True, -1)
        assert isolated.get_mp_league_has_90pct(league) is None
        isolated.record_mp_league_sweep(cn, False, 1)
        assert isolated.get_mp_league_has_90pct(league.upper()) is True


@pytest.mark.parametrize("trigger", ["increase", "star"])
def test_garage_changes(isolated, trigger):
    assert not isolated.observe_garage_total_cars(149)
    isolated.record_event_memo("hunt", "a", "garage_ineligible")
    isolated.record_event_memo("hunt", "b", "reward_exhausted")
    isolated.record_mp_league_sweep("黄金", True, 0)
    isolated.record_mp_league_sweep("白金", False, 2)
    assert not isolated.observe_garage_total_cars(0)
    assert not isolated.observe_garage_total_cars(149)
    assert isolated.get_mp_league_has_90pct("gold") is False
    if trigger == "increase":
        assert isolated.observe_garage_total_cars(150)
    else:
        assert isolated.notify_vehicle_progressed("star_up") == 2
    assert isolated.get_mp_league_has_90pct("gold") is None
    assert isolated.get_mp_league_has_90pct("platinum") is True
    assert not isolated.get_event_memo("hunt", "a")
    assert isolated.get_event_memo("hunt", "b")


def test_pass_and_owned_merge(isolated):
    isolated.record_event_memo("hunt", "a", "pass_locked")
    isolated.mark_pass_inactive_today()
    isolated.sync_ui_pass_toggle(False)
    assert isolated.should_skip_event("hunt", "a")[0]
    for _ in range(2):
        assert isolated.sync_ui_pass_toggle(True)
        assert not isolated.should_skip_event("hunt", "a")[0]
        assert isolated.export_snapshot()["pass_profile"]["status"] == "unknown"
        isolated.mark_pass_inactive_today()
        isolated.record_event_memo("hunt", "a", "pass_locked")
    car = isolated.record_owned_vehicle(title="IONIQ", stars=3, rank=1300, max_fuel_seen=6)
    assert car["title"] == "Hyundai IONIQ 5 N" and isolated.get_event_memo("hunt", "a")
    merged = isolated.record_owned_vehicle(title=car["title"], stars=1, max_fuel_seen=7)
    assert merged["rank"] == 1300 and merged["stars"] == 3
    assert not isolated.get_event_memo("hunt", "a")
    assert isolated.export_snapshot()["pass_profile"]["status"] == "active"
    assert isolated.record_owned_vehicle(title="unrecognized car") is None


def test_clear_and_restore(isolated):
    vid = isolated.record_owned_vehicle(title="PS龙")["id"]
    isolated.record_event_memo("cups", "D", "reward_exhausted")
    isolated.record_mp_league_sweep("legend", True, 0)
    backup = isolated.export_snapshot()
    isolated.clear_negative_memos()
    assert isolated.get_owned_vehicle_ids() == {vid}
    assert isolated.get_mp_league_has_90pct("传奇") is None
    isolated.clear_negative_memos(clear_owned=True)
    assert not isolated.get_owned_vehicle_ids()
    isolated.record_owned_vehicle("other")
    isolated.import_snapshot(backup)
    assert isolated.get_owned_vehicle_ids() == {vid, "other"}
    isolated.import_snapshot(backup, merge_owned=False)
    assert isolated.get_owned_vehicle_ids() == {vid}
    assert isolated.get_event_memo("cups", "d")
    backup["event_memo"]["cups::d"]["weekly_maint_epoch"] = "stale"
    isolated.import_snapshot(backup)
    assert not isolated.get_event_memo("cups", "d")


def test_search_tokens():
    rows = json.loads((ROOT / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
    names = json.loads((ROOT / "data/sources/vehicle_cn_nicknames.json").read_bytes())
    assert set(names) == {r["id"] for r in rows}
    for row in rows:
        item = names[row["id"]]
        assert item["title"] == row["title"] and item["brand_cn"] and item["search_tokens"]
    for title, alias, short in [
        ("Bugatti Chiron Pur Sport", "PS龙", "psl"), ("KTM X-Bow GTX", "KTM", "ktm"),
        ("DS Automobiles DS E-Tense", "电驴", "dl"), ("Lotus Elise Sprint 220", "莲花", "lh"),
        ("Chevrolet Corvette Grand Sport", "五菱", "wl"), ("Lamborghini Huracan EVO Spyder", "飓风", "jf"),
    ]:
        item = next(v for v in names.values() if v["title"] == title)
        assert {alias, short} <= set(item["search_tokens"])


def test_priority_sources(tmp_path, monkeypatch):
    path = tmp_path / "state/car_priority_overrides.json"
    path.parent.mkdir()
    path.write_text('{"cups":{"d":{"ordered_ids":[" a ","a",null]}}}', "utf8")
    assert priority.parse_car_priority_overrides({}) == {"cups": {"D": {"ordered_ids": ["a"]}}}
    env = {"loot": {"ordered_titles": ["electric"]}}
    monkeypatch.setenv("MA9_CAR_PRIORITY_JSON", json.dumps(env))
    assert priority.parse_car_priority_overrides({"car_priority_overrides": "oops"}) == env
    payload = {"mp1": {"青铜": {"ordered_ids": ["1"]}}, "mp2_trial": {"blacklisted_ids": ["2"]}}
    for raw in (payload, json.dumps(payload)):
        priority.sync_bridge_options({"car_priority_overrides": raw})
        result = priority.get_active_car_priority_overrides()
        assert result["mp1"]["bronze"]["ordered_ids"] == ["1"]
        result.clear()
        assert priority.get_active_car_priority_overrides()["mp2_trial"] == payload["mp2_trial"]
    priority.sync_bridge_options({"car_priority_overrides": {}})
    assert not priority.get_active_car_priority_overrides()
    priority.set_active_car_priority_overrides('{"hunt":{"empty_fuel_behavior":"invalid"}}')
    assert priority.get_active_car_priority_overrides() == {"hunt": {"empty_fuel_behavior": "fallback_auto"}}


@pytest.mark.parametrize("entry", ["multiplayer", "loot", "batch"])
def test_task_start_sync(isolated, tmp_path, entry):
    isolated.record_event_memo("hunt", "a", "pass_locked")
    payload = {"loot": {"ordered_ids": ["car_x"], "empty_fuel_behavior": "wait_selected"}}
    opts = dict(car_priority_overrides=payload, pass_free_enabled=True, mode="race")
    session = NS(storage=NS(data_root=tmp_path, bundle_root=tmp_path), context=NS(), _emit_log=Mock())
    execute = Mock(side_effect=RuntimeError("stop at dispatch"))
    with pytest.raises(RuntimeError, match="stop at dispatch"):
        if entry == "batch":
            cycle_bridge.execute_bridged_batch(execute, session.context, tmp_path, **opts)
        elif entry == "loot":
            loot_cycle_bridge.run_android_loot_task(session, opts, 0, "stop", execute, Mock())
        else:
            with patch.object(bridge, "execute_bridged_job", execute):
                bridge.run_android_bridged_task(session, entry, opts, 0, Mock())
    assert priority.get_active_car_priority_overrides() == payload
    assert not isolated.get_event_memo("hunt", "a")


def test_text_safety_and_progress(isolated):
    assert extract_garage_total_cars_from_texts(["车库 149", "金币 33333"]) == 149
    for s in ("149", "车库351", "车库2", "蓝币149", "车库42,296+", "总车数 999999"):
        assert extract_garage_total_cars_from_texts(s) is None
    assert extract_garage_total_cars_from_texts(["车库149", "车库151"]) is None
    obs = Observer(Mock(), Mock(), Mock(), Mock(), lambda: False)
    isolated.record_event_memo("hunt", "a", "garage_ineligible")
    for i, label in enumerate(("尚未解锁", "升星成功"), 1):
        row = dict(text=label, box=[50, 80, 100, 30], confidence=.99)
        obs._observe_account(Sighting(Observation(i, 0, np.zeros((240, 400, 3)), (row,))))
        assert bool(isolated.get_event_memo("hunt", "a")) == (i == 1)


def test_recorded_onnx_garage(isolated):
    import cv2
    from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
    from ma9_agent.viewport import capture_canvas
    from tools.replay_android_ocr import AndroidReplayOcr, DEFAULT_MODELS

    models = Path(os.environ.get("MA9_OCR_MODELS", DEFAULT_MODELS))
    root = ROOT.parents[1] / "qa-v025-112-20261229"
    cases = [("mumu/g1_home.png", 295), ("mumu/g1_mp_home.png", 295),
             ("y700/Y1_tap_splash_loot_02_18s.png", None), ("mumu/g3_cup_hub.png", None)]
    if not (models / "det.onnx").exists() or not all((root / p).exists() for p, _ in cases):
        pytest.skip("private recordings and Android OCR models required for replay")
    ocr = AndroidReplayOcr(models)
    observer = Observer(Mock(), ocr, DEFAULT_REGISTRY.catalog_for(root=ROOT), Mock(monotonic=lambda: 1.), lambda: False)
    for i, (name, expected) in enumerate(cases, 1):
        frame = capture_canvas(cv2.imdecode(np.fromfile(root / name, np.uint8), 1))[0]
        seen = observer.read(Observation(i, 0, frame), force_full=True)
        assert home_garage_total(seen) == expected
        assert isolated.export_snapshot()["garage_anchor"]["total_cars"] == (0 if i == 1 else 295)
