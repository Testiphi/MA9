"""Expired daily rankings, gallery pulses and handoff to live cups."""
from dataclasses import replace
import os
from pathlib import Path
from types import SimpleNamespace as NS

import cv2
import numpy as np
import pytest

from engine_kit import Rig, Screen, spec
from test_engine_rank_claim_hub import ROOT, extra, ranking, row, stamp, without
from test_rank_claim_gallery import _gallery, _mark
from test_v038_daily_claim_cleanup_and_solo_compat import Gallery, club, cup_port
from ma9_agent import daily_routine
from ma9_agent.daily_event_screen import Goal
from ma9_agent.engine.car_picker import PickerResult, PickerStatus
from ma9_agent.engine import daily_event_flow as flow, daily_event_pages as pages
from ma9_agent.engine.evidence import Observation, PageRead, Risk, Tracker
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.rank_claim_hub import DailyClaims, flashing_claim
from ma9_agent.viewport import capture_canvas
from tools.replay_android_ocr import AndroidReplayOcr


def closed(label="领取奖励", *, title="D级杯", ended="赛事已结束"):
    rows = [row(title, 135, 144, 112), row("单人奖励", 805, 200, 98),
            row("排名奖励", 1092, 201), row("排行榜", 180, 661), row("金币", 1010, 426),
            row("传奇通行证持有者将自动领取未领取的奖励", 421, 655, 346)]
    if ended:
        rows.append(row(ended, 142, 196, 128))
    obs = replace(club(False), rows=tuple(rows))
    if label:
        obs.frame[625:685, 996:1204] = (8, 248, 174)
        obs = extra(obs, row(label, 1100, 655, 46 if label == "领取" else 95, 25))
    return obs


def test_onnx_flash_stays_in_gallery_then_lime_claim():
    path = Path(r"E:\hzz\work\MA9\debug\codex_pipeline\runs\v038_wave1\v038_gallery_check.png")
    frame = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), 1))[0]
    rows = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", Path(__file__).resolve().parents[2] / "assets/resource/model/ocr")))(frame)
    white = Observation(1, 0., frame, tuple(rows))
    assert "D级杯" in white.text and "03天14小时" in white.text
    assert abs(flashing_claim(white)-640) < 3
    # The full frame has an unverified refill prompt. Keep that veto, and
    # replay the lit / unlit phases without the prompt for the positive path.
    assert "补充:" in white.text
    raw_rows = white.rows
    white = replace(white, rows=tuple(r for r in raw_rows if r["text"] != "补充:"))
    port, catalog = cup_port()
    # Only the white phase is captured. Reconstruct the lit label on the same strip.
    lit = extra(replace(white, frame=frame.copy()), row("领取", 640, 670, 44, 24))
    lit.frame[650:688, 545:735] = (8, 248, 174)
    claims, tracker = DailyClaims(), Tracker()
    with flow.daily_reward_controls(port, claims):
        raw_lit = replace(lit, rows=(*raw_rows, lit.rows[-1]))
        assert "领取结算入口" not in catalog.read(raw_lit).read.controls
        for i, obs in enumerate((white, lit, white, lit, lit), 1):
            seen = catalog.read(replace(obs, seq=i, at=.3*i))
            assert seen.page == "daily_gallery" and tracker.push(seen) == i
            assert ("领取结算入口" in seen.read.controls) == (obs is lit)
            if i == 1:
                assert claims.wait_for_flash(seen, None)
                assert not claims.wait_for_flash(seen, None)
        assert claims.action(seen) == "领取结算入口"
        claims.dispatched("领取结算入口", seen.facts, 2.)
        assert "领取结算入口" not in catalog.read(lit).read.controls


