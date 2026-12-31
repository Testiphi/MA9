"""MP fuel slot invariants and offline ONNX captures."""
from dataclasses import replace
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import cv2
import numpy as np
import pytest

from ma9_agent.engine import mp_flow as flow, mp_pages
from ma9_agent.engine.car_picker import CarPicker, PickerStatus, TrialCardReader, TrialCarPolicy
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.page_rois import DefaultRoiProvider, read_roi_batch
from ma9_agent.mp_classic_screen import _parse_fuel_pair, read_mp_detail_status
from ma9_agent.viewport import capture_canvas
from test_car_picker_column_memory import _cand, _detail_sighting, _garage_sighting
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
DEBUG = ROOT / "debug" if (ROOT / "debug/codex_pipeline").is_dir() else ROOT.parents[1]
MODELS = Path(os.getenv("MA9_OCR_MODELS") or DEBUG.parent / "assets/resource/model/ocr")
RUN = DEBUG / "codex_pipeline/runs/v0310_wave1"
UPLOAD = Path(os.getenv("MA9_W3_IMAGES") or Path.home() / ".gemini/antigravity/brain" /
              "c00d57bb-82cc-4296-9465-d3e215d37bcb/.user_uploaded")


def _image(path):
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)


@pytest.fixture(scope="module", params=["rapid", "android"])
def ocr(request):
    if request.param == "android":
        return AndroidReplayOcr(MODELS)
    pytest.importorskip("rapidocr_onnxruntime")
    from rapidocr_onnxruntime import rapid_ocr_api as api, utils
    from onnxruntime import SessionOptions

    config = api.read_yaml(str(Path(api.__file__).with_name("config.yaml")))
    config["Rec"]["keys_path"] = str(MODELS / "keys.txt")

    def options():
        opts = SessionOptions()
        opts.intra_op_num_threads = 3
        return opts

    with patch.object(api, "read_yaml", return_value=config), patch.object(utils, "SessionOptions", options):
        engine = api.RapidOCR(det_model_path=str(MODELS / "det.onnx"), rec_model_path=str(MODELS / "rec.onnx"),
                              use_angle_cls=False)

    def read(frame, roi=None, only_rec=False, **kwargs):
        x, y, w, h = roi or (0, 0, frame.shape[1], frame.shape[0])
        crop = frame[y:y+h, x:x+w].copy()
        if only_rec:
            results, _ = engine.text_recognizer([crop])
            return [dict(text=t, confidence=float(p), box=[x, y, w, h]) for t, p in results if t]
        results, _ = engine(crop)
        return [dict(text=t, confidence=float(p), box=list(cv2.boundingRect(np.int32(quad) + np.int32([x, y]))))
                for quad, t, p in results or ()]
    return read


@pytest.mark.parametrize("text", ["1/3", "5/5", "7/7", "9/9", "12/12", "15/15", "16/16", "123/478",
                                  "65535/7", "65536/7", "65535/6", "凶7/7", "区 5 ／ 5"])
def test_positive_fuel(text):
    assert _parse_fuel_pair([{"text": text}])[0] > 0
    assert _status(text).fuel_cur > 0


@pytest.mark.parametrize("text", ["0/4", "0/7", "--", "—", "12:34", "01:12:34", "购买燃油", "回油中"])
def test_empty_overrides_banner(text):
    assert _parse_fuel_pair([{"text": text}])[0] == 0
    assert _status("你的油箱已满！", text).fuel_cur == 0


def _status(*tokens):
    frame = np.zeros((720, 1280, 3), np.uint8)
    rows = [dict(text=t, box=[510, 640, 90, 30], confidence=1.) for t in tokens]
    rows.append(dict(text="9/10", box=[1090, 160, 80, 30], confidence=1.))
    return read_mp_detail_status(frame, rows, require_verified_fuel=True)


def test_banner_conflicts_and_non_fuel():
    assert _status("油箱已满").fuel_cur > 0
    assert _status("0/7", "7/7").blocked_reason == "conflicting_fuel"
    for text in ("2026/12/31", "717", "比分7/7", "1/0"):
        assert _status(text).fuel_cur is None


def _picker(seen, reader, frames, **kwargs):
    scroller = Mock(garage_pages={"garage"}, last_settled=seen, moves={})
    scroller.wait_settled_garage.return_value = seen
    scroller.at_origin.return_value = True
    gateway = Mock()
    gateway.tracker.streak = 2
    gateway.look.side_effect = frames
    from engine_kit import VirtualClock
    return CarPicker(gateway, VirtualClock(), reader, scroller, TrialCarPolicy("小白", allow_weak=False),
                     tap_fn=Mock(return_value=True), **kwargs)


