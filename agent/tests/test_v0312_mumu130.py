"""MuMu 130 field captures. Real Android model and production readers, no live inputs."""
from collections import Counter
from dataclasses import replace
from pathlib import Path
import os
import cv2
import numpy as np
import pytest

from ma9_agent.engine import garage_scan as scan
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gallery_navigation import gallery_blocked, can_scroll_gallery
from ma9_agent.engine.gateway import Effect, Verdict
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.nav import DEFAULT_NAV_GRAPH
from ma9_agent.viewport import capture_canvas
from tools.replay_android_ocr import AndroidReplayOcr
from test_v026_track2_risk_overlay import review
from test_v0312_mp_widescreen_and_garage_scan import replay

ROOT = Path(__file__).resolve().parents[2]
REL = "debug/codex_pipeline/runs/v0312_wave1/mumu130_verify"
RUN = next((p / REL for p in (ROOT, *ROOT.parents) if (p / REL).is_dir()), ROOT / REL)


@pytest.fixture(scope="module")
def model():
    if not RUN.is_dir():
        pytest.skip("MuMu 130 field archive absent")
    return AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr")))


def capture(model, name, seq=1):
    frame = capture_canvas(cv2.imdecode(np.fromfile(RUN / (name+".png"), np.uint8), 1))[0]
    return Observation(seq, 0., frame, tuple(model(frame)))


def catalog(model, *jobs):
    return DEFAULT_REGISTRY.catalog_for(jobs, root=ROOT, read_part=model,
        read_line=lambda f, r, **kw: model(f, r, only_rec=True, **kw))


def test_live_journey(model):
    reader = catalog(model, "daily.credits", "daily.loot", "daily.cups", "classic")
    names = sorted(p.stem for p in RUN.glob("race_*.png"))
    assert len(names) >= 119
    counts = Counter()
    for seq, name in enumerate(["game", "reverse", "scanhome", "start", "creditsA", "creditsB",
                                "creditsC", "creditsD", "conflict60", "credits180", "aftercredit", *names], 1):
        obs = capture(model, name, seq)
        seen = reader.read(obs)
        counts[seen.page or seen.note] += 1
        if "MA9" in obs.text and "免ROOT无障碍" in obs.text:
            assert seen.note == "host_overlay" and not seen.read.controls, name
        elif name == "race_221458":
            assert seen.note == "gallery_transition" and not seen.read.controls
        else:
            assert seen.risk.level == Risk.CLEAR, (name, seen.page, seen.risk)
            if "单人奖励" in obs.text:
                assert seen.page == "daily_credits_hub" and seen.facts["tickets"] == 10, name
                assert seen.facts["ticket_cost"] == 1 and len(seen.facts["goals"]) == 4
                assert review(seen, "选车", Effect.OPEN) == Verdict.SENT, name
            elif "探索赛事" in obs.text:
                assert seen.page == "home" and {"多人", "每日"} <= seen.read.controls.keys(), name
            else:
                assert seen.page == "daily_gallery" and not gallery_blocked(seen) and can_scroll_gallery(seen), name
    print(counts)


def test_each_route_and_price_controls(model):
    obs = capture(model, "mp_end")
    for job in ("daily.loot", "daily.cups", "classic"):
        reader = catalog(model, job)
        seen = reader.read(obs)
        assert seen.page == "daily_gallery" and not gallery_blocked(seen)
        assert can_scroll_gallery(seen) and seen.risk.level == Risk.CLEAR
        if job == "classic":
            nav = DEFAULT_NAV_GRAPH
            edge = nav.plan_route(nav.resolve_node(seen), "lobby", available_controls=seen.read.controls)[0]
            assert edge.control == "主页" and review(seen, edge.control, edge.effect) == Verdict.SENT
    for cue in ("确认购买", "￥30", "02元"):
        bad = replace(obs, rows=(*obs.rows, dict(text=cue, confidence=.99, box=[600, 360, 80, 30])))
        assert reader.read(bad).risk.level >= Risk.OFFER


@pytest.mark.parametrize("name", ["scan0", "mp_end"])
def test_residual_price(model, name):
    reader = catalog(model, "daily.loot")
    obs = capture(model, name)
    assert reader.read(obs).risk.level == Risk.CLEAR
    for cue in ("人民币 6.00 立即选购", "30（澳门币）"):
        bad = replace(obs, rows=(*obs.rows, dict(text=cue, confidence=.08, box=[550, 335, 180, 30])))
        seen = reader.read(bad)
        assert seen.risk.level >= Risk.OFFER and not seen.read.controls and not can_scroll_gallery(seen)


def test_garage_sequence(model, tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv("MA9_ACCOUNT_MEMO_PATH", str(tmp_path / "account_memo.json"))
    host = SimpleNamespace(data_root=tmp_path)
    for name in ("scan0", "scan1", "scan2"):
        assert scan._safe_view(capture(model, name), ROOT).page == "exit"
    assert scan._safe_view(capture(model, "scanhome"), ROOT).hint == 295
    catalog = scan.processing.effective_catalog(ROOT)[0]["vehicles"]
    run = scan._Scan(host, "local", 300, None, None)
    run.hint = 295
    run.memo.observe_garage_total_cars(295)
    run.memo.scan_update(run.session, 0, run.hint)
    last = None
    for i in range(1, 36):
        view = scan._safe_view(capture(model, f"home_{i}", i), ROOT)
        if i in (9, 11):
            assert view is None  # filter moving
            continue
        assert view and view.page == ("home" if i <= 2 else "filter" if i in (5, 6, 7, 8, 12) else "list")
        if i in (8, 12):
            assert view.owned == "on"
        if i >= 13:
            if last:
                run.collect((last, view), catalog)
            last = view
    assert len(run.seen) >= 16
    print("independent confirmations", len(run.seen))


def test_expired_view_revalidates_before_any_action(replay):
    run = scan._Scan(replay, "local", 90, None, None)
    view = run.capture()
    old = replace(view, obs=replace(view.obs, at=view.obs.at-4))
    run.act(old, "garage")
    assert run.seq == 2 and len(replay.actions) == 1
    replay.text = "确认购买"
    with pytest.raises(scan._Stop, match="risk_veto"):
        run.act(replace(old, obs=replace(old.obs, seq=2)), "garage")
    assert len(replay.actions) == 1