@pytest.mark.parametrize("label", ["领取", "领取奖励"])
@pytest.mark.parametrize("ended", ["赛事已结束", "最终排名", ""])
def test_catalog_prefers_real_footer_over_solo_and_static_pass(label, ended):
    port, catalog = cup_port()
    claims = DailyClaims()
    original = dict(catalog.pages)
    with flow.daily_reward_controls(port, claims):
        seen = catalog.read(closed(label, ended=ended))
        assert seen.page == "ended_daily_reward_hub" and seen.risk.level == Risk.CLEAR
        assert not seen.facts.get("pass_locked") and "单人奖励" not in seen.read.controls
        key = claims.action(seen)
        assert key == "领取排名奖励" and seen.read.controls[key].label == label
        assert seen.read.controls[key].point == (1100, 655)
        claims.dispatched(key, seen.facts, 1.)
        assert claims.action(seen) is None
        assert claims.action(catalog.read(closed(None))) == "返回"
    assert catalog.pages == original


def test_ranked_timed_event_and_empty_shell():
    port, catalog = cup_port()
    with flow.daily_reward_controls(port, DailyClaims()):
        event = catalog.read(closed(title="限时挑战"))
        assert event.page == "ended_daily_reward_hub" and DailyClaims().action(event) == "领取排名奖励"
        shell = catalog.read(closed(None, ended=""))
        claims = DailyClaims()
        claims.dispatched("领取结算入口", {"claim_slot": 640}, 0.)
        assert claims.action(shell) == "返回"
        claims.dispatched("返回", {}, 1.)
        base = PageRead(("gallery",))
        assert claims.gallery(base, pages.gallery_claim(_mark(_gallery()))) is base


@pytest.mark.parametrize("timer", ["剩余时间", "2天", "3小时", "19分钟", "cost_one", "cost_two"])
def test_live_cup_keeps_solo_tab(timer):
    obs = closed(None, title="C级杯", ended="")
    if timer.startswith("cost"):
        stamp(obs.frame, timer, 244, 176)
    else:
        obs = extra(obs, row(timer, 154, 198, 105))
    port, catalog = cup_port()
    with flow.daily_reward_controls(port, DailyClaims()):
        seen = catalog.read(obs)
        assert seen.page == "daily_cups_hub" and "单人奖励" in seen.read.controls
        assert not pages.ended_daily_reward_hub(obs, root=ROOT)


@pytest.mark.parametrize("danger", ["5", "¥30", "购买通行证", "购买", "蓝币", "token", "duplicate", "dim"])
def test_price_or_ambiguous_claim_never_grants_input(danger):
    obs = closed()
    if danger == "token":
        obs.frame[652:658, 1172:1178] = (240, 128, 20)
    elif danger == "dim":
        obs.frame[625:685, 996:1204] //= 2
    elif danger == "duplicate":
        obs = extra(obs, row("领取", 405, 376))
    else:
        obs = extra(obs, row(danger, 1174, 655, score=.12))
    port, catalog = cup_port()
    with flow.daily_reward_controls(port, DailyClaims()):
        seen = catalog.read(obs)
        assert not pages.ended_daily_reward_hub(obs, root=ROOT)
        assert seen.page != "notice"
        assert not seen.read or not {"领取排名奖励", "单人奖励"} & seen.read.controls.keys()


@pytest.mark.parametrize("lime", [False, True])
def test_personal_standing_with_pass_caption_and_token_button_veto(lime):
    notes = [w for w in closed().rows if w["text"] == "单人奖励" or "通行证" in w["text"] or "已结束" in w["text"]]
    obs = extra(ranking(), *notes)
    if lime:
        obs.frame[625:692, 995:1205] = (10, 244, 177)
        obs = extra(without(obs, "领取"), row("领取奖励", 1100, 658, 96, 26))
    port, catalog = cup_port()
    with flow.daily_reward_controls(port, DailyClaims()):
        seen = catalog.read(obs)
        assert seen.page == "ended_daily_reward_hub" and seen.facts["prize"].tokens == 150
        unsafe = replace(obs, frame=obs.frame.copy())
        unsafe.frame[661, 1140] = (240, 128, 20)
        assert not pages.ended_daily_reward_hub(unsafe, root=ROOT)


