from dataclasses import replace
from types import SimpleNamespace as Record
from unittest import TestCase
from unittest.mock import Mock

import pytest
from test_engine_series import Table

from ma9_agent.engine.mp_flow import Choice, Selection
from ma9_agent.engine.mp_preview_explain import explain_preview_candidates, format_preview_skip_table, with_preview
from ma9_agent.engine.picker import pick_car
from ma9_agent.mp_event_pool import Event


@pytest.mark.parametrize("fuel", ["no_oil", "no_fuel", "no_fuel_indicator"])
@pytest.mark.parametrize("lock", ["locked_or_star_up", "locked_or_upgrade", "higher_league", "locked"])
def test_mixed_slots(fuel, lock):
    rows = explain_preview_candidates([dict(slot=2, reason=fuel), Record(score=900, max_score=1000),
                                       dict(reason=lock), dict(score=901, maximum=1000)])
    assert rows[0]["slot"] == 2
    assert [r["reason"] for r in rows] == [fuel, "below_floor", lock]
    assert format_preview_skip_table(rows, avoided=True) == (
        "候选跳过明细：#1 无油；#2 分数未达标；#3 未解锁（已避开右侧获取图纸附属卡）")


def test_empty_and_unverified():
    assert explain_preview_candidates([]) == []
    assert explain_preview_candidates([dict(reason="score_conflict", score=1, maximum=100)]) == []
    assert format_preview_skip_table([]) == "暂无候选跳过记录"


def choose(original, series):
    port = Mock(host=None)
    port.choose.return_value = original
    picked = pick_car(Record(series=series, port=port, lobby={"league": "黄金"}, rejected_trial={}))
    port.choose.assert_called_once_with("黄金")
    assert replace(picked, facts=original.facts) == original
    assert "preview_skip_rows" not in original.facts
    return picked.facts


@pytest.mark.parametrize("width", [360, 454, 600])
def test_classic_first_hit_and_right_side(width):
    for fraction in (.32, .85):
        card = dict(box=(10, 40, width, width//2), safe_target=(10 + round(width*fraction), 40 + width//4))
        raw = dict(card=card, attempts=[dict(card=card, detail=dict(playable=True))])
        facts = choose(Selection(Choice.READY, "selected_ready", 2000, dict(raw=raw)), "classic")
        suffix = "（已避开右侧获取图纸附属卡）" if fraction < .5 else ""
        assert facts["preview_skip_summary"] == "首辆候选即达标可用" + suffix
        assert facts["preview_skip_rows"] == []


def test_classic_attempts_and_totals_are_not_double_counted():
    attempts = [dict(detail=dict(fuel_cur=0)), dict(strength=dict(reason="below_rank_floor")),
                dict(detail=dict(blocked_by_star_up_or_unlock=True))]
    raw = dict(attempts=attempts, card_counts=dict(no_oil=2, below_floor=1, locked_or_star_up=1))
    facts = choose(Selection(Choice.EMPTY, facts=dict(raw=raw)), "classic")
    assert facts["preview_skip_summary"] == "候选跳过明细：#1 无油；#2 分数未达标；#3 未解锁；无油×1"


def test_weekend_pages_and_success_without_history():
    dry = dict(reason="no_fuel_indicator", vehicle_id="A")
    pages = [[dry], [dry, dict(score=3000, maximum=4000)]]
    facts = choose(Selection(Choice.EMPTY, facts=dict(event_pages=pages)), Event.WEEKEND.value)
    assert facts["preview_skip_summary"] == "候选跳过明细：#1 无油；#2 分数未达标"
    ready = Selection(Choice.READY, facts=dict(vehicle_id="best", cars=3))
    assert choose(ready, Event.WEEKEND.value)["preview_skip_summary"] == "已选中可用车辆（已避开右侧获取图纸附属卡）"


def test_trial_counts_and_retry_with_selected_weak_fallback():
    counts = dict(locked_count=1, higher_league_count=2, no_fuel_count=3, ready_count=1)
    picked = Selection(Choice.READY, facts=dict(picker_counts=counts, vehicle_id="B", weak_fallback=True))
    assert [r["count"] for r in choose(picked, Event.TRIAL.value)["preview_skip_rows"]] == [1, 2, 3]
    cars = (Record(vehicle_id="A", reason="no_fuel"), Record(vehicle_id="B", score=800, max_score=1000))
    result = Record(summary=Record(candidates_seen=cars), candidate=cars[1])
    facts = with_preview(picked, result).facts
    assert facts["preview_skip_summary"] == "候选跳过明细：#1 无油（已避开右侧获取图纸附属卡）"


def test_classic_body_evidence_requires_an_attempt_and_a_valid_target():
    attempt = dict(card=dict(box=[0, 0, 400, 200], safe_target=[125, 115]), detail=dict(fuel_cur=0))
    rows = explain_preview_candidates([attempt, dict(card=attempt["card"], reason="below_floor")])
    assert rows[0]["anchor_note"] == "已避开右侧获取图纸附属卡"
    assert "anchor_note" not in rows[1]
    raw = dict(card=dict(box=[], safe_target=None))
    assert "已避开" not in choose(Selection(Choice.READY, facts=dict(raw=raw)), "classic")["preview_skip_summary"]


class PreviewFlow(TestCase):
    def test_preview_reaches_detail_without_start(self):
        for event in (Event.TRIAL, Event.WEEKEND):
            with self.subTest(event=event):
                table = Table(self, event)
                outcome = table.run(preview=True)
                self.assertEqual(outcome.result, "preview")
                facts = outcome.facts["selection"]
                self.assertEqual(facts["preview_skip_rows"], [])
                self.assertIn("已避开右侧获取图纸附属卡", facts["preview_skip_summary"])
                self.assertEqual([page for page, _ in table.taps], ["intro", "list"])
                self.assertEqual(table.phases, [])


from pytest_adapter import pytest_suite

load_tests = pytest_suite(__file__)
