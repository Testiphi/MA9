"""Real MA9R1, CLI and MA9P sandbox tests. No device or network."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from ma9_agent.engine import event_playbooks as ep
from ma9_agent.engine.resource_pack import install_override_pack, validate_resource_payload
from ma9_agent.engine.route_share import encode_share_code, export_route_share

ROOT = Path(__file__).resolve().parents[2]
DOC = ep.load_resolved_playbooks(ROOT)
ALIASES = ep.load_resolved_vehicle_aliases(ROOT)


def test_literal_modes_stages_and_vetoes():
    for mode in ep.MODES:
        book = dict(DOC["playbooks"][0], mode=mode, match=dict(title_tokens=["样例", "A+B"], stage=3))
        doc = ep.validate_playbooks_payload(dict(schema_version=1, playbooks=[book]))
        assert ep.match_event_playbook(doc, mode, "样例 a+b", 3) == book
        for title in ("样例AAAB", "样例A+B专属排名", "样例A+B购 M9 买", "样例A+B暴动", "样例A+B PAY NOW"):
            assert not ep.match_event_playbook(doc, mode, title, 3)
        assert not ep.match_event_playbook(doc, mode, "样例A+B", 2)
        assert not ep.match_event_playbook(doc, mode, "样例A+B")
        book["enabled"] = False
        assert not ep.match_event_playbook(doc, mode, "样例A+B", 3)


def test_closed_schema():
    for change in [dict(mode="rank"), dict(enabled=1), dict(match={}), dict(match={"prefix": "充值"}),
                   dict(match={"suffix": "巅峰赛"}), dict(match={"title_tokens": [".*"]}),
                   dict(car_policy={"min_score": True}), dict(script="x"), dict(routes=[{"payload": {}}])]:
        with pytest.raises(ValueError):
            ep.validate_playbooks_payload(dict(schema_version=1, playbooks=[dict(DOC["playbooks"][0], **change)]))
    for patch in [dict(city="别处"), dict(min_rating=3100), dict(shell="x"), dict(event_id=True)]:
        bad = deepcopy(DOC)
        bad["playbooks"][0]["routes"][0].update(patch)
        with pytest.raises(ValueError):
            validate_resource_payload(ep.PLAYBOOKS_REL, json.dumps(bad).encode())
    bad = deepcopy(DOC)
    bad["playbooks"][0]["routes"][0]["payload"]["strategy"]["actions"][0]["exec"] = "x"
    with pytest.raises(ValueError):
        validate_resource_payload(ep.PLAYBOOKS_REL, json.dumps(bad).encode())
    for raw in (b'{"exec":"x"}', b'{"x":"y","x":"z"}', b'{"x":false}', b'{"A":"B","B":"A"}'):
        with pytest.raises(ValueError):
            validate_resource_payload(ep.ALIASES_REL, raw)


def test_presets_and_selection():
    hunt = ep.match_event_playbook(DOC, "hunt", "寻车赛事：Ford Mustang Mach-E1400")
    car = dict(title="MACH-E1400", score=3097)
    cars = [dict(title="IONIQ", score=4000), car]
    assert ep.select_playbook_car(hunt, cars, ALIASES) == car
    query = dict(city="西部牧场", track="曲直高速", event_id=33, car=car["title"], aliases=ALIASES)
    payload = ep.resolve_playbook_route(hunt, **query, rating=3097)
    assert sum(a.get("max_duration_ms") == 5800 for a in payload["strategy"]["actions"]) == 2
    for change in (dict(rating=3096), dict(rating=3098), dict(car="IONIQ"), dict(event_id=34)):
        assert not ep.resolve_playbook_route(hunt, **{**query, "rating": 3097, **change})
    title = "LEGO Technic Bugatti Chiron Pur Sport"
    trial = ep.match_event_playbook(DOC, "daily_conditional", title + ": 试驾赛事")
    assert not ep.select_playbook_car(trial, cars)
    assert ep.select_playbook_car(trial, cars + [dict(title=title, score=3500)])["title"] == title
    assert ep.match_event_playbook(DOC, "daily_conditional", title + ":惊艳亮相")["id"] == "ps_debut"


def test_binding_and_pack(tmp_path):
    aliases = tmp_path / ep.ALIASES_REL
    aliases.parent.mkdir(parents=True)
    aliases.write_text(json.dumps(dict(ALIASES, Custom="Praga R1")), encoding="utf8")
    code = export_route_share(ROOT, kind="daily_loot", event_id=2)["code"]
    def bind(value, *options):
        cmd = [sys.executable, "tools/route_share.py", "bind-playbook", value, "--root", str(tmp_path),
               "--id", "sample", "--mode", "daily_loot", "--match", "每日,战利品", "--stage", "2",
               "--cars", "A,B", "--min-score", "1000", "--route-car", "A", "--json", *options]
        return json.loads(subprocess.run(cmd, cwd=ROOT, capture_output=True, check=True).stdout)
    assert bind(code)["changed"]
    assert not bind(code)["changed"]
    book = ep.load_resolved_playbooks(tmp_path)["playbooks"][0]
    assert not ep.select_playbook_car(book, [dict(title="A", score=999), dict(title="C", score=1300)])
    payload = book["routes"][0]["payload"]
    payload["loot"]["route_id"] = "replacement"
    result = bind(encode_share_code(payload), "--build-pack")
    pack = Path(result["pack"]["pack_path"])
    assert result["routes"] == 1 and pack.read_bytes().startswith(b"MA9P")
    assert Path(result["pack"]["manifest_path"]).is_file()
    assert install_override_pack(pack, tmp_path)["valid"]
    assert ep.load_resolved_vehicle_aliases(ROOT, tmp_path)["Custom"] == "Praga R1"
    from ma9_agent import daily_event_screen as screen
    vehicles = screen.catalog(ROOT, tmp_path)
    assert screen.identify("Custom", vehicles) == "Praga R1"
    active = ep.match_event_playbook(ep.load_resolved_playbooks(ROOT, tmp_path), "daily_loot", "每日战利品", 2)
    query = dict(city=payload["city"], track=payload["track"], event_id=2)
    assert ep.resolve_playbook_route(active, car="A", **query) == payload
    assert ep.resolve_playbook_route(active, car="B", **query) is None
    (tmp_path / "overrides" / ep.ALIASES_REL).write_bytes(b"{}")
    assert screen.identify("Custom", vehicles) is None
    (tmp_path / "overrides" / ep.PLAYBOOKS_REL).write_bytes(b"{}")
    assert ep.load_resolved_playbooks(ROOT, tmp_path) == DOC


from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from ma9_agent.engine import daily_event_host as dh, event_runtime as runtime, loot_routes
from ma9_agent.engine.loot_host import _LootPolicy
from ma9_agent.season_special import DynamicSeasonBase


def runtime_fixture(root, mode):
    book = deepcopy(DOC["playbooks"][0])
    car = book["routes"][0]["car"]
    title = "每日车辆战利品" if mode == "daily_loot" else "测试赛事"
    book.update(mode=mode, match={"title_tokens": [title]})
    if mode in ("season_special", "weekend_rampage"):
        book["match"]["stage"] = 3
    book["car_policy"].update(min_score=3000, allow_fallback=False)
    path = root / ep.PLAYBOOKS_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(schema_version=1, playbooks=[book])), encoding="utf8")
    payload = book["routes"][0]["payload"]
    doc = dict(schema_version=2, **{k: payload[k] for k in ("city", "track", "event_id")})
    doc.update(status="verified_live", actions=[], nitro_policy={})
    return title, car, doc


@pytest.mark.parametrize("mode", ["hunt", "daily_conditional"])
def test_daily_runtime_priority_drive_and_fallback(tmp_path, mode):
    title, car, doc = runtime_fixture(tmp_path, mode)
    host = Mock(root=tmp_path, data_root=tmp_path, bundle_root=None)
    port = object.__new__(dh.DailyEventHost)
    port.host, port.max_race_s, port._overlay = host, 100, Mock()
    port.mode_key = "daily.hunt" if mode == "hunt" else "daily.condition"
    port.hunt_session = NS(title=title, ranked=False) if mode == "hunt" else None
    port.condition_rotation = NS(current=title) if mode != "hunt" else None
    port._last_car_facts = dict(vehicle_title=car, score=3097)
    port._bind_loading_strategy = Mock(return_value=(doc, "loading_ocr"))
    base = dh.DailyEventCarPolicy()
    policy = runtime.apply_policy(base, runtime.daily(port), host)
    assert policy.priority_cars == (car,) and policy.min_score == 3000
    assert not policy.allow_any_fallback
    with patch.object(dh, "TDHudReader"), patch.object(dh, "resolve_progress_template_path"), \
            patch.object(dh, "drive_evidence", return_value={}), patch.object(dh, "run_td_strategy_race") as race:
        port.drive(Mock(), joining=False)
        assert race.call_args.args[1]["actions"]
        (tmp_path / ep.PLAYBOOKS_REL).unlink()
        assert runtime.apply_policy(base, runtime.daily(port), host) is base
        port.drive(Mock(), joining=False)
        assert race.call_args.args[1] == doc


@pytest.mark.parametrize("mode", ["season_special", "weekend_rampage"])
def test_stage_car_and_local_plan_fallback(tmp_path, mode):
    title, car, doc = runtime_fixture(tmp_path, mode)
    session = NS(root=tmp_path, level=3, featured_car=title, season_kind=mode, vehicles=(),
                 targets=set(), ready=NS(car=car, rating=3097), ramps=[])
    cards = [NS(title="Other", score=4000), NS(title=car, score=3097)]
    with patch("ma9_agent.season_special.Loot.bind_map", return_value=doc), \
            patch("ma9_agent.season_special.local_plan", return_value=doc) as local:
        assert runtime.season_card(session, cards) is cards[1]
        assert DynamicSeasonBase.bind_map(session, None)["actions"]
        local.assert_not_called()
        session.level = 4
        assert runtime.season_card(session, cards) is cards[0]
        assert DynamicSeasonBase.bind_map(session, None) is doc
        local.assert_called_once()


def test_loot_runtime_and_both_local_overrides(tmp_path):
    _, car, doc = runtime_fixture(tmp_path, "daily_loot")
    host = NS(root=tmp_path)
    base = _LootPolicy()
    assert runtime.apply_policy(base, runtime.loot(host), host, loot_mode=True).min_score == 3000
    selection = dict(vehicle_title=car, score=3097)
    with patch.object(loot_routes, "daily_replay", return_value=object()) as replay:
        def resolve(plan, rules):
            return loot_routes.route_for_car(plan, selection, "loading_ocr", rules, host=host)
        assert resolve(doc, {}).doc["actions"]
        local = loot_routes._LocalStrategy(doc)
        assert resolve(local, {}).doc is local
        replay.assert_not_called()
        key = doc["city"] + "/" + doc["track"]
        assert resolve(doc, {"local_route_keys": [key]}).replay is replay.return_value
        (tmp_path / ep.PLAYBOOKS_REL).unlink()
        assert runtime.apply_policy(base, runtime.loot(host), host, loot_mode=True) is base
        assert resolve(doc, {}).replay is replay.return_value


def test_loot_replay_requires_eligible_vehicle_and_local_rules_win(tmp_path):
    from ma9_agent.loot_replay import default_loot_rules
    from ma9_agent.engine.route_share import decode_share_code

    rules = default_loot_rules()
    code = export_route_share(ROOT, kind="daily_loot", event_id=2)["code"]
    payload = deepcopy(decode_share_code(code).payload)
    payload["loot"]["route_id"] = "seasonal"
    doc = dict(city=payload["city"], track=payload["track"], event_id=2)
    route = dict(doc, payload=payload)
    book = dict(DOC["playbooks"][0], mode="daily_loot", match={"title_tokens": ["战利品"]}, routes=[route])
    path = tmp_path / ep.PLAYBOOKS_REL
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(schema_version=1, playbooks=[book])), encoding="utf8")
    doc.update(status="verified_live", actions=[{}])
    def replay(title):
        return loot_routes.route_for_car(doc, dict(vehicle_title=title, score=1550), "loading_ocr", rules,
                                         host=NS(root=tmp_path)).replay
    assert replay("KTM X-Bow GTX").route == "seasonal"
    assert replay("Unknown") is None
    rules["local_route_keys"] = [doc["city"] + "/" + doc["track"]]
    assert replay("KTM X-Bow GTX").route == rules["routes"]["2"]["route_id"]


from pytest_adapter import pytest_suite

load_tests = pytest_suite(__file__)