def test_ended_heading_and_timer_on_other_card():
    obs = extra(_mark(_gallery()), row("赛事已结束", 156, 144, 140), row("03天14小时", 903, 489, 116))
    assert "领取结算入口" in pages.gallery_claim(obs).controls
    assert pages.gallery_claim(extra(obs, row("30分钟", 640, 492))) is None


def test_preview_next_visible_card_and_bound_visits():
    claims = DailyClaims()
    base = PageRead(("gallery",))
    strip = _mark(_mark(_gallery()), x=900, selected=False)
    claim = pages.gallery_claim(strip, preview=True)
    first = claims.gallery(base, claim)
    claims.dispatched("领取结算入口", first.facts, 0.)
    second = claims.gallery(base, claim)
    assert second.controls["预览结算卡"].point == (900, 572)
    claims.dispatched("预览结算卡", second.facts, 1.)
    assert claims.gallery(base, claim) is base
    for x in (900, 420):
        entry = claims.gallery(base, pages.gallery_claim(_mark(_gallery(), x=x)))
        claims.dispatched("领取结算入口", entry.facts, 2.)
    assert claims.entries == 3
    assert claims.gallery(base, pages.gallery_claim(_mark(_gallery(), x=180))) is base


def test_credits_share_closed_reader_and_return_without_reopening():
    g = Gallery()
    g.views = [_mark(_gallery()), closed(), closed(None), _mark(_gallery())]
    assert daily_routine.sweep_daily_rewards(ROOT, (), g.capture, g.tap, clock=g.clock.monotonic)
    assert g.actions == ["领取结算入口", "领取排名奖励", "返回"]


def test_d_claim_reveal_trade_receipt_removed_then_live_c_solo():
    wallet = dict(blue_tokens=500, coins=900)
    screens = [
        Screen("daily_gallery", dict(wallet, gallery_claim=True, claim_slot=640), buttons=("领取#领取结算入口",)),
        Screen("ended_daily_reward_hub", wallet, buttons=("单人奖励", "领取奖励#领取排名奖励", "返回")),
        Screen("reveal", buttons=("点击任意位置跳过#跳过",)),
        Screen("receipt", buttons=("继续",)),
        Screen("receipt", dict(trade_coins=100), buttons=("继续",)),
        Screen("daily_gallery", wallet, buttons=("进入#赛事入口",)),
        Screen("daily_cups_hub", dict(wallet, grade="C", ranking_tab=True), buttons=("单人奖励",)),
        Screen("daily_cups_hub", dict(wallet, grade="C", ticket_cost=1, tickets=2,
                                      goals=(Goal("J50", 1, 2, 10),)), buttons=("比赛#选车",)),
        Screen("daily_event_garage", buttons=("返回",)),
    ]
    specs = DEFAULT_REGISTRY.catalog_for(("daily.cups",)).pages.values()
    sent = []
    def tap(x, y):
        sent.append((x, y))
        return True
    rig = Rig([spec(p.name, modal=p.modal, hazard=p.hazard) for p in specs], lambda: screens[len(sent)], tap)
    try:
        def choose(run, grade, pending):
            assert grade == "C" and pending == ("J50",)
            return PickerResult(PickerStatus.EMPTY, "no_car_with_fuel")
        job = flow.CupsEventJob(rig.gateway, rig.clock, NS(choose=choose), journal=rig.journal, target_grade="C")
        result = job.run()
        assert rig.taps == ["领取#领取结算入口", "领取奖励#领取排名奖励", "点击任意位置跳过#跳过",
                            "继续", "继续", "进入#赛事入口", "单人奖励", "比赛#选车"], (result, rig.events[-8:])
        assert result.result == "empty" and result.facts["grade"] == "C"
        assert job.claims.entries == job.claims.claimed == 1 and not rig.ledger.in_flight
    finally:
        rig.close()
