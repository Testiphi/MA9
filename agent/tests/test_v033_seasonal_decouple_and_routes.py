"""v0.3.3 offline contracts shared with the Android queue and rule-pack tools."""
from datetime import datetime
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

sys.path.append(str(Path(__file__).resolve().parents[2] / "android/app/src/main/python"))
sys.path.append(str(Path(__file__).resolve().parents[2] / "tools"))

import ma9_companion
from ma9_agent import android_season, mp_reward_options, season_entry
from ma9_agent.android_host import AndroidTaskResult
from ma9_agent.device_port import StoragePaths
from ma9_agent.engine import bridge, daily_event_host as daily, event_playbooks, live_events as live
from ma9_agent.engine import resource_pack, route_share as rs
from ma9_agent.gauntlet_hold import SundayWindow, validate_clock
from ma9_agent.gauntlet_mobile_defense import defense_options
from ma9_agent.gauntlet_mobile_hold import _NEW_SERIES_SECONDS
from ma9_agent.resource_pack import ResourceResolver
from tools import build_rule_pack, manage_live_events, route_share

ROOT = Path(__file__).resolve().parents[2]
LIVE = live.LIVE_EVENTS_REL
BOOKS = event_playbooks.PLAYBOOKS_REL
CATALOG = "data/generated/vehicle_catalog.json"


def _doc():
    return json.loads((ROOT / LIVE).read_bytes())


def _code(track="曲直高速"):
    payload = json.loads((ROOT / BOOKS).read_bytes())["playbooks"][0]["routes"][0]["payload"]
    payload["track"] = track
    return rs.encode_share_code(payload)


def _host(data):
    return SimpleNamespace(storage=StoragePaths.android(ROOT, data), context=object(),
                           _emit_log=Mock(), _stop_fn=lambda: False)


def _check_skip(result, event, mode):
    assert result.ok and result.status == "skipped" and result.stop_reason is None
    r = result.report
    assert r["session"] and r["mode"] == mode and r["event"] == event
    assert r["starts_sent"] == r["rounds_settled"] == 0 and r["rounds"] == []
    assert r["race_in_flight"] is False


def test_rotation_compatibility_and_time_boundaries():
    doc = _doc()
    rules = live.parse_live_events(doc)
    assert [(c.id, c.enabled) for c in rules.seasonal_cards] == [
        ("live_hunt_main", True), ("live_condition_main", True),
        ("live_special_main", True), ("live_treasure_main", False)]
    doc.pop("seasonal_cards")
    old = live.parse_live_events(doc)
    assert old.events == rules.events and not old.seasonal_cards
    doc["seasonal_cards"] = [dict(id="test", title="排名", category="hunt_rank", open_weekdays=[7],
                                  start_at="2027-01-02T16:00:00Z", end_at="2027-01-03T01:00:00")]
    card = live.parse_live_events(doc).seasonal_cards[0]
    assert card.is_open(datetime(2027, 1, 3))
    assert not card.is_open(datetime(2027, 1, 3, 1))
    assert not live.window_open([1], now=datetime(2027, 1, 3))


@pytest.mark.parametrize("bad", [
    dict(action="tap"), dict(category="rank"), dict(enabled=1), dict(priority_cars="x"),
    dict(open_weekdays=[0]), dict(open_weekdays=[8]), dict(open_weekdays=[True]), dict(open_weekdays="7"),
    dict(start_at="tomorrow"), dict(end_at="2026-02-30T12:00:00"), dict(id="live_condition_main"),
    dict(start_at="2027-01-03T00:00:00Z", end_at="2027-01-03T00:00:00+08:00"),
    dict(ticket_cost=True), dict(stage=31), dict(stop_on_finite_done=0), dict(default_rounds=False),
])
def test_invalid_card_rejected(bad):
    doc = _doc()
    doc["seasonal_cards"][0].update(bad)
    with pytest.raises(ValueError):
        live.parse_live_events(doc)


