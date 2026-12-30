"""Reconstruct independent event hosts, keeping only the on-disk hints."""
from dataclasses import replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ma9_agent.engine import daily_event_host as daily
from ma9_agent.engine.car_picker import EventColumnMemory, PickerStatus
from ma9_agent.engine.car_picker import column_memory
from ma9_agent.engine.ledger import BOOKED
from ma9_agent.engine.trial_selection import _trial_memory
from test_car_picker_column_memory import _FakeGateway, _FakeReader, _FakeScroller, _cand


class FlickScroller(_FakeScroller, daily.GarageScrollDriver):
    swipe_planner = None

    def step(self, direction, *, before=None):
        if self.swipe_planner:
            a, b, ms = self.swipe_planner(before.obs.frame, direction, False)
            assert a[0] > b[0] and a[1] == b[1] and 200 <= ms < 420
            self.idx += 1  # The long flick covers one additional page.
        return super().step(direction, before=before)


def visit(root, title="Hunt A", x=380, fuel=1, start=0, far=False):
    alpha = replace(_cand("a", "Alpha", x, fuel=fuel), tier="D")
    beta = replace(_cand("b", "Beta", 620, score=3100), tier="B")
    pages = [[beta], [alpha]]
    if far:
        pages.insert(1, [_cand("c", "Gamma", 460, score=2700)])
    sc = FlickScroller([(np.full((720, 1280, 3), i+40, np.uint8), p) for i, p in enumerate(pages)])
    sc.idx = start
    gw = _FakeGateway(sc)

    def tap(px, py):
        car, = pages[sc.idx]
        assert car.point == (px, py) and car.fuel
        gw.in_detail, gw.detail_score, gw.detail_fuel = True, car.score, car.fuel
        return True

    host = Mock(root=root, data_root=root, gateway=gw, tap=tap)
    run = NS(memo=NS(event_identity=title), log=Mock())
    with patch.object(daily, "TrackRecognizer"), patch.object(daily, "ReceiptOverlay"), \
            patch.object(daily, "GarageScrollDriver", return_value=sc), \
            patch.object(daily, "CardReader", return_value=_FakeReader(sc)), \
            patch.object(daily, "handle_fuel_fast_forward", return_value=None):
        port = daily.DailyEventHost(host, None, mode_key="daily.hunt", preview=True)
        result = port.choose(run)
    assert result.status is PickerStatus.READY
    return port, sc, result


def test_restart_rotation_and_hunt_identity(tmp_path, monkeypatch):
    now = 10000
    monkeypatch.setattr(column_memory.time, "time", lambda: now)
    assert visit(tmp_path)[1].origin_calls == 1
    port, sc, result = visit(tmp_path)
    assert result.candidate.title == "Alpha" and sc.steps == ["next"] and not sc.origin_calls
    with patch.object(port.hunt_session, "settled"):
        port.on_settled(dict(detail=dict(fuel=1, tank=6)))
    now += 299
    _, sc, result = visit(tmp_path, fuel=0)
    assert result.candidate.title == "Beta" and not sc.steps and not sc.origin_calls
    now += 1
    _, sc, result = visit(tmp_path)
    assert result.candidate.title == "Alpha" and sc.steps == ["next"] and not sc.origin_calls
    assert visit(tmp_path, "Hunt B")[1].origin_calls == 1
    assert visit(tmp_path)[1].origin_calls == 0


def test_one_long_flick_without_intermediate_survey(tmp_path):
    visit(tmp_path, far=True)
    _, sc, result = visit(tmp_path, far=True)
    assert result.candidate.title == "Alpha" and sc.steps == ["next"] and not sc.origin_calls
    assert sc.swipe_planner is None


def test_live_fuel_overrules_prediction(tmp_path):
    visit(tmp_path)
    _, sc, result = visit(tmp_path, start=1, fuel=0)
    assert result.candidate.title == "Beta" and sc.steps == ["prev"] and not sc.origin_calls
    assert not visit(tmp_path, fuel=0)[1].steps
    _, sc, result = visit(tmp_path, start=1, fuel=3)
    assert result.candidate.title == "Alpha" and not sc.steps and not sc.origin_calls
    assert visit(tmp_path, fuel=3)[1].steps == ["next"]


def test_shift_repair_and_normalization(tmp_path):
    visit(tmp_path)
    assert not visit(tmp_path, x=640)[1].origin_calls
    assert visit(tmp_path, x=1080)[1].origin_calls == 1
    assert not visit(tmp_path, x=1080)[1].origin_calls
    mem = EventColumnMemory(data_root=tmp_path)
    mem.viewport(np.empty((1440, 2560)), None)
    hint = mem.get(next(iter(mem.events)))
    assert (hint.col_x, hint.row_y, hint.col_width) == (2160, 600, 440)


def test_booked_trial_only_and_classic_slot(tmp_path):
    key = "series.trial:league"
    ledger = NS(entries={})
    mem = EventColumnMemory(data_root=tmp_path)
    car = (None, 3500, 6, 1)
    mem.remember(key, _cand("a", "Alpha", 380, fuel=1), 1)
    mem.trial_pending(key, ledger, "old", car, _cand("a", "Alpha", 380))
    mem.classic("gold", dict(status="selected_ready", league="gold", page=2, owned_anchor=True,
                             performance=dict(model="alpha", rating=3500), card={}, detail=dict(fuel_cur=2)))
    host = NS(gateway=NS(purse=NS(session="new")), ledger=ledger, data_root=tmp_path)
    assert _trial_memory(host, key).get(key).candidate.fuel == 1
    ledger.entries[1] = NS(phase=BOOKED, job="series.trial", facts=dict(session="old", car=car))
    assert _trial_memory(host, key).get(key).candidate.fuel == 0
    assert EventColumnMemory(data_root=tmp_path).classic("gold")["page"] == 2


def test_limit_and_damaged_store(tmp_path):
    path = tmp_path / "config/column_bookmarks.json"
    mem = EventColumnMemory(path)
    for i in range(65):
        mem.remember(str(i), _cand("a", "Alpha", 380), 1)
    assert list(json.loads(path.read_text())["events"]) == list(map(str, range(1, 65)))
    for bad in ("{", '{"version":2,"events":{}}', '{"version":1,"events":{"x":[{}]}}'):
        path.write_text(bad)
        mem = EventColumnMemory(path)
        mem.remember("x", _cand("a", "Alpha", 380), 1)
        assert mem.get("x") and path.read_text() == bad
