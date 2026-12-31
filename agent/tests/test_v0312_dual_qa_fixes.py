"""Wave 3E: dual-device Android ONNX observations and a separate timed port simulation."""
from dataclasses import replace
import os
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from ma9_agent.engine import garage_scan as scan
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gallery_navigation import can_scroll_gallery, gallery_blocked
from ma9_agent.engine.gateway import Effect, Verdict
from ma9_agent.receipt_ocr_risk import RECEIPT_OFFER
from ma9_agent.viewport import capture_canvas
from test_v026_track2_risk_overlay import review
from test_v0312_mp_widescreen_and_garage_scan import replay
from test_v0312_mumu130 import ROOT, AndroidReplayOcr, catalog

REL = Path("debug/codex_pipeline/runs/v0312_wave1")
BASE = next((p/REL for p in (ROOT, *ROOT.parents) if (p/REL).is_dir()), ROOT/REL)
MUMU, TABLET = BASE/"mumu130_final", BASE/"y700_verify"
PRICES = ("人民币 6.00 立即选购", "30（澳门币）", "MOP（30）", "30 [SGD]", "（6）圆", "6 USD", "NT$ 30 选购")


@pytest.fixture(scope="module")
def model():
    if not (MUMU.is_dir() and TABLET.is_dir()):
        pytest.skip("dual QA screenshots not installed")
    return AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT/"assets/resource/model/ocr")))


def capture(model, folder, name):
    frame = capture_canvas(cv2.imdecode(np.fromfile(folder/(name+".png"), np.uint8), 1))[0]
    return Observation(1, 0., frame, tuple(model(frame)))


def inject(obs, cue):
    extra = dict(text=cue, confidence=.08, box=[551, 330, 213, 28])
    return replace(obs, rows=(*obs.rows, extra))


def test_badges_are_not_currency():
    for suffix in "GTB GTR GT3 GT4 GTS GTV GTA AMG BMW KTM".split():
        assert not RECEIPT_OFFER.search("296"+suffix)
    for price in (*PRICES, "30 CHF", "BRL 30", "USD6", "6HKD"):
        assert RECEIPT_OFFER.search(price)


@pytest.mark.parametrize("name", ["creditsFinish", "creditsReceipt", "reconcile"])
def test_ferrari_standings(model, name):
    obs = capture(model, MUMU, name)
    reader = catalog(model, "daily.credits")
    seen = reader.read(obs)
    assert "FERRARI296GTB" in obs.text and seen.page == "solo_result"
    assert seen.risk.level == Risk.CLEAR and "继续" in seen.read.controls
    assert review(seen, "继续", Effect.CONTINUE) == Verdict.SENT
    for cue in PRICES:
        bad = reader.read(inject(obs, cue))
        assert bad.risk.level >= Risk.OFFER and not bad.read.controls, cue


@pytest.mark.parametrize("index", range(3, 11))
def test_tablet_timer_and_poster(model, index):
    obs = capture(model, TABLET, f"live_{index:03d}")
    reader = catalog(model, "daily.loot")
    seen = reader.read(obs)
    assert seen.page == "daily_gallery" and seen.risk.level == Risk.CLEAR
    assert can_scroll_gallery(seen) and not gallery_blocked(seen)
    for cue in ("人民币 6.00 立即选购", "补充:", "30（澳门币）"):
        bad = reader.read(inject(obs, cue))
        assert bad.risk.level >= Risk.OFFER and not can_scroll_gallery(bad) and not bad.read.controls


@pytest.mark.parametrize("folder,name,page,state,actions", [
    (TABLET, "17_retry", "home", "", {"garage": (85, 29)}),
    (TABLET, "18_garage", "home", "", {"garage": (85, 29)}),
    (TABLET, "25_garage", "list", "", {"filter": (1188, 123)}),
    (TABLET, "26_filter", "filter", "off", {"toggle": (337, 223), "apply": (209, 680)}),
    (TABLET, "29_filter_end", "filter", "off", {"toggle": (337, 223)}),
    (MUMU, "scan24", "filter", "on", {"toggle": (337, 212)}),
    (MUMU, "scan26", "filter", "off", {"apply": (209, 604)}),
])
def test_inventory_controls(model, tmp_path, monkeypatch, folder, name, page, state, actions):
    obs = capture(model, folder, name)
    view = scan._safe_view(obs, ROOT)
    assert view and (view.page, view.owned) == (page, state)
    if page == "list":
        cars = scan.processing.effective_catalog(ROOT)[0]["vehicles"]
        assert {c["title"] for c, _ in scan._proofs(obs, cars, "qa").values()} >= {
            "Porsche Boxster 25th", "Nissan Leaf Nismo RC"}
    port = NS(data_root=tmp_path, tap=Mock(return_value=True))
    run = scan._Scan(port, "local", 60, None, None)
    run.seq = obs.seq
    monkeypatch.setattr(run, "wait", lambda _: None)
    for action, point in actions.items():
        run.act(replace(view, obs=replace(obs, at=scan.time.monotonic())), action)
        port.tap.assert_called_with(*point)


def test_timed_survey_does_not_lose_single_window_cars(replay, monkeypatch):
    # Simulated disjoint windows. Each step reveals three resolvable IDs and
    # one transient ID. Independent full observations cost 2.2 seconds apiece.
    clock = NS(t=0.)
    def delay(seconds):
        clock.t += seconds

    def proofs(obs, catalog, session):
        ids = [f"car-{replay.swipes}-{i}" for i in range(3)] + [f"noise-{obs.seq}"]
        return {v: (dict(id=v, title=v, rank=1800, stars=3, **{"class": "D"}),
                    (10, 225, 410, 423)) for v in ids}

    initial_view = replay.view
    monkeypatch.setattr(scan, "_identify", lambda obs, root: replace(initial_view(obs, root), hint=295))
    original = replay.ocr
    monkeypatch.setattr(replay, "ocr", lambda f, r: delay(2.2) or original(f, r))
    monkeypatch.setattr(scan, "time", NS(monotonic=lambda: clock.t))
    monkeypatch.setattr(scan._Scan, "wait", lambda self, seconds: delay(seconds))
    monkeypatch.setattr(scan, "_proofs", proofs)
    monkeypatch.setattr(scan._End, "update", lambda *_: False)
    monkeypatch.setattr(replay, "swipe", Mock(wraps=replay.swipe))
    result = scan.run_android_garage_scan(replay)
    assert 90 <= clock.t < 120 and result["status"] == "partial"
    assert not result["filter_restore_pending"] and not replay.owned and replay.page == "list"
    assert result["scanned_count"] >= 30
    assert replay.swipe.call_args_list[0].args[0] - replay.swipe.call_args_list[0].args[2] > 600
    owned = scan.AccountMemoStore(scan.resolve_account_memo_path(replay.data_root)).export_snapshot()["owned_vehicles"]
    assert all(not key.startswith("noise") and len(set(row["frames"])) == 2 for key, row in owned.items())
    print("simulated survey", clock.t, result)
