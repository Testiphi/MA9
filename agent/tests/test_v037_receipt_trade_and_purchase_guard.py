"""Post-race trade receipts and adversarial purchase overlays, with no device transport."""
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS

import cv2
import numpy as np
import pytest

from engine_kit import VirtualClock
from ma9_agent.engine import daily_event_flow as daily
from ma9_agent.engine import common_pages, overlay_pages
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Verdict
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import dismiss_purchase
from ma9_agent.engine.screen_risk import token_receipt_veto
from ma9_agent.viewport import capture_canvas
from popup_fixtures import paint_close
from test_engine_pages import trade_card
from test_v026_track2_risk_overlay import review, word
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
IMAGE = next((p / "debug/codex_pipeline/runs/v036_wave1/mumu_v037_receipt_trade_lead.png"
              for p in (ROOT, *ROOT.parents) if (p / "debug/codex_pipeline").is_dir()), None)
MODES = ("daily.loot", "daily.hunt", "daily.cups")
CATALOG = DEFAULT_REGISTRY.catalog_for(MODES, root=ROOT)


def check_receipt(seen):
    assert (seen.page, seen.risk.level) == ("receipt", Risk.CLEAR), (seen.note, seen.raw)
    assert set(seen.read.controls) == {"继续"}
    assert review(seen, "继续", Effect.CONTINUE) == Verdict.SENT


def test_onnx_post_race_receipt_in_approach():
    assert IMAGE and IMAGE.is_file()
    ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr")))
    catalog = DEFAULT_REGISTRY.catalog_for(MODES, root=ROOT, read_part=ocr,
        read_line=lambda f, r, *, model="": ocr(f, r, only_rec=True, model=model))
    frame, _ = capture_canvas(cv2.imdecode(np.fromfile(IMAGE, np.uint8), cv2.IMREAD_COLOR))
    rows = tuple(ocr(frame))
    seen = catalog.read(Observation(1, 0., frame, rows))
    assert "£" in seen.raw.words and "价格" in seen.raw.words
    check_receipt(seen)
    assert len(seen.read.explained) == 4
    clock, taps = VirtualClock(), []
    observer = Observer(lambda: clock.sleep(.2) or frame, lambda _: rows, catalog, clock, lambda: bool(taps))
    gateway = Gateway(observer, lambda x, y: taps.append((x, y)) or True, StartLedger(None, clock.wall))
    engine = daily.Engine(daily.HUNT_EVENT_CHART, gateway, clock)
    outcome = engine.run("daily.hunt", daily.HuntRound(NS()))
    assert (outcome.state, outcome.result) == ("approach", "stopped"), outcome
    assert taps == [seen.read.controls["继续"].point]


def card():
    frame, rows = trade_card()
    frame[494:514, 600:680] = (83, 0, 235)
    return frame, [*rows[:-2], word("交易价格:", 640, 504, 80), word("£10", 640, 528, 50)]


@pytest.fixture(scope="module")
def pass_frame():
    path = IMAGE.parents[1] / "v037_wave1/mumu_v037_mixed_token_trade_receipt.png"
    frame, _ = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR))
    ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr")))
    return Observation(1, 0., frame, tuple(ocr(frame)))


def test_onnx_pass_level_34_only_dismisses_verified_cross(pass_frame):
    seen = CATALOG.read(pass_frame)
    assert seen.page == "purchase" and seen.spec.hazard and "购买" in seen.risk.words
    assert seen.facts["reason"] == "season_pass_unlock_needs_verification"
    assert set(seen.read.controls) == {"X"}
    point = seen.read.controls["X"].point
    assert point == pytest.approx((1115, 141), abs=3)
    action = dismiss_purchase(NS(streak=3), seen)
    assert (action.control, action.effect) == ("X", Effect.DISMISS)
    assert review(seen, "X", Effect.DISMISS) == Verdict.SENT
    assert review(seen, "X", Effect.CONTINUE) == Verdict.VETO
    for label in ("购买赛季通行证", "领取", "继续"):
        assert review(seen, label, Effect.DISMISS) != Verdict.SENT
    clock, taps = VirtualClock(), []
    obs = Observer(lambda: clock.sleep(.2) or pass_frame.frame, lambda _: pass_frame.rows,
                   CATALOG, clock, lambda: False)
    gateway = Gateway(obs, lambda x, y: taps.append((x, y)) or True, StartLedger(None, clock.wall))
    gateway.look()
    assert gateway.press(action.control, action.effect).verdict == Verdict.SENT
    assert taps == [point]


@pytest.mark.parametrize("label", ["£9.99", "￥10", "元", "円", "确认", "取消", "价格", "售价", "花费", "购买"])
def test_pass_residual_payment_cues_block_even_weak_unlocated_rows(pass_frame, label):
    obs = replace(pass_frame, rows=(*pass_frame.rows, dict(text=label, confidence=.01)))
    assert not overlay_pages.purchase(obs).controls


def test_pass_cross_must_agree_with_popup(pass_frame, monkeypatch):
    popup = overlay_pages._popup(pass_frame)
    monkeypatch.setattr(overlay_pages, "_popup", lambda _: replace(popup, target=(900, 560)))
    assert not overlay_pages.purchase(replace(pass_frame)).controls


def mixed_receipt(quantity="15", amount="£10"):
    frame, rows = card()
    rows[-1] = dict(rows[-1], text=amount)
    frame[248:430, 280:466] = (185, 90, 20)
    title = dict(word("蓝币", 420, 224), confidence=.48)
    value = word(quantity, 340, 455) if quantity.isdecimal() else word(quantity, 410, 249)
    return frame, [*rows, title, dict(value, confidence=.75)]


