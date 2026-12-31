"""Real sign-in reward replay. Both click paths end at an in-memory recorder."""
from dataclasses import replace
import os
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np
import pytest

from engine_kit import VirtualClock
from ma9_agent import common_popups as pop, screen_risk
from ma9_agent.engine import daily_event_flow as daily, loot_flow, mp_flow
from ma9_agent.engine.chart import Engine
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Verdict
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, read_roi_batch
from ma9_agent.engine.screen_risk import token_awards, token_receipt_veto
from ma9_agent.viewport import capture_canvas, layout_of_frame
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
IMAGE = next((p / "debug/codex_pipeline/runs/v0311_wave1/newyear_signin_reward.jpg"
              for p in (ROOT, *ROOT.parents) if (p / "debug/codex_pipeline").is_dir()), None)
ROUNDS = {"daily.credits": daily.CreditsRound, "daily.loot": loot_flow.LootRound, "daily.condition": daily.ConditionRound,
          "daily.hunt": daily.HuntRound, "daily.hunt_native": daily.HuntRound, "daily.cups": daily.CupsRound}


@pytest.fixture(scope="module")
def ocr():
    return AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr")))


@pytest.fixture(scope="module")
def reward(ocr):
    path = Path(os.getenv("MA9_NEWYEAR_SIGNIN_IMAGE", str(IMAGE)))
    if not path.is_file():
        pytest.skip("set MA9_NEWYEAR_SIGNIN_IMAGE to the original reward screenshot")
    frame, _ = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR))
    return Observation(1, 0., frame, tuple(ocr(frame)))


def check_contact(frame, point):
    layout = layout_of_frame(frame)
    x, y = layout.canvas_point_to_raw(point)
    assert .84 < x/layout.raw_width < .96 and .85 < y/layout.raw_height < .95
    # Check the actual white button around the dark caption, not only the quadrant.
    w, h = round(.058*layout.canvas_width), round(.032*layout.canvas_height)
    x, y = point
    assert (frame[y-h:y+h, x-w:x+w].min(axis=2) > 205).mean() > .65


def make_gate(obs, catalog):
    clock, taps = VirtualClock(), []
    observer = Observer(lambda: clock.sleep(.2) or obs.frame, lambda _: obs.rows, catalog, clock,
                        lambda: bool(taps) or clock.monotonic() > 6)
    gate = Gateway(observer, lambda x, y: taps.append((x, y)) or True, StartLedger(None, clock.wall))
    return gate, clock, taps


def test_onnx_earned_token_pair(reward):
    assert reward.has("恭喜", "获得了这些奖励", "蓝币", "88,888", "继续")
    assert screen_risk.risk_words(reward.rows) == ("蓝币",)
    assert [(t.text, v.text) for t, v in token_awards(reward)] == [("蓝币", "88")]
    seen = DEFAULT_REGISTRY.catalog_for(root=ROOT).read(reward)
    assert seen.raw.level == Risk.NOUN and seen.risk.level == Risk.CLEAR
    assert not token_receipt_veto(reward, seen.read.controls["继续"], ())


@pytest.mark.parametrize("plugin", DEFAULT_REGISTRY.plugins(), ids=lambda p: p.key)
def test_each_chart_dismisses_once(reward, plugin):
    catalog = DEFAULT_REGISTRY.catalog_for((plugin.key,), root=ROOT)
    seen = catalog.read(reward)
    assert (seen.page, seen.risk.level) == ("receipt", Risk.CLEAR), seen.note
    assert set(seen.read.controls) == {"继续"}
    gate, clock, taps = make_gate(reward, catalog)
    memo = ROUNDS[plugin.key](NS()) if plugin.key in ROUNDS else mp_flow.Round(NS(), mp_flow.Goal())
    outcome = Engine(plugin.chart, gate, clock).run(plugin.key, memo)
    assert outcome.kind == "stopped" and not gate.ledger.entries
    assert taps == [seen.read.controls["继续"].point]
    check_contact(reward.frame, taps[0])


def test_onnx_live_roi_and_fresh_full_review(reward, ocr):
    catalog = DEFAULT_REGISTRY.catalog_for(("classic",), root=ROOT, read_part=ocr,
        read_line=lambda f, r, *, model="": ocr(f, r, only_rec=True, model=model))
    clock, taps = VirtualClock(), []
    reader = Observer(lambda: reward.frame, ocr, catalog, clock, lambda: False,
                      roi_provider=DEFAULT_ROI_PROVIDER, batch_roi=lambda f, rects: read_roi_batch(ocr, f, rects))
    gate = Gateway(reader, lambda x, y: taps.append((x, y)) or True, StartLedger(None, clock.wall))
    reader.set_probe_pages(("receipt",))
    for full in (False, True):
        seen = gate.look(force_full=full)
        assert (seen.page, seen.risk.level) == ("receipt", Risk.CLEAR)
        assert gate.review("继续", Effect.CONTINUE).verdict == Verdict.SENT
    assert gate.press("继续", Effect.CONTINUE).verdict == Verdict.SENT
    assert len(taps) == 1
    check_contact(reward.frame, taps[0])


