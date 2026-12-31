"""K60 replay and zero-spend settlement checks. All taps end at an in-memory recorder."""
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from engine_kit import VirtualClock
from ma9_agent.engine import bridge, common_pages, pass_free_refill
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Verdict
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import RESULTS
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, read_roi_batch
from ma9_agent.engine.weekend_pages import clean_triple_free_claim, triple_offer, triple_offer_decision
from ma9_agent.viewport import capture_canvas
from test_v026_track2_risk_overlay import review, word
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
IMAGE = Path(os.getenv("MA9_K60_RECEIPT", Path.home() / ".gemini/antigravity/brain"
                       / "c00d57bb-82cc-4296-9465-d3e215d37bcb/.user_uploaded/media_1798682422156_579cf9b7.jpg"))
CATALOG = DEFAULT_REGISTRY.catalog_for(("classic",), root=ROOT)


def test_k60_onnx_receipt():
    if not IMAGE.is_file():
        pytest.skip("set MA9_K60_RECEIPT to the K60 award screenshot")
    frame, _ = capture_canvas(cv2.imdecode(np.fromfile(IMAGE, np.uint8), cv2.IMREAD_COLOR))
    ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr")))
    cat = DEFAULT_REGISTRY.catalog_for(("classic",), root=ROOT, read_part=ocr,
        read_line=lambda f, r, *, model="": ocr(f, r, only_rec=True, model=model))
    clock, taps = VirtualClock(), []
    reader = Observer(lambda: frame, ocr, cat, clock, lambda: False, roi_provider=DEFAULT_ROI_PROVIDER,
                      batch_roi=lambda f, rects: read_roi_batch(ocr, f, rects))
    gate = Gateway(reader, lambda x, y: taps.append((x, y)) or True, StartLedger(None, clock.wall))
    for probe in (False, True):
        reader.invalidate_cache()
        reader.set_probe_pages(("receipt",) if probe else ())
        seen = gate.look(force_full=not probe)
        assert (seen.page, seen.risk.level) == ("receipt", Risk.CLEAR), seen.note
        assert set(seen.read.controls) == {"继续"}
        if not probe:
            assert seen.obs.has("史诗卡牌", "进口零件", "X1")
            assert "确认" in seen.raw.words
        assert gate.review("继续", Effect.CONTINUE).verdict == Verdict.SENT
    assert gate.press("继续", Effect.CONTINUE).verdict == Verdict.SENT
    assert taps == [seen.read.controls["继续"].point] and taps[0][0] > .86*frame.shape[1]
    # A weak exit caption still needs independent line OCR. Missing card proof must not win a conflict.
    weak = tuple(dict(r, confidence=.67) if r["text"] == "继续" else r for r in seen.obs.rows)
    assert review(cat.read(replace(seen.obs, rows=weak)), "继续", Effect.CONTINUE) == Verdict.SENT
    for blocked in (tuple(r for r in weak if r["text"] != "进口零件"),
                    (*weak, word("确认购买", 800, 320)), (*weak, word("车辆选择", 180, 120))):
        assert review(cat.read(replace(seen.obs, rows=blocked)), "继续", Effect.CONTINUE) != Verdict.SENT


@pytest.mark.parametrize("width", [1280, 1600, 1680])
@pytest.mark.parametrize("tier", ["史诗", "稀有", "普通"])
@pytest.mark.parametrize("award", ["进口零件", "图纸"])
def test_single_card(width, tier, award):
    f = np.full((720, width, 3), 24, np.uint8)
    mid, x = width//2, width-160
    f[605:685, x-105:x+105] = 248
    rows = (word("第7局·正在确认结算奖励...·测算中", 350, 19, 280),
            word("恭喜！", mid, 52), word("你获得了这些奖励", mid, 101, 218),
            word(tier+"卡牌", mid, 152), word(award, mid+84, 196),
            word("×12", mid+88, 229), word("继续", x, 644))
    obs = Observation(1, 0., f, rows)
    seen = CATALOG.read(obs)
    assert (seen.page, seen.risk.level) == ("receipt", Risk.CLEAR)
    assert review(seen, "继续", Effect.CONTINUE) == Verdict.SENT
    unsafe = CATALOG.read(replace(obs, rows=(*rows, word("确认购买", mid, 350))))
    assert review(unsafe, "继续", Effect.CONTINUE) != Verdict.SENT


def offer_frame(color=(16, 245, 173)):
    f = np.full((720, 1280, 3), 24, np.uint8)
    f[484:556, 970:1210] = color
    f[614:686, 965:1205] = 245
    rows = (word("比赛奖励", 360, 80), word("总金币", 130, 495), word("5,600", 130, 555),
            word("立刻获得三倍", 635, 235), word("X3", 570, 520), word("16,800", 760, 520),
            word("免费", 1090, 520), word("错失机会", 1085, 650, 110))
    return Observation(1, 0., f, rows)


def run_for_offer(enabled=True):
    return NS(memo=NS(port=NS(options={"allow_pass_free_refill": enabled})), purse=NS(blue_dropped=False), race=None)


