"""Offline frame and contract proofs. No device, input port, account or task runner."""
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np
import pytest

from ma9_agent import daily_event_claims as legacy
from ma9_agent.daily_goal_rewards import read_daily_goals
from ma9_agent.engine.daily_credits_pages import _CREDITS
from ma9_agent.engine.daily_event_pages import ended_daily_reward_hub, gallery_claim
from ma9_agent.engine.event_profile import EventProfile, load_event_profiles, parse_event_profiles, _packaged_credits
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.loot_pages import loot_hub
from ma9_agent.engine.pass_free_refill import pure_button
from ma9_agent.engine.standard_solo_plugin import StandardSoloEventPlugin
from ma9_agent.nav_index import identify_screen, ScreenObservation
from ma9_agent.reward_controls import free_pack, milestone
from ma9_agent.viewport import ViewportLayout, action_layout, bind_capture, capture_canvas
from test_daily_event_claims import rank_screen, IMAGES
from test_daily_goal_rewards import goals_view
from test_loot_auto_claim import _hub_frame
from test_nav_geometry import image, word
from test_rank_claim_gallery import _gallery, label

TABLETS = [(1280, 800), (2560, 1600), (3040, 1904)]
CATALOG = Path(__file__).resolve().parents[1] / "ma9_agent/data/sources/event_profiles.json"


def canvas(size, painter):
    """Round trip a fixture through a physical capture and the production port resize."""
    w, h = size
    layout = ViewportLayout.from_frame(np.zeros((h, w, 3), np.uint8))
    fixture, rows = painter(layout.canvas_height)
    raw = cv2.resize(fixture, size, interpolation=cv2.INTER_NEAREST)
    frame, physical = capture_canvas(raw)
    assert action_layout(frame).canvas_height == fixture.shape[0]
    return Observation(1, 0., frame, tuple(rows)), physical


def footer(h, *, auto=False):
    frame = image(1280, h)
    frame[:60] = _hub_frame(yellow=False)[:60]
    y = h-58
    frame[y-33:y+33, 980:1220] = (30, 210, 245)
    if auto:
        rows = [word("每日车辆战利品", 180, 130, width=220), word("单人奖励", 1040, 196, width=108)]
    else:
        rows = [word("D级杯", 140, 144), word("赛事已结束", 142, 196), word("排行榜", 180, h-59)]
    return frame, [*rows, label("自动领取" if auto else "领取奖励", 1102, y+1, 62, 11)]


@pytest.mark.parametrize("size", TABLETS)
@pytest.mark.parametrize("auto", [False, True])
def test_measured_footer_and_far_edge_veto(size, auto):
    obs, physical = canvas(size, lambda h: footer(h, auto=auto))
    key = "自动领取" if auto else "领取排名奖励"

    def target(view):
        page = loot_hub(view) if auto else ended_daily_reward_hub(view)
        return page.controls.get(key) if page else None

    x, y = target(obs).point
    assert abs(x-1100) <= 1 and abs(y-(len(obs.frame)-58)) <= 1
    rx, ry = physical.canvas_point_to_raw((x, y))
    assert abs(rx-size[0]*1100/1280) < 4 and abs(ry-size[1]+58*size[0]/1280) < 4
    for cue in ("¥", "9.99", "蓝币", "代币", "购买", "观看广告", "领取"):
        assert not target(replace(obs, rows=(*obs.rows, word(cue, 1217, y, .01, 18))))
    assert not target(replace(obs, rows=(*obs.rows, dict(text="9.99", confidence=.01))))
    for flags in (dict(complete=False), dict(ocr_reused=True), dict(reused_from=1)):
        assert not target(replace(obs, **flags))
    token = obs.frame.copy()
    token[y, 1216] = (255, 128, 0)
    assert not target(replace(obs, frame=token))
    bind_capture(obs.frame, layout=action_layout(obs.frame), overlay=(978, y-10, 990, y+10))
    assert not target(obs)


def card(h):
    base = _gallery(h)
    frame = base.frame
    frame[h-70:h-29, 545:735] = (0, 216, 255)
    frame[h-19:h-14, 550:730] = (18, 250, 194)
    return frame, (*base.rows, label("领取", 640, h-50, 22, 11))