@pytest.mark.parametrize("quantity", ["15", "x15", "X15", "×15"])
@pytest.mark.parametrize("amount", ["10", "T10", "£10", "£1,250"])
def test_cups_mixed_receipt(quantity, amount):
    frame, rows = mixed_receipt(quantity, amount)
    obs = Observation(1, 0., frame, tuple(rows))
    assert overlay_pages.purchase(obs) is None
    seen = CATALOG.read(obs)
    check_receipt(seen)
    assert common_pages._token_titles(obs) == (rows[-2],)
    assert seen.read.explained == (rows[-2], rows[-4], rows[-3])
    assert not token_receipt_veto(obs, seen.read.controls["继续"], ())


@pytest.mark.parametrize("price", ["£30", "6.00", "澳门币30", "选购"])
def test_verified_badge_cannot_explain_another_price(price):
    frame, rows = mixed_receipt()
    obs = Observation(1, 0., frame, (*rows, word(price, 930, 480)))
    assert not common_pages.receipt(obs)
    assert review(CATALOG.read(obs), "继续", Effect.CONTINUE) != Verdict.SENT


@pytest.mark.parametrize("case", ["no blue", "missing", "ambiguous", "使用", "footer", "weak", "noise",
                                  "solid red", "no T", "price", "blue spend", "confirm"])
def test_mixed_card_proof_cannot_hide_other_risks(case):
    frame, rows = mixed_receipt()
    if case == "no blue":
        frame[248:430, 280:466] = (35, 35, 235)
    elif case == "missing":
        rows.pop()
    elif case == "ambiguous":
        rows.append(word("x15", 410, 249))
    elif case == "使用":
        rows.append(word("使用", 350, 224))
    elif case == "footer":
        rows.append(word("蓝币", 340, 600))
    elif case == "weak":
        rows[-2] = dict(rows[-2], confidence=.39)
    elif case == "noise":
        rows[-1] = dict(rows[-1], confidence=.74)
    elif case in {"solid red", "no T"}:
        frame[521:536, 620:635] = (55, 30, 240) if case == "solid red" else 0
    else:
        text = {"price": "£9.99", "blue spend": "花费蓝币", "confirm": "确认"}[case]
        rows.append(word(text, 930, 480))
    obs = Observation(1, 0., frame, tuple(rows))
    seen = CATALOG.read(obs)
    assert seen.page == "purchase" and seen.spec.hazard
    assert review(seen, "继续", Effect.CONTINUE) != Verdict.SENT


@pytest.mark.parametrize("split", [False, True])
def test_single_maxed_blueprint_stops_hunt(split):
    frame, rows = card()
    if split:
        rows[-2:] = [word("交易", 624, 504, 32), word("价格：", 656, 504, 34),
                     word("£", 627, 528, 17), word("1,250", 659, 528, 44)]
    seen = CATALOG.read(Observation(1, 0., frame, tuple(rows)))
    check_receipt(seen)
    assert seen.read.explained == tuple(rows[-(4 if split else 2):])
    port = NS(hunt_session=True, ticket_refiller=object())
    run = NS(memo=daily.HuntRound(port), race=NS(certain=True))
    daily.HUNT_EVENT_CHART.states["settle"].on[seen.page](run, seen)
    assert run.memo.result["hunt_blueprint_maxed"] is True
    assert port.ticket_refiller is None


@pytest.mark.parametrize("case", ["£9.99", "£1,25", "no T", "price", "no pill", "no blueprint", "no header",
                                  "alone", "orphan", "offset", "blue", "buttons", "pink X", "white X", "edge X",
                                  "购买", "确认", "蓝币", "价格"])
def test_purchase_retains_ownership(case):
    frame, rows = card()
    if case.startswith("£"):
        rows[-1] = dict(rows[-1], text=case)
    elif case == "no T":
        frame[518:540, 610:640] = 0
    elif case == "price":
        rows[-2] = dict(rows[-2], text="价格:")
        frame[490:540, 595:685] = 0
    elif case == "no pill":
        frame[494:514, 600:680] = 0
    elif case == "no blueprint":
        rows = [r for r in rows if r["text"] != "图纸"]
    elif case == "no header":
        rows = [r for r in rows if r["text"] not in {"稀有卡牌", "x1"}]
    elif case == "alone":
        rows = rows[-1:]
    elif case == "orphan":
        rows.append(word("£10", 920, 435))
    elif case == "offset":
        rows[-1] = word("£10", 600, 528)
    elif case == "blue":
        frame[522:536, 648:660] = (240, 115, 15)
    elif case == "buttons":
        frame[550:600, 245:485] = 245
        frame[550:600, 795:1035] = (30, 220, 180)
    elif case == "pink X":
        paint_close(frame, 1100, 140)
    elif case == "edge X":
        paint_close(frame, 1210, 48)
    elif case == "white X":
        for dy in (-12, 12):
            cv2.line(frame, (1088, 140-dy), (1112, 140+dy), (255,)*3, 4)
    else:
        rows.append(word(case, 910, 450))
    seen = CATALOG.read(Observation(1, 0., frame, tuple(rows)))
    assert seen.page == "purchase" and seen.spec.hazard, (seen.note, seen.page, seen.facts)
    assert review(seen, "继续", Effect.CONTINUE) != Verdict.SENT