def legacy(obs, second=None):
    samples = iter((obs, second or obs))
    ctx = NS(tasker=NS(stopping=False))
    with patch.object(pop, "click", return_value=True) as click:
        result = pop.dismiss_common_popups(ctx, max_rounds=1, stop_on_spend=True, allow_settlement=True,
            capture_fn=lambda _: obs.frame, ocr_fn=lambda *_: list(next(samples).rows), sleep=lambda _: None)
    return result, [call.args[1:] for call in click.call_args_list]


@pytest.mark.parametrize("hide_card", [False, True])
def test_legacy_rechecks_and_clicks_without_vehicle_identity(reward, hide_card):
    if hide_card:
        reward = replace(reward, rows=tuple(row for row in reward.rows
                         if row["text"] not in {"R", "KOENIGSEGG", "CHIMERA", "传奇卡牌", "5/60", "图纸", "x2"}))
    det = pop.classify_common_popup(reward.rows, frame=reward.frame, allow_settlement=True)
    assert det.reason == "settlement_congrats_free_rewards"
    outcome, taps = legacy(reward)
    assert not outcome.aborted and outcome.handled_count == 1 and taps == [det.target]
    check_contact(reward.frame, taps[0])
    catalog = DEFAULT_REGISTRY.catalog_for(root=ROOT)
    gate, _, taps = make_gate(reward, catalog)
    assert gate.look().risk.level == Risk.CLEAR
    assert gate.press("继续", Effect.CONTINUE).verdict == Verdict.SENT and taps == [det.target]


@pytest.mark.parametrize("title", ["恭喜!", "你获得了这些奖励", "获得奖励", "已获得"])
@pytest.mark.parametrize("label", ["继续", "收下", "确定"])
def test_single_heading_and_one_verified_footer(reward, title, label):
    rows = tuple(dict(r, text=title) if "获得了" in r["text"] else dict(r, text=label) if r["text"] == "继续" else r
                 for r in reward.rows if "恭喜" not in r["text"])
    catalog = DEFAULT_REGISTRY.catalog_for(root=ROOT)
    seen = catalog.read(replace(reward, rows=rows))
    assert (seen.page, seen.risk.level) == ("receipt", Risk.CLEAR)
    assert seen.read.controls["继续"].label == label
    check_contact(reward.frame, seen.read.controls["继续"].point)


def assert_blocked(obs):
    gate, _, taps = make_gate(obs, DEFAULT_REGISTRY.catalog_for(root=ROOT))
    gate.look()
    assert gate.press("继续", Effect.CONTINUE).verdict != Verdict.SENT and not taps
    assert not legacy(obs)[1]


@pytest.mark.parametrize("cue", ["确认花费88蓝币购买", "购买", "花费", "补充", "刷新", "解锁", "支付", "￥6", "元"])
def test_spending_never_becomes_a_reward(reward, cue):
    h, w = reward.frame.shape[:2]
    sale = dict(text=cue, confidence=.99, box=[round(.4*w), round(.4*h), round(.18*w), round(.05*h)])
    bad = replace(reward, rows=(*reward.rows, sale))
    assert_blocked(bad)
    assert not legacy(reward, bad)[1]


@pytest.mark.parametrize("icon,price", [(True, False), (False, True), (True, True)])
def test_price_on_white_button_blocks_even_when_ocr_misses_icon(reward, icon, price):
    frame, rows = reward.frame.copy(), reward.rows
    h, w = frame.shape[:2]
    x, y, size = round(.845*w), round(.88*h), round(.037*h)
    if icon:
        cv2.rectangle(frame, (x, y), (x+size, y+size), (245, 150, 5), -1)
    if price:
        rows = (*rows, dict(text="88", confidence=.99, box=[x+size, y, size, size]))
    assert_blocked(replace(reward, frame=frame, rows=rows))


def test_unpaired_or_changed_award_cannot_authorize_click(reward):
    assert_blocked(replace(reward, rows=tuple(r for r in reward.rows if r["text"] != "88")))
    changed = replace(reward, rows=tuple(dict(r, text="89") if r["text"] == "88" else r for r in reward.rows))
    assert not legacy(reward, changed)[1]
