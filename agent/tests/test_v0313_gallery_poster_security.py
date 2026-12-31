"""Prices and reward-line spend prompts must not authorize a gallery preview."""
from dataclasses import replace

import pytest

from ma9_agent.engine import menu_evidence as menu
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.gallery_semantics import carousel_slots, loot_heading
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.menu_evidence_helpers import _poster_copy
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.viewport import action_layout
from test_loot_degraded_gallery import ROOT, _fixture, _row


def review(seen, key):
    gate = Gateway(None, pytest.fail, None)
    gate.tracker.push(seen)
    return gate.review(key, Effect.OPEN).verdict


@pytest.fixture
def gallery():
    return DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)


@pytest.mark.parametrize("label,gap", [
    ("¥6", None), ("6元", None), ("售价¥10", None), ("RMB 30", None),
    ("使用50蓝币", 8), ("使用50蓝币", 300), ("奖励：使用50蓝币", None),
    ("50代币购买", 0), ("兑换50蓝币", 48),
])
def test_two_timers_never_explain_a_checkout(gallery, label, gap):
    frame, rows, _ = _fixture((1280, 800, 0), "browse")
    frame[580:739, :] = 50  # Remove loot artwork, preserving both countdowns.
    obs = Observation(1, 0., frame, tuple(rows))
    assert not loot_heading(obs) and len(obs.once(carousel_slots)) == 2
    clean = gallery.read(obs)
    key = "预览赛事卡0"
    assert review(clean, key) is Verdict.SENT
    if gap is not None:
        rows.append(_row(580-gap-84, 330, 84, 30, "奖励："))
    rows.append(_row(580, 330, 120, 30, label))
    attack = replace(obs, rows=tuple(rows))
    assert review(gallery.read(attack), key) is Verdict.HOLD
    # Even a retained control must fail the independent Gateway review.
    assert review(replace(clean, obs=attack), key) is Verdict.HOLD
    assert menu.navigation_modal(attack)


def test_split_debit_keeps_currency_on_the_original_line(gallery):
    frame, rows, _ = _fixture((1280, 800, 0), "browse")
    rows.extend((_row(456, 330, 84, 28, "奖励："), _row(540, 330, 42, 28, "使用"),
                 _row(582, 330, 95, 28, "50蓝币")))
    obs = Observation(1, 0., frame, tuple(rows))
    assert menu.navigation_modal(obs)
    assert review(gallery.read(obs), "战利品卡片") is Verdict.HOLD


@pytest.mark.parametrize("price", ["¥6", "6元", "售价¥10"])
def test_priced_entry_column_is_never_free(gallery, price):
    frame, rows, (x, _) = _fixture((1280, 800, 0), "selected")
    rows.append(_row(x-45, 330, 90, 28, price))
    obs = Observation(1, 0., frame, tuple(rows))
    assert loot_heading(obs)
    assert menu.button_risk(obs, (x, 655), label="预览赛事卡", artwork=True)
    assert review(gallery.read(obs), "战利品入口") is Verdict.HOLD


@pytest.mark.parametrize("gap,dy,joined", [(0, 0, True), (48, 0, True), (-1, 0, False),
                                           (49, 0, False), (10, 30, False)])
def test_reward_label_requires_adjacent_aligned_text(gap, dy, joined):
    frame, rows, _ = _fixture((1280, 800, 0), "browse")
    caption = _row(184+gap, 330+dy, 168, 28, "金币和蓝币。")
    rows.extend((_row(100, 330, 84, 28, "奖励："), caption))
    obs = Observation(1, 0., frame, tuple(rows))
    assert (caption in _poster_copy(obs, action_layout(frame), rows)) is joined


@pytest.mark.parametrize("price", ["¥3", "6元"])
def test_visible_loot_tile_below_rule_text_cannot_dispatch_on_bare_price(gallery, price):
    frame, rows, _ = _fixture((1280, 800, 0), "browse")
    rows.extend((_row(116, 437, 715, 36, "规则：使用在寻车赛事中收集的车辆比赛，参加挑战赢取丰厚奖励！"),
                 _row(117, 479, 451, 31, "奖励：豪华车辆零件包、大量金币和蓝币。"),
                 _row(589, 514, 102, 25, price, .1)))
    seen = gallery.read(Observation(1, 0., frame, tuple(rows)))
    assert "战利品卡片" in seen.read.controls
    assert menu.navigation_modal(seen)
    assert review(seen, "战利品卡片") is Verdict.HOLD