def test_cli_and_real_sandbox_pack(tmp_path, capsys):
    source = tmp_path / "src"
    path = source / LIVE
    path.parent.mkdir(parents=True)
    path.write_bytes((ROOT / LIVE).read_bytes())

    def cli(*args):
        return manage_live_events.main(["--root", str(source), *args])

    key = ["--id", "test_hunt"]
    assert cli("upsert", *key, "--category", "hunt", "--title", "六月寻车", "--keyword", "MACH",
               "--open-weekdays", "6,7", "--cars", "Ford Mustang Mach-E1400") == 0
    before = path.read_bytes()
    assert cli("bind-route", *key, "--code", "MA9R1:bad") == 1
    assert path.read_bytes() == before and not (source / BOOKS).exists()
    assert cli("bind-route", *key, "--code", _code()) == 0
    assert cli("disable", *key, "--sync-playbook") == 0
    book = event_playbooks.load_resolved_playbooks(source)["playbooks"][0]
    assert not book["enabled"] and book["car_policy"]["priority_cars"] == ["Ford Mustang Mach-E1400"]
    assert rs.encode_share_code(book["routes"][0]["payload"]) == _code()
    assert cli("upsert", *key, "--enabled", "true", "--sync-playbook") == 0
    capsys.readouterr()
    assert cli("list") == 0
    assert json.loads(capsys.readouterr().out)[-1]["playbook_id"] == key[1]
    packed = build_rule_pack.build_rule_pack(repo_root=source, out_dir=tmp_path / "pack",
                                             files=[LIVE, BOOKS], min_app_version="0.3.3", archive_format="ma9p")
    data = tmp_path / "data"
    assert resource_pack.install_override_pack(packed["pack_path"], data)["valid"]
    assert live.load_live_events(ROOT, data).seasonal_cards[-1].id == key[1]
    assert event_playbooks.load_resolved_playbooks(ROOT, data)["playbooks"][0]["enabled"]


@pytest.mark.parametrize("kind", ["special_event", "weekend_rampage"])
def test_sidebar_exhausted_only_after_both_edges(kind, tmp_path, monkeypatch):
    s = SimpleNamespace(root=tmp_path, images=tmp_path, rows=[], vehicles=[], frame=np.zeros((8, 8), np.uint8),
                        read=Mock(), tap=Mock())
    for name, value in dict(action_layout=1, season_label=True, navigation_template=None, guard_reason=None,
                            event_menu_warning=False, route=("ready", "hub"), is_mp_weekend_showdown=False,
                            season_tab_selected=True, observe_hero=None, find_sidebar_card=None,
                            _sidebar_strip=s.frame, _sidebar_drag=(1, 2), _scroll_sidebar=None).items():
        monkeypatch.setattr(season_entry, name, Mock(return_value=value))
    with pytest.raises(season_entry.SeasonBoundary, match="当前赛事未开放或已结束") as caught:
        season_entry.open_season_event(s, kind=kind)
    assert caught.value.ended and season_entry._scroll_sidebar.call_count == 2 and not s.tap.called
    monkeypatch.setattr(season_entry, "season_tab_selected", Mock(return_value=None))
    with pytest.raises(season_entry.SeasonBoundary) as uncertain:
        season_entry.open_season_event(s, kind=kind)
    assert not uncertain.value.ended


@pytest.mark.parametrize("mode", ["race", "preview"])
def test_ended_proof_with_refill(mode, tmp_path, monkeypatch):
    host = _host(tmp_path)
    opts = dict(event="rampage", mode=mode)
    if mode == "race":
        opts["ticket_refill"] = dict(event="rampage", mode="free", limit=0)
    monkeypatch.setattr(android_season.Loot, "read", Mock(side_effect=season_entry.SeasonBoundary(ended=True)))

    def session(ctx, root, log, args, **kwargs):
        return SimpleNamespace(log=log, n=1, record=Mock(), ticket_reviewed=False, rounds=[], **kwargs)

    monkeypatch.setattr(android_season, "_AndroidRampage", session)
    result = android_season.run_android_season(host, opts, time.monotonic(), AndroidTaskResult, None)
    _check_skip(result, "rampage", mode)
    host._emit_log.assert_called_once_with(live.RAMPAGE_CLOSED)
    if mode == "race":
        assert result.report["ticket_refill"] == dict(opts["ticket_refill"], pending=False, blue_spent=0,
                                                      free_used=0, paid_used=0)
    else:
        assert "ticket_refill" not in result.report