@pytest.mark.parametrize("size", TABLETS)
def test_width_anchored_card_and_small_caption(size):
    obs, _ = canvas(size, card)
    point = 640, len(obs.frame)-50
    assert legacy.claim_tiles(obs.frame, obs.rows) == [(True, *point)]
    assert gallery_claim(obs).controls["领取结算入口"].point == point
    wallet = replace(obs, rows=(*obs.rows, label("蓝币1234", 860, 32), label("充值+", 1020, 32)))
    assert gallery_claim(wallet).controls["领取结算入口"].point == point
    for row in (label("蓝币1234", 860, 330), label("充值+", 400, 35), label("充值6元", 940, 32),
                label("充值+", 900, 40, score=.22)):
        assert gallery_claim(replace(wallet, rows=(*wallet.rows, row))) is None
    danger = replace(obs, rows=(*obs.rows, word("￥6", 735, point[1], .08, 24)))
    assert not legacy.claim_tiles(danger.frame, danger.rows)
    assert gallery_claim(danger) is None
    obs.frame[point[1], 731] = (230, 128, 0)
    assert gallery_claim(obs) is None


@pytest.mark.parametrize("size", TABLETS)
def test_goals_require_completion_and_clear_whole_button(size):
    obs, _ = canvas(size, lambda h: goals_view(1280, h)[:2])
    page = ScreenObservation("missions.daily_goals", layout=action_layout(obs.frame))
    goal, = read_daily_goals(obs.frame, obs.rows, page).goals
    x, y = goal.control.point
    assert (x, y) == (1148, 483+(len(obs.frame)-720)//2)
    long_label = [dict(r, text="领取奖励") if r["text"] == "领取" else r for r in obs.rows]
    assert read_daily_goals(obs.frame, long_label, page).goals[0].control.point == (x, y)
    incomplete = [dict(r, text="49/50") if r["text"] == "50/50" else r for r in obs.rows]
    assert not read_daily_goals(obs.frame, incomplete, page).goals
    obs.frame[y, x-95] = (255, 115, 0)
    assert not read_daily_goals(obs.frame, obs.rows, page).goals


@pytest.mark.parametrize("size", TABLETS)
def test_explicit_free_small_ink_and_token_veto(size):
    def panel(h):
        f = image(1280, h)
        x, y = 833, h//2+131
        f[y-37:y+37, x-147:x+147] = 244
        for dx in (-12, 2):
            f[y-7:y+7, x+dx:x+dx+10] = 30
        return f, [label("免费", x, y, 26, 14)]

    obs, _ = canvas(size, panel)
    point = obs.evidence.words[0].point

    def check(rows):
        return pure_button(obs.frame, rows, point, allow_pass_free_refill=True)

    assert not pure_button(obs.frame, obs.rows, point)
    assert check(obs.rows)
    assert not check((*obs.rows, word("代币", 948, point[1], .01)))
    obs.frame[point[1], 965] = (242, 130, 0)
    assert not check(obs.rows)


@pytest.mark.parametrize("size", TABLETS)
def test_unmodified_shop_and_pass_readers(size):
    def shelf(h):
        f = image(1280, h)
        x, y = 1063, 353+(h-720)//2
        f[8:48, 75:1190] = 195
        f[238:262, 68:180] = (14, 190, 220)
        f[y-23:y+23, x-97:x+97] = (15, 180, 215)
        return f, [word("限时商品包", 112, 100), word("卡牌包", 112, 175),
                   word("狂飙寻宝", 112, 250), word("货币", 112, 350),
                   word("免费", x, y), word("观看广告", x, y+210)]

    obs, _ = canvas(size, shelf)
    page = identify_screen(obs.frame, obs.rows)
    args = page, "狂飙寻宝", ("狂飙寻宝",)
    p = free_pack(obs.frame, obs.rows, *args).point
    assert p == obs.evidence.words[4].point
    assert not free_pack(obs.frame, (*obs.rows, word("¥6", *p, .01)), *args)
    rewards = ScreenObservation("pass.rewards", layout=action_layout(obs.frame), discovered={"claim_all_point": p})
    assert milestone(obs.frame, [word("全部领取", *p)], rewards).point == p
    assert not milestone(obs.frame, [word("全部领取", *p), word("购买", *p, .01)], rewards)


def test_legacy_rank_uses_measured_template_center():
    frame, rows = rank_screen()
    taller = image(1280, 800)
    taller[:600] = frame[:600]
    taller[680:] = frame[600:]
    for row in rows:
        if row["box"][1] > 600:
            row["box"][1] += 80
    with patch.object(legacy, "_back_arrow", return_value=True), patch(
            "ma9_agent.daily_events.read_balances", return_value=(500, 600)):
        award = legacy.ranking(taller, rows, IMAGES)
        assert 1080 < award.point[0] < 1105 and 730 < award.point[1] < 755
        for x in (award.point[0]+30, 1250):
            unsafe = taller.copy()
            unsafe[737:745, x:x+8] = (220, 130, 20)
            assert legacy.ranking(unsafe, rows, IMAGES) is None
        assert legacy.ranking(taller, [*rows, label("价格", 1250, 745, score=.1)], IMAGES) is None
        taller[740, 1030] = (255, 120, 0)
        assert not legacy.ranking(taller, rows, IMAGES)


@pytest.mark.parametrize("size", TABLETS)
def test_prize_vetoes_token_or_price_across_whole_footer(size):
    from test_rank_claim_task import receipt

    obs = receipt(*size)
    button = (1152, len(obs.frame)-59)
    session = NS(frame=obs.frame, rows=obs.rows, text=obs.text, directory=IMAGES,
                 match=lambda *args: True, button=lambda *args: button)
    award = NS(tokens=150, coins=0)
    assert legacy.prize(session, award) == button
    session.rows = (*obs.rows, label("价格", 1260, 745, score=.12))
    assert legacy.prize(session, award) is None
    session.rows = obs.rows
    for x in (1182, 1250):
        session.frame = obs.frame.copy()
        session.frame[button[1]-4:button[1]+4, x:x+8] = (220, 130, 20)
        assert legacy.prize(session, award) is None


def test_standard_event_contracts():
    profiles = load_event_profiles()
    assert {p.event_id: p.allowed_ticket_costs for p in profiles} == {
        "daily.credits": (0, 1), "daily.condition": (1, 2), "daily.cups": (1,), "daily.car_hunt": (1, 2)}
    assert _CREDITS.profile is EventProfile.load("daily.credits")
    assert _packaged_credits() == _CREDITS.profile
    assert EventProfile.load("daily.car_hunt").mode_key == "daily.hunt"
    for p in profiles:
        plugin = StandardSoloEventPlugin.for_event(p.event_id)
        title = p.positive_anchors[0]
        assert plugin.matches_gallery(title, featured=False)
        assert not plugin.matches_gallery("陌生赛事", featured=True)
        for term in p.negative_anchors:
            assert not plugin.matches_gallery(title, featured=True, description=term)
        assert not StandardSoloEventPlugin(replace(p, allow_without_featured=False)).matches_gallery(title, featured=False)
        assert plugin.ticket_contract()["allowed_ticket_costs"] == p.allowed_ticket_costs
        assert not any(plugin.accepts_ticket_cost(x) for x in (False, True, "1", 1., None, -1, 4))
        assert p.yield_on_tickets_exhausted and p.playbook_id and p.completion_memo_scope
        assert plugin.picker_parameters(2680)["priority_override_key"] == p.priority_override_key
    cups = StandardSoloEventPlugin.for_event("daily.cups")
    assert cups.picker_parameters(2300, grade="B")["allowed_classes"] == ("B",)
    with pytest.raises(ValueError):
        cups.picker_parameters(2300, grade="X")


@pytest.mark.parametrize("key", ["bypass_gateway", "allow_token_spend", "disable_purse", "skip_frame_check",
                                 "ignore_start_ledger", "allow_fiat", "safety", "ignore_price"])
def test_unknown_switches_always_fail(key):
    data = json.loads(CATALOG.read_bytes())["profiles"][0]
    for value in (False, True, {"enabled": False}):
        with pytest.raises(ValueError):
            EventProfile.from_dict({**data, key: value})


@pytest.mark.parametrize("bad", [[], [True], [0, False], [1, 1], [4], [-1], [1.0], ["1"], 1, None, [[1]]])
def test_invalid_ticket_contracts(bad):
    data = json.loads(CATALOG.read_bytes())["profiles"][0]
    with pytest.raises(ValueError):
        EventProfile.from_dict(dict(data, allowed_ticket_costs=bad))


def test_closed_catalog_and_nested_schema():
    doc = json.loads(CATALOG.read_bytes())
    data = doc["profiles"][0]
    for invalid in (dict(min_rating_ratio=float("nan")), dict(allowed_classes=["T"]),
                    dict(allowed_stars=[True]), dict(positive_anchors=[{"bypass_gateway": True}]),
                    dict(negative_anchors=["商店"]), dict(yield_on_tickets_exhausted=False)):
        with pytest.raises(ValueError):
            EventProfile.from_dict(dict(data, **invalid))
    for item in (dict(doc, bypass_gateway=False), dict(doc, profiles=[data, data])):
        with pytest.raises(ValueError):
            parse_event_profiles(json.dumps(item))
    with pytest.raises(ValueError):
        parse_event_profiles(CATALOG.read_text(encoding="utf8").replace('"schema_version":', '"schema_version": 1, "schema_version":'))
