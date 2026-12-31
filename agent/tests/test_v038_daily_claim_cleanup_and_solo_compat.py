"""Daily claims, guarded gallery cleanup and pre-start recovery on virtual devices."""
from dataclasses import replace
from inspect import signature
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from engine_kit import Rig, Screen, VirtualClock, spec
from test_engine_rank_claim_hub import ROOT, VEHICLES, ranking, row
from test_loot_auto_claim import _hub_frame
from test_rank_claim_gallery import _gallery, _mark
from test_rank_claim_task import receipt
from ma9_agent import daily_routine as routine, free_rewards
from ma9_agent.daily_events import DailyEvents
from ma9_agent.engine import daily_event_flow as flow, daily_event_pages as pages, loot_pages
from ma9_agent.engine.chart import Fail, Finish, Press
from ma9_agent.engine.cups_rotation import CupsRotation
from ma9_agent.engine.evidence import Control, Observation, PageRead, PageSpec, Risk, RiskReport, Sighting
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY


def club(auto=True):
    rows = [row("A级杯", 145, 135), row("俱乐部奖励", 855, 196, 120), row("单人奖励", 1070, 196, 108)]
    if auto:
        rows.append(row("自动领取", 1100, 655, 112, 32))
    return Observation(1, 0., _hub_frame(yellow=auto), tuple(rows))


@pytest.mark.parametrize("mode", ["daily.cups", "daily.condition", "daily.hunt"])
def test_real_readers(mode):
    catalog = DEFAULT_REGISTRY.catalog_for((mode,), root=ROOT)
    claims = routine.DailyClaims()
    for obs, key in [(_mark(_gallery()), "领取结算入口"), (ranking(), "领取排名奖励"),
                     (receipt(coins=132000), "rank_continue"), (ranking(claimed=True), "返回"),
                     (_mark(_gallery()), "领取结算入口"), (club(), "自动领取"), (club(False), "单人奖励")]:
        seen = catalog.read(obs)
        assert seen.page == "ended_daily_reward_hub", seen.note
        assert claims.action(seen) == key
        assert claims.action(replace(seen, risk=RiskReport(Risk.OFFER))) is None
        claims.dispatched(key, seen.facts, 0.)
    assert claims.action(replace(seen, obs=replace(obs, at=2.19))) is None
    assert claims.action(replace(seen, obs=replace(obs, at=2.21))) == "返回"


def test_gallery_marker_and_club_vetoes():
    assert not routine.gallery_claim(_mark(_gallery(), selected=False))
    obs = _mark(_gallery())
    for extra in (row("00:12", 640, 484), row("1小时", 125, 145), row("50", 691, 668), row("可领取", 650, 420)):
        assert not routine.gallery_claim(replace(obs, rows=(*obs.rows, extra)))
    obs.frame[662:674, 698:710] = (245, 120, 5)
    assert not routine.gallery_claim(obs)
    auto = club()
    for extra in (row("比赛1", 1130, 635), row("购买", 120, 210), row("5", 1180, 650)):
        assert not pages.ended_daily_reward_hub(replace(auto, rows=(*auto.rows, extra)), root=ROOT)
    auto.frame[650:675, 1160:1180] = (245, 120, 5)
    assert not pages.ended_daily_reward_hub(auto, root=ROOT)
    seen = DEFAULT_REGISTRY.catalog_for(("daily.cups",), root=ROOT).read(_mark(_gallery()))
    assert routine.DailyClaims(entries=6).action(seen) is None