@pytest.mark.parametrize("change", [dict(enabled=False), dict(start_at="2099-01-01T00:00:00Z"),
                                     dict(end_at="2001-01-01T00:00:00"), dict(open_weekdays=[1])])
def test_hot_card_preflight_and_vehicle_catalog(change, tmp_path, monkeypatch):
    doc = _doc()
    for card in doc["seasonal_cards"]:
        card.update(change)
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2027, 1, 3, tzinfo=live.BEIJING)
    monkeypatch.setattr(live, "datetime", clock)
    pack = tmp_path / "new.ma9p"
    vehicles = [dict(id="test", title="New Car")]
    resource_pack.build_override_pack({LIVE: json.dumps(doc).encode(), CATALOG: json.dumps(dict(vehicles=vehicles)).encode()},
                                      pack, pack_version="new")
    resource_pack.install_override_pack(pack, tmp_path)
    host = _host(tmp_path)
    assert mp_reward_options._titles(ROOT, tmp_path) == {"test": "NEWCAR"}
    port = SimpleNamespace(host=SimpleNamespace(root=ROOT, data_root=tmp_path))
    assert daily.DailyEventHost._load_vehicles(port)[0] == vehicles[0]
    monkeypatch.setattr(android_season, "_AndroidSpecial", Mock(side_effect=AssertionError))
    opts = dict(mode="race", event="special", live_card_id="live_special_main")
    _check_skip(android_season.run_android_season(host, opts, time.monotonic(), AndroidTaskResult, None),
                "special", "race")
    host._emit_log.assert_called_once_with(live.CARD_CLOSED)
    execute = Mock(side_effect=AssertionError)
    opts.update(event="hunt", live_card_id="live_hunt_main")
    result = daily.run_android_daily_event_task(host, "daily_events", opts, time.monotonic(), "", execute, AndroidTaskResult)
    _check_skip(result, "hunt", "race")
    execute.assert_not_called()


def test_weekend_windows_and_free_refill_option(tmp_path, monkeypatch):
    host = _host(tmp_path)
    opts = dict(mode="race", event="rampage", end_at="2000-01-01T00:00:00")
    _check_skip(android_season.run_android_season(host, opts, time.monotonic(), AndroidTaskResult, None),
                "rampage", "race")
    opts.update(event="weekend")
    _check_skip(bridge.run_android_bridged_task(host, "multiplayer", opts, time.monotonic(), AndroidTaskResult),
                "weekend", "race")
    execute = Mock(side_effect=InterruptedError)
    monkeypatch.setattr(bridge, "execute_bridged_job", execute)
    for mode in ("race", "preview"):
        with pytest.raises(InterruptedError):
            bridge.run_android_bridged_task(host, "daily_events", dict(event="hunt", mode=mode, allow_pass_free_refill=True),
                                            time.monotonic(), AndroidTaskResult)
        assert execute.call_args.kwargs["daily_options"].get("allow_pass_free_refill", False) == (mode == "race")


@pytest.mark.parametrize("clock,seconds", [("23:35:00", 600), ("23:39:59", 301), ("23:44:55", 5)])
def test_hold_clock_and_six_fields(clock, seconds):
    window = SundayWindow(clock, clock=lambda: datetime(2027, 1, 3, 22, tzinfo=live.BEIJING))
    assert window.advance == seconds < _NEW_SERIES_SECONDS == 900
    opts = dict(event="defense_hold", mode="race", rounds=1, hold_clock=clock, hold_confirmed=True,
                hold_due=window.due.isoformat(timespec="seconds"))
    assert defense_options(opts) == ("defense_hold", "race", 1)
    with pytest.raises(ValueError):
        defense_options(dict(opts, extra=True))