@pytest.mark.parametrize("size", [None, (1600, 720), (2400, 1080)])
def test_onnx_garage(ocr, size):
    raw = _image(UPLOAD / "media_1798688116296_15e424d4.jpg")
    if size:
        raw = cv2.resize(raw, size, interpolation=cv2.INTER_AREA if size[1] == 720 else cv2.INTER_LINEAR)
    frame, layout = capture_canvas(raw, safe_inset_left=60)
    sx, sy = layout.raw_per_canvas_pixel
    # Run detection on the requested raster, then project the boxes just once.
    rows = tuple(dict(r, box=[round(v / k) for v, k in zip(r["box"], (sx, sy, sx, sy))]) for r in ocr(raw))
    line = lambda f, roi, **kw: ocr(f, roi, only_rec=True, **kw)
    seen = DEFAULT_REGISTRY.catalog_for(root=ROOT, read_line=line, read_part=ocr).read(Observation(1, 0., frame, rows))
    assert seen.page == "garage" and seen.facts["league"] == "小白"
    reader = TrialCardReader(ROOT, player_league="小白")
    reads = dict(reread_roi=lambda roi: ocr(frame, roi), read_line=lambda roi: line(frame, roi))
    cards = reader.read_visible(frame, rows, **reads)
    assert [c.title.upper() for c in cards] == ["TUSHEK TS 900 RACER PRO", "BUGATTI CHIRON PUR SPORT",
                                              "ICONA VULCANO SPYDER", "HENNESSEY VENOM GT"]
    assert [c.reason for c in cards] == ["ready", "no_fuel", "higher_league", "higher_league"]
    assert cards[0].score == 4782 and cards[1].fuel == 0
    assert all((c.fuel, c.capacity) == (7, 7) for c in (cards[0], *cards[2:]))
    detail = _detail_sighting(3, score=4782, fuel=7)
    detail = replace(detail, read=replace(detail.read, facts=dict(detail.facts, tank=7)))
    fresh = replace(seen, obs=replace(seen.obs, seq=2, at=.3))
    picker = _picker(seen, reader, [fresh, detail], **reads)
    result = picker.pick()
    assert result.status is PickerStatus.READY and result.candidate == cards[0]
    picker.tap_fn.assert_called_once_with(*cards[0].point)
    picker.scroller.step.assert_not_called()


@pytest.mark.parametrize("index", [1, 2, 3])
def test_onnx_detail(ocr, index):
    frame, _ = capture_canvas(_image(RUN / f"mumu_patrol_stall_{index:02}.png"))
    line = lambda f, roi, **kw: ocr(f, roi, only_rec=True, **kw)
    catalog = DEFAULT_REGISTRY.catalog_for(root=ROOT, read_line=line, read_part=ocr)
    rects = DefaultRoiProvider().rois_for("detail", frame)
    for complete, rows in [(True, ocr(frame)), (False, read_roi_batch(ocr, frame, rects))]:
        obs = Observation(1, 0., frame, tuple(rows), complete=complete)
        seen = catalog.read(obs)
        assert seen.page == "detail" and seen.facts["touchdrive"] is True
        assert type(seen.facts["fuel"]) is int and seen.facts["fuel"] > 0
        assert seen.facts["playable"] and "票券发车" in seen.read.controls and not seen.facts["blocked"]
        if index == 3 and complete:
            for text in ("确认", "购买", "确认支付"):
                extra = dict(text=text, box=[500, 310, 80, 30], confidence=1.)
                page = mp_pages.detail(replace(obs, rows=(*obs.rows, extra)), root=ROOT, read_line=line, read_part=ocr)
                assert not page or not page.facts["playable"]


def _unknown(name, x, score):
    return replace(_cand(name, name, x, score=score), fuel=None, capacity=None, tier="小白", regulated=True,
                   playable=False, uncertain=True, reason="fuel_unverified")


def test_probe_best_dry_then_next():
    low, high = _unknown("low", 350, 3500), _unknown("high", 650, 4200)
    garage = _garage_sighting(1)
    fresh = _garage_sighting(2, frame=garage.obs.frame)
    reader = Mock(last_at_tail=True)
    reader.read_visible.return_value = (low, high)
    dry = _detail_sighting(3, score=4200, fuel=0)
    picker = _picker(garage, reader, [fresh, dry, dry, fresh, fresh, fresh, _detail_sighting(4)])
    result = picker.pick()
    assert result.status is PickerStatus.READY and result.candidate.vehicle_id == "low"
    assert result.candidate.playable and not result.candidate.uncertain
    assert picker.tap_fn.call_args_list == [call(*high.point), call(*low.point)]
    assert high.vehicle_id in picker.dry
    memo = flow.Round(Mock(), flow.Goal(), series=flow.Event.TRIAL.value)
    memo.selection = flow.Selection(flow.Choice.READY, result.reason, result.car.score, result.facts, car=result.car)
    now = _detail_sighting(5)
    now = replace(now, read=replace(now.read, facts=dict(now.facts, start_lit=True)))
    press = flow.at_detail(SimpleNamespace(memo=memo, purse=Mock()), now)
    assert press.effect is Effect.START_RACE and press.facts["free_play_verified"]


def test_probe_pass_offer_is_dismissed_once():
    card = _unknown("high", 650, 4200)
    garage = _garage_sighting(1)
    fresh = _garage_sighting(2, frame=garage.obs.frame)
    reader = Mock(last_at_tail=True)
    reader.read_visible.return_value = (card,)
    banner = dict(text="购买赛季通行证", confidence=.99, box=[400, 80, 250, 50])
    popup = replace(garage, page="purchase", obs=replace(garage.obs, seq=3, rows=(banner,)),
                    read=replace(garage.read, controls={"X": Mock()}))
    picker = _picker(garage, reader, [fresh, popup, garage])
    assert picker.pick().status is PickerStatus.EMPTY
    picker.gateway.press.assert_called_once_with("X", Effect.DISMISS)
    picker.tap_fn.assert_called_once_with(*card.point)
    assert card.vehicle_id in picker.blocked_skipped


def test_probe_excludes_unsafe_and_unidentified():
    card = _unknown("low", 350, 3500)
    reader = Mock(last_at_tail=True)
    reader.read_visible.return_value = (card, replace(card, vehicle_id=None, title=None),
                                        replace(card, vehicle_id="upper", title="upper", tier="菜鸟"))
    picker = _picker(_garage_sighting(1), reader, [])
    with patch("ma9_agent.engine.menu_evidence.vehicle_card_tap_risk", return_value=True):
        assert picker.pick().status is PickerStatus.UNSURE
    picker.tap_fn.assert_not_called()
