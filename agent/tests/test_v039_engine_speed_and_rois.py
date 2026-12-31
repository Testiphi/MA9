"""Offline launch freshness, guarded L1 plans and Android selection contracts."""
import os
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from engine_kit import DetailFrame, VirtualClock, car, spec
from ma9_agent.android_host import AndroidHostSession
from ma9_agent.engine import bridge
from ma9_agent.engine.evidence import PageCatalog, Risk
from ma9_agent.engine.fast_roi_probe import probe_plan_for
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Proof, Request
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, MODAL_GUARD_ROIS, read_roi_batch, roi_union_pixels
from ma9_agent.viewport import capture_canvas, layout_of_frame
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
DEBUG = ROOT.parents[1] if ROOT.parent.name == "worktrees" else ROOT / "debug"
WAVE = DEBUG / "codex_pipeline/runs/v036_wave1"
QA = DEBUG / "v026_dual_qa_20261229"
WIDE = QA / "v5_v029_117_1c97276a/mumu/repro_samples"


@pytest.mark.parametrize("local", [False, True])
def test_slow_classification_does_not_expire_launch_proof(local):
    clock = VirtualClock()
    frame = DetailFrame(car((600, 5000), buttons=("开始#发车",)))
    reader = Observer(lambda: frame, lambda _: [], PageCatalog([spec("detail")]), clock, lambda: False,
                      batch_roi=lambda *_: [], roi_provider=DEFAULT_ROI_PROVIDER)
    gateway = Gateway(reader, Mock(), Mock())
    if local:
        reader.hint_page("detail")
    classify = reader._classify

    def slow(obs):
        clock.sleep(.35)
        return classify(obs)

    permit = Mock()
    permit.doubt.return_value = None
    request = Request("发车", Effect.START_RACE, permit, lambda seen: seen.read.controls["发车"])
    with patch.object(reader, "_classify", slow):
        seen = gateway.look()
        assert gateway.review("发车", Effect.START_RACE, permit).dispatched
        proof = gateway._prove(request)
        assert isinstance(proof, Proof) and proof.seen is seen
        assert proof.at == seen.obs.ocr_done == clock.monotonic() == .35
        assert (reader.roi_ocr_calls, reader.full_ocr_calls) == (int(local), int(not local))
        # A real pause after classification must still force a fresh full-frame proof.
        clock.sleep(.31)
        fresh = gateway._current(proof, request)
        assert isinstance(fresh, Proof) and fresh.seen.obs.seq == 2
        assert reader.full_ocr_calls == int(not local) + 1


@pytest.mark.parametrize("width,height", [(1280, 720), (1280, 800), (1280, 802), (1304, 720), (1600, 720)])
@pytest.mark.parametrize("page,limit", [("daily_cups_hub", .44), ("daily_event_garage", .46), ("loot_garage", .46)])
def test_guarded_l1_area(width, height, page, limit):
    frame = np.full((height, width, 3), 90, np.uint8)
    allowed, rects = probe_plan_for((page,), frame, DEFAULT_ROI_PROVIDER)
    assert allowed == (page,)
    assert 0 < roi_union_pixels(rects, frame.shape) / (width * height) <= limit
    for guard in MODAL_GUARD_ROIS:
        l, t, r, b = guard.project(layout_of_frame(frame), frame.shape)
        assert any(x <= l and y <= t and right >= r and bottom >= b for x, y, right, bottom in rects)


@pytest.fixture(scope="module")
def ocr():
    return AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr")))


@pytest.mark.parametrize("page,mode,path", [
    ("daily_cups_hub", "daily.cups", WAVE / "m124_hubstall.png"),
    ("daily_cups_hub", "daily.cups", WIDE / "tail1600_event/tail1600_019.png"),
    ("daily_cups_hub", "daily.cups", WIDE / "tail1600_20261230-022142-408964_daily_events/tail1600_023.png"),
    ("daily_event_garage", "daily.cups", WAVE / "mumu_cups_garage.png"),
    ("daily_event_garage", "daily.hunt", QA / "v10_v030_118/mumu/r2/hunt_garage.png"),
    *(("loot_garage", "daily.loot", QA / f"v8_v029_117_63b1c1ef/mumu/loot_{i:03d}.png") for i in range(10, 17)),
])
def test_onnx_single_probe(ocr, page, mode, path):
    if not path.is_file():
        pytest.skip(f"missing local replay {path.name}")
    frame, _ = capture_canvas(cv2.imread(str(path)))
    catalog = DEFAULT_REGISTRY.catalog_for(
        (mode,), root=ROOT, read_part=ocr,
        read_line=lambda f, r, *, model="": ocr(f, r, only_rec=True, model=model))
    reader = Observer(lambda: frame, ocr, catalog, VirtualClock(), lambda: False,
                      batch_roi=lambda f, rects: read_roi_batch(ocr, f, rects), roi_provider=DEFAULT_ROI_PROVIDER)
    reader.set_probe_pages((page,))
    seen = reader.look()
    assert (seen.page, seen.risk.level) == (page, Risk.CLEAR)
    assert (reader.roi_ocr_calls, reader.full_ocr_calls) == (1, 0)
    assert not seen.read.prefer_full_ocr and reader.last_pixel_ratio < .48
    assert seen.facts["blue_tokens"] and seen.facts["coins"]
    if page == "daily_cups_hub":
        assert "选车" in seen.read.controls and (seen.facts["tickets"], seen.facts["ticket_cost"]) == (10, 1)
        assert [(g.car.upper(), g.done, g.total, g.tokens) for g in seen.facts["goals"]] == [
            ("PORSCHE PANAMERA TURBO S", 0, 1, 155),
            ("NISSAN 370Z NISMO NEON EDITION", 0, 2, 75),
            ("BOLWELL MK X NAGARI 500", 1 if path.name == "m124_hubstall.png" else 0, 2, 60),
        ]
    else:
        assert "车辆选择" in seen.obs.text and "6/6" in seen.obs.text


@pytest.mark.parametrize("policy", [None, "low_garage_auto", "strict_90", "always"])
@pytest.mark.parametrize("legacy", [None, False, True])
@pytest.mark.parametrize("event", ["classic", "trial"])
def test_android_rank_fallback_options(tmp_path, event, policy, legacy):
    opts = {"event": event, "mode": "race"}
    if policy is not None:
        opts["rank_fallback_policy"] = policy
    if legacy is not None:
        opts["allow_rank_fallback"] = legacy
    session = AndroidHostSession(ROOT, tmp_path, supports_multitouch=True)
    with (patch.object(session, "_probe_live_account_conflict", return_value=False),
          patch.object(session, "_can_live_drive", return_value=True),
          patch("ma9_agent.android_host._engine_progress"), patch.object(bridge, "gray_engine_enabled", return_value=True),
          patch.object(bridge, "execute_bridged_job", side_effect=StopIteration) as execute, pytest.raises(StopIteration)):
        session._run_multiplayer(opts, 0.)
    selected = execute.call_args.kwargs["selection_options"]
    assert selected["rank_fallback_policy"] == policy
    assert selected["allow_rank_fallback"] is (legacy is True)
    assert selected["rank_fallback_explicit"] is (legacy is not None)
