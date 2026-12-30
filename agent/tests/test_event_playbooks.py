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
    active = ep.match_event_playbook(ep.load_resolved_playbooks(ROOT, tmp_path), "daily_loot", "每日战利品", 2)
    query = dict(city=payload["city"], track=payload["track"], event_id=2)
    assert ep.resolve_playbook_route(active, car="A", **query) == payload
    assert ep.resolve_playbook_route(active, car="B", **query) is None
    (tmp_path / "overrides" / ep.PLAYBOOKS_REL).write_bytes(b"{}")
    assert ep.load_resolved_playbooks(ROOT, tmp_path) == DOC