@pytest.mark.parametrize("event,mode,job,hub", [
    ("cups_all", "daily.cups", flow.CupsEventJob, "daily_cups_hub"),
    ("D", "daily.cups", flow.CupsEventJob, "daily_cups_hub"),
    ("hunt_rank", "daily.hunt", flow.HuntEventJob, "daily_hunt_hub"),
    ("condition", "daily.condition", flow.ConditionEventJob, "condition_event_hub"),
])
def test_chain_then_resume_target(event, mode, job, hub):
    wallet = dict(blue_tokens=120, coins=900)
    name = "ended_daily_reward_hub"
    screens = [
        Screen("daily_gallery", dict(guide=True), buttons=("关闭#关闭引导",)),
        Screen(name, dict(gallery_claim=True, blue_tokens=100, coins=900), buttons=("领取#领取结算入口",)),
        Screen(name, dict(auto_claim=True), buttons=("自动领取",)),
        Screen("receipt", buttons=("继续",)),
        Screen(name, dict(wallet, reward_tabs=True), buttons=("单人奖励", "返回")),
        Screen(name, dict(wallet, reward_tabs=True), buttons=("单人奖励", "返回")),
        Screen("daily_gallery", wallet, buttons=("进入#赛事入口",)),
        Screen(hub, dict(wallet, pass_locked=True, grade="D")),
    ]
    times = []
    def tap(x, y):
        times.append(rig.clock.monotonic())
        return True
    specs = DEFAULT_REGISTRY.catalog_for((mode,)).pages.values()
    rig = Rig([spec(p.name, modal=p.modal, hazard=p.hazard) for p in specs], lambda: screens[len(times)], tap)
    try:
        kw = dict(target_grade="cups" if event == "cups_all" else "D") if mode == "daily.cups" else {}
        result = job(rig.gateway, rig.clock, NS(), journal=rig.journal, **kw).run()
        assert rig.taps == ["关闭#关闭引导", "领取#领取结算入口", "自动领取", "继续", "单人奖励", "返回", "进入#赛事入口"], (
            result, rig.events[-8:])
        assert times[5]-times[4] >= 2.2
        assert rig.gateway.purse.known == (120, 900)
        assert not rig.ledger.in_flight
    finally:
        rig.close()


class Gallery:
    def __init__(self):
        self.clock = VirtualClock()
        self.views = [_mark(_gallery()), ranking(), receipt(coins=132000), ranking(claimed=True),
                      _mark(_gallery()), club(), club(False), club(False), _gallery()]
        self.actions = []

    def capture(self, delay=0):
        self.clock.sleep(delay)
        view = self.views[min(len(self.actions), len(self.views)-1)]
        return view.frame, view.rows

    def tap(self, x, y, key):
        self.actions.append(key)


def test_sweep_both_kinds():
    g = Gallery()
    assert routine.sweep_daily_rewards(ROOT, VEHICLES, g.capture, g.tap, clock=g.clock.monotonic)
    assert g.actions == ["领取结算入口", "领取排名奖励", "rank_continue", "返回",
                         "领取结算入口", "自动领取", "单人奖励", "返回"]


def test_credits_refreshes_wallet_then_enters_target():
    g = Gallery()
    session = Mock(base=None, grade="credits", label="金币争夺战", hunt=False, racing=True, available_only=False,
                   bundle_root=ROOT, vehicles=VEHICLES, args=NS(evidence=False))
    def capture(delay):
        session.frame, session.rows = g.capture(delay)
        session.text = "".join(r["text"] for r in session.rows)
    capture(0)
    session.read.side_effect = capture
    session.tap.side_effect = g.tap
    session.hub_button.side_effect = [False, True]
    session._preview_at_cut_clock.return_value = False
    session.enter_point.return_value = session._confirm_gallery_entry.return_value = (440, 662)
    session.title.return_value = "金币争夺战:测试"
    with patch("time.monotonic", g.clock.monotonic):
        DailyEvents.navigate(session)
    session.gallery_snapshot.assert_called_once()
    assert g.actions[-2:] == ["返回", "进入 金币争夺战:测试"]


def test_free_rewards_default_and_explicit_target(tmp_path):
    cls = free_rewards.FreeRewardsSession
    assert signature(cls).parameters["targets"].default == ("shop", "daily_goals", "club", "pass")
    assert "daily_events" in free_rewards.free_rewards_options(None, "{}").targets
    exp = Mock(root=tmp_path, bundle_root=ROOT, vehicles=VEHICLES, total_edges_executed=0, max_total_edges=60)
    exp.stop_check.return_value = False
    exp.port.swipe.return_value = True
    home = NS(is_home=True, node_id="home.daily", balances=(100, 900))
    exp.navigate_to.side_effect = lambda name: home if name == "home.*" else NS(node_id=name)
    g = Gallery()
    exp.observe.side_effect = lambda: (*g.capture(), home)
    exp.sleep.side_effect = g.clock.sleep
    exp.tap_canvas.side_effect = lambda x, y: g.tap(x, y, "tap")
    with patch("time.monotonic", g.clock.monotonic):
        report = cls(exp, mode="claim", targets=("daily_events",)).run()
    assert report.status == "completed" and report.daily_events_claimed == 2
    assert len(g.actions) == 8 and exp.navigate_to.call_args.args == ("home.*",)