@pytest.mark.parametrize("color", [(16, 245, 173), (10, 202, 255)])
def test_once_only_claim_through_gateway(color):
    obs, clock, taps = offer_frame(color), VirtualClock(), []
    reader = Observer(lambda: obs.frame, lambda _: obs.rows, CATALOG, clock, lambda: False)
    gate = Gateway(reader, lambda x, y: taps.append((x, y)) or True, StartLedger(None, clock.wall))
    run = run_for_offer()
    embedded = common_pages.offer(obs)
    assert "免费三倍" in embedded.controls
    for expected in ("免费三倍", "错失机会"):
        seen = gate.look()
        assert seen.page == "triple_offer", seen.note
        action = RESULTS[seen.page](run, seen)
        assert action.control == expected
        sent = gate.press(action.control, action.effect)
        assert sent.verdict == Verdict.SENT, sent
        if action.on_dispatch:
            action.on_dispatch(sent.checked_facts, True)
    assert taps == [(1090, 520), (1085, 650)]


def test_local_probe_cannot_hide_an_ad_outside_the_crop():
    obs, run = offer_frame(), run_for_offer()
    reader = Observer(lambda: obs.frame, lambda _: [*obs.rows, word("观看广告", 200, 200)], CATALOG,
                      VirtualClock(), lambda: False, roi_provider=DEFAULT_ROI_PROVIDER, batch_roi=lambda *_: obs.rows)
    reader.set_probe_pages(("triple_offer",))
    run.memo.port.host = NS(observer=reader)
    candidate = reader.look()
    assert reader.last_roi_mode == "roi"
    assert triple_offer_decision(run, candidate).reason == "verify_triple_full_frame"
    checked = reader.look()
    assert reader.last_roi_mode == "full"
    assert triple_offer_decision(run, checked).control == "错失机会"


@pytest.mark.parametrize("reason", ["disabled", "drop", "reused", "partial", "weak", "white", "blue", "price",
                                    "missing", "triangle", "duplicate", "unlocated", "观看广告", "视频", "AD", "watch",
                                    "▶", "▷", "►", "▸"])
def test_unverified_triple_declines(reason):
    obs = offer_frame()
    run = run_for_offer(reason != "disabled")
    rows = list(obs.rows)
    if reason == "drop":
        run.purse.blue_dropped = True
    elif reason == "reused":
        obs = replace(obs, ocr_reused=True)
    elif reason == "partial":
        obs = replace(obs, complete=False)
    elif reason == "weak":
        rows[-2] = dict(rows[-2], confidence=.91)
    elif reason == "white":
        obs.frame[484:556, 970:1210] = 255
    elif reason == "blue":
        obs.frame[501, 1003] = (230, 120, 15)
    elif reason in ("price", "duplicate"):
        rows.append(word("30" if reason == "price" else "免费", 1160, 520, 30))
    elif reason == "missing":
        del rows[-3]
    elif reason == "unlocated":
        rows.append(dict(text="30", confidence=.95))
    elif reason == "triangle":
        cv2.fillConvexPoly(obs.frame, np.int32([(900, 220), (900, 256), (930, 238)]), (255,)*3)
    elif reason != "disabled":
        rows.append(word(reason, 900, 240))
    obs = replace(obs, rows=tuple(rows))
    read = triple_offer(obs)
    assert triple_offer_decision(run, NS(obs=obs, read=read, facts=read.facts)).control == "错失机会"
    if reason not in ("disabled", "drop"):
        assert clean_triple_free_claim(obs) is None


@pytest.mark.parametrize("mode,value,expected", [("race", True, True), ("race", False, False),
                                                 ("preview", True, False), ("race", 1, False)])
@pytest.mark.parametrize("event", ["classic", "trial"])
def test_android_pass_options(mode, value, expected, event):
    assert {"cup_grades", "cups_continue_for_packs", "sandbag_mode", "finish_at_three"} <= set(bridge.ANDROID_UI_OPTIONS)
    opts = dict(event=event, mode=mode, allow_pass_free_refill=value)
    with patch.object(bridge, "execute_bridged_job", side_effect=StopIteration) as execute, pytest.raises(StopIteration):
        bridge.run_android_bridged_task(Mock(context=NS()), "multiplayer", opts, 0., Mock())
    args = execute.call_args.kwargs
    assert args["selection_options"]["allow_pass_free_refill"] is expected
    with (patch.object(bridge, "ClassicHost", return_value=NS(advance_fuel=Mock())),
          patch.object(bridge, "SeriesHost", return_value=NS()), patch.object(bridge, "MultiplayerJob")):
        port, _, _ = bridge._build_mode_job(NS(), Mock(), {}, mode_key=args["mode_key"], preview=args["preview"],
            goal=args["goal"], use_default_series_goal=False, protect_rating=False, strategy_override=None,
            selection_options=args["selection_options"], daily_options=None, daily_event_arg=None, allow_weak=False,
            cycle=None, require_post_lobby=False, on_loot_progress=None)
    assert pass_free_refill.enabled(port) is expected