@pytest.mark.parametrize("bad", ["23:34:59", "23:44:56", "23:44:59", "23:45:00", "23:39:60", "23:35:0", 5])
def test_invalid_clock(bad):
    with pytest.raises(ValueError):
        validate_clock(bad)


def test_toggle_legacy_and_other_map(tmp_path):
    bundle, data = tmp_path / "bundle", tmp_path / "data"
    code, other = _code(), _code("第二图")
    rs.import_route_share(code, bundle, data)
    route_share.import_route_share(other, bundle, data)
    first, second = route_share.list_route_overrides(data)
    assert first["enabled"] is second["enabled"] is True
    key = first["track_key"]
    assert json.loads(ma9_companion.manage(bundle, data, "toggle", json.dumps(dict(track_key=key, enabled=False)), 0))["ok"]
    rel = rs.STRATEGY_BUNDLE_RELS["all"]
    doc = json.loads(ResourceResolver(bundle, data).resolve_resource(rel).read_bytes())
    assert doc["local_route_keys"] == [second["track_key"]]
    assert "曲直高速" not in doc["tracks"][first["city"]]
    state = json.loads((data / rs.ROUTE_SHARE_STATE_REL).read_bytes())
    assert state["routes"][0]["code"] == code and not state["routes"][0]["enabled"]
    route_share.toggle_route_override(data, 1, False, bundle_root=bundle)
    assert not (data / "route_overrides").exists()
    assert [r["enabled"] for r in json.loads(ma9_companion.manage(bundle, data, "list_route_overrides", "{}"))["routes"]] == [False, False]
    assert json.loads(ma9_companion.manage(bundle, data, "export_route_override", json.dumps(first)))["code"] == code
    imported = ma9_companion.manage(bundle, data, "import", json.dumps({"code": _code("第三图")}))
    assert json.loads(imported)["ok"]
    route_share.toggle_route_override(data, key, True, bundle_root=bundle)
    effective = rs.export_route_share(bundle, data_root=data, city=first["city"], track=first["track"])
    strategy = rs.decode_share_code(effective["code"]).payload["strategy"]
    original = rs.decode_share_code(code).payload["strategy"]
    assert {k: strategy[k] for k in original} == original
    restored = route_share.list_route_overrides(data)
    assert restored[0]["code"] == code and restored[0]["enabled"]
    assert restored[1]["code"] == other and not restored[1]["enabled"]
    with pytest.raises(ValueError):
        route_share.toggle_route_override(data, key, "false", bundle_root=bundle)


def test_disabled_route_uses_updated_pack_and_validates_saved_code(tmp_path):
    bundle, data = tmp_path / "bundle", tmp_path / "data"
    rel = rs.STRATEGY_BUNDLE_RELS["all"]
    code = _code()
    route_share.import_route_share(code, bundle, data)
    route_share.toggle_route_override(data, 0, False, bundle_root=bundle)
    updated = rs.decode_share_code(code).payload
    updated["strategy"]["actions"][0]["progress_gte"] = 2
    new_code = rs.encode_share_code(updated)
    pack = tmp_path / "routes.ma9p"
    resource_pack.build_override_pack({rel: rs._merge_strategy_bundle({}, rs.decode_share_code(new_code), rel)},
                                      pack, pack_version="v2")
    resource_pack.install_override_pack(pack, data)
    resolver = ResourceResolver(bundle, data)
    assert resolver.resolve_resource(rel) == data / "overrides" / rel
    route_share.toggle_route_override(data, 0, True, bundle_root=bundle)
    assert route_share.list_route_overrides(data)[0]["code"] == code
    route_share.toggle_route_override(data, 0, False, bundle_root=bundle)
    path = data / rs.ROUTE_SHARE_STATE_REL
    doc = json.loads(path.read_bytes())
    doc["routes"][0]["code"] = new_code
    path.write_text(json.dumps(doc), encoding="utf8")
    with pytest.raises(ValueError):
        route_share.toggle_route_override(data, 0, True, bundle_root=bundle)
    assert not (data / "route_overrides").exists()


