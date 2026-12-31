"""Offline HMS coupon replay. No device transport or real taps."""
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import os

import cv2
import numpy as np
import pytest

from engine_kit import VirtualClock
from ma9_agent.engine.chart import Engine
from ma9_agent.engine.chart_spec import Chart, Finish, State
from ma9_agent.engine.evidence import Observation, PageCatalog, PageRead, PageSpec, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Verdict
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import INTERRUPTS
from ma9_agent.viewport import bind_capture, capture_canvas
from test_v026_track2_risk_overlay import review, word
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
IMAGE = Path(os.getenv("MA9_HUAWEI_COUPON", ROOT.parents[1] / "codex_pipeline/runs/v039_wave1/mumu_live_stall_03.png"))
MODELS = Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr"))
CATALOG = DEFAULT_REGISTRY.catalog_for(root=ROOT)


@pytest.fixture(scope="module")
def source():
    if not IMAGE.is_file():
        pytest.skip("set MA9_HUAWEI_COUPON to the MuMu coupon capture")
    return cv2.imdecode(np.fromfile(IMAGE, np.uint8), cv2.IMREAD_COLOR)


@pytest.fixture(scope="module")
def android():
    return AndroidReplayOcr(MODELS)


@pytest.fixture(scope="module")
def rapid():
    # RapidOCR 1.2.3 needs the external PP-OCR dictionary in the Rec section.
    from rapidocr_onnxruntime import rapid_ocr_api as api
    config = api.read_yaml(str(Path(api.__file__).with_name("config.yaml")))
    config["Rec"]["keys_path"] = str(MODELS / "keys.txt")
    with patch.object(api, "read_yaml", return_value=config):
        engine = api.RapidOCR(det_model_path=str(MODELS / "det.onnx"), rec_model_path=str(MODELS / "rec.onnx"),
                              use_angle_cls=False)

    def recognize(frame):
        results, _ = engine(frame)
        return [dict(text=t, confidence=float(score), box=cv2.boundingRect(np.int32(points)))
                for points, t, score in results]

    return recognize


@pytest.mark.parametrize("reader", ["android"] + (["rapid"] if find_spec("rapidocr_onnxruntime") else []))
@pytest.mark.parametrize("width,height", [(1600, 900), (2400, 1080), (2520, 1080), (1600, 1200)])
def test_coupon_close_in_full_catalog(source, width, height, reader, request):
    scale = min(width/source.shape[1], height/source.shape[0])
    dx, dy = (width-scale*source.shape[1])/2, (height-scale*source.shape[0])/2
    image = cv2.warpAffine(source, np.float32([[scale, 0, dx], [0, scale, dy]]), (width, height))
    frame, _ = capture_canvas(image)
    rows = tuple(request.getfixturevalue(reader)(frame))
    # Independent annotation of the source ring. Transform it with the image, not the detector.
    cx, cy = (1138*scale+dx)*frame.shape[1]/width, (279*scale+dy)*frame.shape[0]/height
    radius = 18*scale*frame.shape[0]/height
    bx, by = (1060*scale+dx)*frame.shape[1]/width, (639*scale+dy)*frame.shape[0]/height
    run = SimpleNamespace(streak=3)
    for step, expected in enumerate(("今日不再展示", "X"), 1):
        seen = CATALOG.read(Observation(step, float(step), frame, rows))
        assert seen.risk.level == seen.raw.level == Risk.OFFER
        action = INTERRUPTS[seen.page].handle(run, seen)
        assert (action.control, action.effect) == (expected, Effect.DISMISS)
        assert review(seen, expected) == Verdict.SENT
        if step == 1:
            assert seen.page == "notice" and set(seen.read.controls) == {"X", expected}
            u, v = seen.read.controls[expected].point
            assert np.hypot(u-bx, v-by) < radius/4
            assert u > frame.shape[1]/2 + 10*radius
            action.on_dispatch(seen.facts, True)
            frame = frame.copy()
            cv2.rectangle(frame, (u-7, v-7), (u+7, v+7), (240, 140, 10), -1)
        else:
            assert seen.page == "purchase" and seen.spec.hazard and set(seen.read.controls) == {"X"}
        x, y = seen.read.controls["X"].point
        assert np.hypot(x-cx, y-cy) < radius/4
        title = next(t for t in seen.obs.evidence.words if "优惠券未使用" in t.text)
        assert y < title.y and x > title.x + title.width
        assert review(seen, "X") == Verdict.SENT
        assert review(seen, "X", Effect.CONTINUE) != Verdict.SENT
        assert review(seen, "立即使用") != Verdict.SENT


@pytest.fixture(scope="module")
def coupon(source, android):
    frame, _ = capture_canvas(source)
    return Observation(1, 0., frame, tuple(android(frame)))


@pytest.mark.parametrize("cue", ["确认", "购买", "蓝币", "¥30", "支付", "充值", "取消", "付款"])
def test_other_spend_evidence_still_blocks(coupon, cue):
    rows = (*coupon.rows, dict(word(cue, 660, 405), confidence=.15))
    seen = CATALOG.read(replace(coupon, rows=rows))
    assert seen.page == "purchase" and not seen.read.controls


