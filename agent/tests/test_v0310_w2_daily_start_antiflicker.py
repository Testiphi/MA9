"""MuMu stall 01: a verified pick must survive a missing fuel fraction at start."""
from dataclasses import replace
from unittest.mock import patch

import pytest

from ma9_agent.engine.daily_event_host import build_bridged_daily_event_job
from test_daily_event_ticket_refill import Scenario


class Flicker(Scenario):
    def choose(self, run, *args):
        picked = super().choose(run, *args)
        ready = self.rig.gateway.look(force_ocr=True)
        assert ready.facts["playable"] and ready.facts["fuel"] > 0
        return replace(picked, detail_sighting=ready, reason="selected_ready")

    def screen(self):
        page = super().screen()
        if page.page != "detail":
            return page
        state = next(row.get("name") for kind, row in reversed(self.rig.events) if kind in ("state", "end"))
        # Launch seeds the tracker. The first start poll can therefore reach the
        # handler immediately, even when neither capture read the fuel fraction.
        if state == "launch" or (state == "start" and len(self.start_fuel) < self.misses):
            facts = dict(page.facts, playable=False, fuel=None, tank=None)
            page = replace(page, facts=facts, buttons=())
        elif state == "start":
            page = replace(page, facts={**page.facts, **self.veto})
        if state == "start":
            self.start_fuel.append(page.facts["fuel"])
        return page


@pytest.fixture
def play(request, monkeypatch, tmp_path):
    monkeypatch.setenv("MA9_ACCOUNT_MEMO_PATH", str(tmp_path / "memo.json"))
    def execute(event="D", misses=1, **veto):
        game = Flicker(event)
        request.addfinalizer(game.rig.close)
        game.tickets, game.misses, game.veto = 9, misses, veto
        game.start_fuel = []
        port, job, _ = build_bridged_daily_event_job(
            game.rig, {}, mode_key=game.key, daily_options={},
            daily_event_arg=event, preview=False)
        port.choose, port.drive = game.choose, game.drive
        with patch("ma9_agent.engine.hunt_session.read_hunt_board", side_effect=game.read_board):
            result = job.run()
        states = [row["name"] for kind, row in game.rig.events if kind == "state"]
        i = states.index("choose")
        assert states[i:i+3] == ["choose", "launch", "start"]
        return game, result
    return execute


@pytest.mark.parametrize("event,misses", [("D", 1), ("D", 2), ("hunt", 1), ("condition", 1)])
def test_start_recovers_and_settles_once(play, event, misses):
    game, result = play(event, misses)
    assert game.start_fuel[:misses + 1] == [None] * misses + [3]
    assert (result.kind, result.result) == ("finished", "round")
    assert game.rig.taps.count("开始#票券发车") == game.launches == 1
    assert game.tickets == 9 - game.cost and not game.rig.ledger.in_flight


def test_persistent_miss_stops_without_using_choice_fuel(play):
    game, result = play(misses=20)
    assert result.kind == "failed" and result.state == "start"
    assert game.start_fuel == [None] * 3
    assert not game.rig.ledger.entries and not game.launches


@pytest.mark.parametrize("veto", [dict(fuel=0, playable=False), dict(blocked="spend_prompt"),
                                  dict(price=2), dict(touchdrive=False)])
def test_negative_evidence_after_miss_never_starts(play, veto):
    game, result = play(**veto)
    assert result.kind == "failed" and result.state == "start" and len(game.start_fuel) >= 2
    assert game.tickets == 9 and not game.rig.ledger.entries and not game.launches
    assert game.rig.taps == ["比赛#选车"]