def test_cup_preview_uses_active_grades_then_skips_completed(monkeypatch):
    from ma9_agent.engine import cups_rotation

    preview = Mock(side_effect=lambda frame, root, grade, *args: (4, True, "B") if grade == "B" else None)
    monkeypatch.setattr(cups_rotation, "cup_preview", preview)
    port = SimpleNamespace(mode_key="daily.cups", _ev_dir=ROOT, cups_rotation=cups_rotation.CupsRotation(),
                           _inspected_tiles=[], _sweep=Mock(edges=0))
    seen = SimpleNamespace(obs=SimpleNamespace(frame=object(), rows=[]))
    daily.DailyEventHost._preview_unvisited_tile(port, seen)
    port._sweep.preview.assert_called_once_with(port, seen, (4, True, "B"))
    assert preview.call_args.args[2] == "B"
    port.cups_rotation.completed.add("B")
    preview.reset_mock()
    assert not daily.DailyEventHost._preview_unvisited_tile(port, seen)
    assert [call.args[2] for call in preview.call_args_list] == [
        grade for grade in port.cups_rotation.target_grades if grade != "B"]
    port._sweep.preview.assert_called_once()


def test_daily_loot_disabled_edit_and_restore(tmp_path):
    code = rs.export_route_share(ROOT, kind=rs.KIND_DAILY_LOOT, event_id=45, variant_key="ktm_1738")["code"]
    route_share.import_route_share(code, ROOT, tmp_path)
    row = route_share.list_route_overrides(tmp_path)[0]
    key = row["track_key"]
    route_share.toggle_route_override(tmp_path, key, False)
    ma9_companion.manage(ROOT, tmp_path, "nudge_route_override_progress", json.dumps(row), 1)
    updated = route_share.list_route_overrides(tmp_path)[0]
    assert updated["code"] != code and not updated["enabled"]
    assert not (tmp_path / "route_overrides").exists()
    route_share.toggle_route_override(tmp_path, 0, True)
    assert rs.export_route_override(tmp_path, key) == updated["code"]
    route_share.remove_route_override(ROOT, tmp_path, key)
    assert not route_share.list_route_overrides(tmp_path)


def test_no_false_skip_with_an_unsettled_start(tmp_path):
    from ma9_agent.engine.ledger import StartLedger
    host = _host(tmp_path)
    ledger = StartLedger(tmp_path / "debug/engine/starts.jsonl", time.time)
    ledger.arm(ledger.reserve("daily.hunt"))
    with pytest.raises(RuntimeError, match="上局尚未核对"):
        bridge.run_android_bridged_task(host, "daily_events",
                                        dict(event="hunt", live_card_id="live_treasure_main", mode="race"),
                                        time.monotonic(), AndroidTaskResult)
    host._emit_log.assert_not_called()


def test_toggle_rolls_back_failed_index_write(tmp_path, monkeypatch):
    bundle, data = tmp_path / "bundle", tmp_path / "data"
    route_share.import_route_share(_code(), bundle, data)
    before = (data / rs.ROUTE_SHARE_STATE_REL).read_bytes()
    replace = Path.replace

    def failed(path, target):
        if target == data / rs.ROUTE_SHARE_STATE_REL:
            raise OSError("index unavailable")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", failed)
    with pytest.raises(OSError, match="index unavailable"):
        ma9_companion.toggle_route_override(data, 0, False, bundle_root=bundle)
    assert (data / rs.ROUTE_SHARE_STATE_REL).read_bytes() == before
    assert rs.export_route_override(data, "西部牧场/曲直高速") == _code()