@pytest.mark.parametrize("case", ["absent", "gear", "ring_only", "blue", "covered", "stale", "partial", "cta_at_x"])
def test_no_blind_fallback(coupon, case):
    f = coupon.frame.copy()
    obs = replace(coupon, frame=f)
    if case == "absent":
        f[204:242, 891:929] = 20
    elif case == "gear":
        f[204:242, 891:929] = f[204:242, 834:872]
    elif case == "ring_only":
        f[215:231, 902:918] = 20
    elif case == "blue":
        f[211:220, 899:908] = (235, 115, 10)
    elif case == "covered":
        obs = replace(obs, frame=bind_capture(f, overlay=(900, 214, 920, 232)))
    elif case == "stale":
        obs = replace(obs, ocr_reused=True)
    elif case == "partial":
        obs = replace(obs, complete=False)
    elif case == "cta_at_x":
        obs = replace(obs, rows=(*obs.rows, word("立即使用", 910, 223)))
    seen = CATALOG.read(obs)
    assert seen.page == "purchase" and not seen.read.controls


@pytest.mark.parametrize("white_face", [False, True])
def test_faint_ring_and_lower_use_button(coupon, white_face):
    f = coupon.frame.copy()
    ink = f[215:231, 902:918].copy()
    f[204:242, 891:929] = 20
    if white_face:
        cv2.circle(f, (910, 223), 14, (245,)*3, -1)
    f[215:231, 902:918] = 255-ink if white_face else ink
    use = word("立即使用", 640, 449, 150)
    seen = CATALOG.read(replace(coupon, frame=f, rows=(*coupon.rows, use)))
    assert set(seen.read.controls) == {"今日不再展示", "X"}
    assert seen.read.controls["今日不再展示"].point == (848, 511)
    x, y = seen.read.controls["X"].point
    assert abs(x-910) <= 2 and abs(y-223) <= 2
    assert y < use["box"][1] - .25*f.shape[0]
    assert review(seen, "X") == Verdict.SENT


@pytest.mark.parametrize("scale,dx,dy", [(.85, -16, 12), (1.1, 20, -12)])
def test_shifted_card_and_icon(coupon, scale, dx, dy):
    h, w = coupon.frame.shape[:2]
    tx, ty = dx+(1-scale)*w/2, dy+(1-scale)*h/2
    f = cv2.warpAffine(coupon.frame, np.float32([[scale, 0, tx], [0, scale, ty]]), (w, h))
    rows = tuple(dict(r, box=[round(x*scale+tx), round(y*scale+ty), round(a*scale), round(b*scale)])
                 for r in coupon.rows for x, y, a, b in [r["box"]] if y+b < .8*h and x+a < .9*w)
    seen = CATALOG.read(replace(coupon, frame=f, rows=rows))
    assert set(seen.read.controls) == {"今日不再展示", "X"}
    u, v = seen.read.controls["今日不再展示"].point
    assert np.hypot(u-848*scale-tx, v-511*scale-ty) <= 2
    x, y = seen.read.controls["X"].point
    assert np.hypot(x-910*scale-tx, y-223*scale-ty) <= 2
    assert review(seen, "X") == Verdict.SENT


@pytest.mark.parametrize("change", ["tick", "unchanged", "missing"])
def test_chart_dispatches_preference_once_then_close(coupon, change):
    clock, taps = VirtualClock(), []
    frame = coupon.frame.copy()
    def tap(x, y):
        taps.append((x, y))
        if change == "tick":
            cv2.line(frame, (844, 510), (848, 514), (255,)*3, 2)
            cv2.line(frame, (848, 514), (853, 506), (255,)*3, 2)
        elif change == "missing":
            frame[501:522, 838:858] = 15
        return True

    done = PageSpec("done", lambda obs: PageRead() if obs.text == "DONE" else None)
    catalog = PageCatalog([*CATALOG.pages.values(), done])
    observer = Observer(lambda: frame.copy(), lambda f: coupon.rows if len(taps) < 2 else [word("DONE", 640, 360)],
                        catalog, clock, lambda: False)
    gate = Gateway(observer, tap, StartLedger(None, clock.wall))
    chart = Chart("coupon", "wait", {"wait": State("wait", on={"done": lambda r, n: Finish("ok")})},
                  interrupts={key: INTERRUPTS[key] for key in ("purchase", "notice")})
    outcome = Engine(chart, gate, clock).run("daily.cups")
    assert (outcome.kind, outcome.result) == ("finished", "ok")
    assert taps == [(848, 511), (910, 223)]


@pytest.mark.parametrize("text", ["今日不再展示", "本日不再提示", "不再提示", "不再购买", ""])
def test_label_and_empty_box_are_both_required(coupon, text):
    rows = tuple(dict(r, text=text) if "今日不再" in r["text"] else r for r in coupon.rows)
    seen = CATALOG.read(replace(coupon, rows=rows))
    assert ("今日不再展示" in seen.read.controls) == (text not in ("不再购买", ""))