@pytest.mark.parametrize("width,top", [(1280, 89), (1600, 132)])
def test_timer_does_not_make_trial_garage(width, top):
    frame = np.full((720, width, 3), 24, np.uint8)
    frame[:48, :58] = _hub_frame()[:48, :58]
    dx = (width-1280)//2
    for x in (784, 839, 894):
        frame[89:117, dx+x-8:dx+x+8, 2] = 190
    x = 928+dx
    frame[top:top+30, x:x+104] = (80, 30, 240)
    cv2.circle(frame, (x+15, top+15), 9, (255,)*3, 2)
    cv2.putText(frame, "1:23", (x+33, top+21), cv2.FONT_HERSHEY_SIMPLEX, .57, (255,)*3, 2)
    assert pages._has_trial_shields is loot_pages._has_trial_shields
    assert not pages._has_trial_shields(frame)
    obs = Observation(1, 0, frame, (row("车辆选择", 130, 90), row("D级杯", 150, 152)))
    assert pages.daily_event_garage(obs)


@pytest.mark.parametrize("fuel,blocked", [(0, False), (2, True)])
def test_bounce_before_permit_then_rotate(fuel, blocked):
    memo = flow.CupsRound(NS(), hub_seen=True, event_identity="D", grade="D", pending_cars=("J50",))
    memo.selection = NS(facts={"vehicle_title": "J50"})
    run = NS(memo=memo, permit=None, race=None, launched=False, purse=Mock())
    seen = Sighting(Observation(1, 0., _hub_frame()), "detail",
                    PageRead(facts=dict(fuel=fuel, blocked=blocked, price=1, touchdrive=True),
                             controls={"返回": Control("返回", (40, 28))}), PageSpec("detail", Mock()))
    for change in [dict(risk=RiskReport(Risk.OFFER)), dict(spec=replace(seen.spec, hazard=True)),
                   dict(read=replace(seen.read, controls={}))]:
        assert isinstance(flow._at_ticketed_detail(run, replace(seen, **change)), Fail)
    run.permit = object()
    assert isinstance(flow._at_ticketed_detail(run, seen), Fail)
    run.permit = None
    memo.bounces = 3
    assert isinstance(flow._at_ticketed_detail(run, seen), Fail)
    memo.bounces = 0
    back = flow._check_car(run, seen)
    assert isinstance(back, Press) and back.effect is Effect.BACK and back.then == "choose"
    back.on_dispatch({}, True)
    result = flow._choose_event(run)
    assert isinstance(result, Finish) and result.result == "empty" and "J50" in memo.skipped_cars
    rotation = CupsRotation()
    assert rotation.record(memo, NS(kind="finished", result=result.result, facts=result.facts))
    assert rotation.exhausted == {"D"} and rotation.accepts("C") and rotation.cooling["D"]


def test_structured_card_check_vetoes_before_any_tap():
    from ma9_agent.engine import menu_evidence
    from test_v034_cloud_arrow_stats_and_probe import browse
    with patch.object(menu_evidence, "vehicle_card_tap_risk", create=True, return_value=True) as risk:
        picked, taps = browse()
    assert picked.reason == "garage_card_blocked" and not taps
    seen, card, point = risk.call_args.args
    assert seen.page == "daily_event_garage" and (card.fuel, card.capacity) == (0, 5)
    assert point == (256, 322) and risk.call_args.kwargs == {"size": (90, 56)}


def test_welfare_does_not_retry_unconfirmed_input():
    g = Gallery()
    tap = Mock(return_value=False)
    claims = flow.DailyClaims()
    with pytest.raises(RuntimeError, match="点击未确认"):
        routine.sweep_daily_rewards(ROOT, VEHICLES, g.capture, tap, session=claims, clock=g.clock.monotonic)
    assert tap.call_count == 1 and not claims.entries and not claims.claimed
