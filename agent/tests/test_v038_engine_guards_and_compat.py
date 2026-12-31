"""Spec-Engine replay and negative controls for artwork, settlement and retry scope."""
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from engine_kit import VirtualClock
from ma9_agent.currency_guard import PURCHASE_MODAL_ROIS_720P
from ma9_agent.engine import bridge, common_pages, overlay_pages
from ma9_agent.engine.campaign import Campaign, Plan
from ma9_agent.engine.car_picker.card_reader import CardReader
from ma9_agent.engine.car_picker.scroll_driver import main_card_point
from ma9_agent.engine.evidence import Control, Observation, PageRead, Risk, RiskReport, Sighting
from ma9_agent.engine.gateway import Effect, Verdict
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.menu_evidence import button_risk, vehicle_card_tap_risk
from ma9_agent.engine.receipt_trade import recover_receipt_continue, single_receipt_continue
from ma9_agent.engine.recovery import Fault
from ma9_agent.engine.screen_risk import token_receipt_veto
from ma9_agent.screen_evidence import home_icon_point, min_top_safe_y, navigation_template
from ma9_agent.screen_risk import filter_brand_art
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame
from test_engine_chart import FakeJob, failed
from test_engine_pages import shot
from test_v026_track2_risk_overlay import CATALOG, review, word
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
BLUE = (245, 118, 15)
LIME = (20, 240, 180)


def test_onnx_verified_garage_contacts():
    path = next(p / "debug/codex_pipeline/runs/v037_wave1/mumu_v038_choice_car_not_ready_lead.png"
                for p in (ROOT, *ROOT.parents) if (p / "debug/codex_pipeline").is_dir())
    frame, _ = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR))
    ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr")))
    obs = Observation(1, 0., frame, tuple(ocr(frame)))
    seen = CATALOG.read(obs)
    # The event ticket icon above this grid is independent of the noisy meter digits.
    assert seen.page == "daily_event_garage" and seen.risk.level == Risk.CLEAR
    assert seen.facts["nav_node"] == "daily.event_garage" and "票券发车" not in seen.read.controls

    def reread(roi):
        # A tighter model crop separates the R1 suffix from adjacent artwork.
        x, y, w, h = roi
        return ocr(frame, (x+round(.05*w), y, round(.8*w), h))

    cards = CardReader(ROOT, event_grid=True).read_visible(
        frame, obs.rows, reread_roi=reread, read_line=lambda roi: ocr(frame, roi, only_rec=True))
    for title, point in (("Lotus Emira", (414, 579)), ("Praga R1", (889, 579))):
        card, = (c for c in cards if c.title == title)
        assert not card.uncertain and (card.fuel, card.capacity) == (6, 6)
        assert main_card_point(frame, card) == point
        assert not vehicle_card_tap_risk(seen, card, point)
        assert not vehicle_card_tap_risk(seen, replace(card, fuel=0), point)
        assert not button_risk(obs, point, artwork=True)
        assert not button_risk(obs, point, artwork=True, size=(90, 56))
        for cue in ("未拥有", "钥匙", "花费", "购买", "£", "确认"):
            bad = replace(obs, rows=(*obs.rows, word(cue, point[0]+190, point[1]-90)))
            assert vehicle_card_tap_risk(replace(seen, obs=bad), card, point)


def test_card_proof_fallback_and_page_vetoes():
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[292:308, 492:508] = BLUE
    point = (500, 300)
    card = SimpleNamespace(title="R1", box=(350, 160, 460, 230), fuel=0, capacity=6, uncertain=False)
    seen = Sighting(Observation(1, 0., frame), "garage")
    assert button_risk(seen.obs, point, artwork=True)
    assert vehicle_card_tap_risk(seen, None, point)
    for fields in (dict(fuel=True), dict(capacity=0), dict(title=""), dict(uncertain=True),
                   dict(reason="locked_or_upgrade"), dict(box=(0, 0, 90, 60))):
        assert vehicle_card_tap_risk(seen, SimpleNamespace(**(vars(card) | fields)), point)
    for other in (replace(seen, page=None), replace(seen, page="purchase"),
                  replace(seen, read=PageRead(facts={"price": 10})),
                  replace(seen, risk=RiskReport(Risk.OFFER))):
        assert vehicle_card_tap_risk(other, card, point)
    for label in ("99", "￥6", "兑换"):
        bad = replace(seen.obs, rows=(word(label, *point),))
        assert vehicle_card_tap_risk(replace(seen, obs=bad), card, point)
    bind_capture(frame, layout=layout_of_frame(frame), overlay=(530, 300, 550, 320))
    assert vehicle_card_tap_risk(seen, card, point)


def test_compact_tab_weak_unit_and_closed_token():
    frame = np.zeros((720, 1280, 3), np.uint8)
    unit = dict(word("元", 500, 300), confidence=.74)

    def veto(*rows):
        return button_risk(Observation(1, 0., frame, rows), (500, 300), artwork=True, compact_icon=True)

    assert not veto(unit)
    assert veto(dict(unit, confidence=.75)) and veto(unit, word("9", 460, 300))
    assert veto(dict(unit, text="9元")) and veto(dict(unit, text="￥"))
    frame[250:350, 400:600] = BLUE
    assert not veto()
    frame[:] = 0
    frame[292:308, 492:508] = BLUE
    assert veto()


@pytest.fixture(params=[(2560, 1600, 0), (2354, 1080, 81), (2520, 1080, 0)])
def canvas(request):
    w, h, inset = request.param
    return capture_canvas(np.full((h, w, 3), 25, np.uint8), safe_inset_left=inset)[0]


def test_measured_home(canvas):
    layout = layout_of_frame(canvas)
    icon = navigation_template(ROOT)
    x, y = layout.point_to_canvas((1248, 32), "right")
    canvas[y-23:y+23, x-23:x+24] = icon
    hit = home_icon_point(canvas, icon)
    assert hit and hit[1] >= min_top_safe_y(layout.canvas_height)
    assert common_pages._home(Observation(1, 0., canvas), ROOT)["主页"].point == hit


def test_filter_grid_requires_labels_and_clear_purchase_lane(canvas):
    layout = layout_of_frame(canvas)
    rows = [word(label, *layout.point_to_canvas((98, y), "left", "center"))
            for label, y in zip(("筛选条件", "品牌", "已拥有", "排序方式", "降序", "星级", "性能分", "完成"),
                                (98, 148, 210, 277, 313, 354, 421, 609))]
    x, y, w, h = layout.roi_xywh_to_canvas(PURCHASE_MODAL_ROIS_720P["right_btn"], "center", v_anchor="center")
    rows.append(word("元", x+50, y+25))
    canvas[y+20:y+24, x:x+45] = BLUE
    assert filter_brand_art(rows, canvas)
    assert not filter_brand_art(rows[1:], canvas)
    for label in ("6元", "确认", "充值", "99", "花费蓝币"):
        assert not filter_brand_art([*rows, word(label, x+110, y+25)], canvas)
    canvas[y:y+h, x:x+w] = LIME
    assert not filter_brand_art(rows, canvas)


def test_passive_receipt_caption_and_button_glow(canvas):
    layout = layout_of_frame(canvas)
    x, y = layout.point_to_canvas((1130, 658), "right", "bottom")
    canvas[y-40:y+40, x-100:x+100] = 255
    button = Control("继续", (x, y))
    rows = (word("继续", x, y), word("赛季结束后发放奖励", 300, y, 250))
    obs = Observation(1, 0., canvas, rows)
    assert single_receipt_continue(obs, button)
    for cue in ("确认", "购买", "￥6", "消耗门票"):
        assert not single_receipt_continue(replace(obs, rows=(*rows, word(cue, 640, y))), button)
    canvas[y-48:y-43, x-65:x+65] = LIME
    assert not token_receipt_veto(obs, button, ())
    canvas[y-25:y-15, x-65:x+65] = LIME
    assert token_receipt_veto(obs, button, ())
    canvas[y-30:y+30, 200:400] = LIME
    assert not single_receipt_continue(obs, button)


def test_split_token_receipt_needs_verified_award():
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[616:696, 1030:1230] = 255
    frame[641:671, 1106:1154] = 0
    rows = (word("恭喜", 640, 50), word("你获得了这些奖励", 640, 95), word("图纸", 730, 224),
            word("蓝币", 410, 224), word("15", 350, 450),
            *(dict(word(t, x, 656, 24), confidence=.7) for t, x in zip("继续", (1115, 1145))))
    obs = Observation(1, 0., frame, rows)

    def read_line(*args):
        return [dict(text="继续", confidence=.99)]

    assert common_pages._continue(recover_receipt_continue(obs, read_line)).point == (1130, 656)
    bad = replace(obs, rows=tuple(r for r in rows if r["text"] != "15"))
    assert recover_receipt_continue(bad, read_line) is bad


def test_league_header_noise_cannot_explain_a_price():
    frame, rows = shot("段位_降级_到白银")
    obs = Observation(1, 0., frame, rows)
    assert CATALOG.read(obs).page == "league_change"
    for cue in ("确认购买", "￥6", "消费蓝币", "支付", "花费"):
        bad = replace(obs, rows=(*rows, word(cue, 640, 400)))
        assert review(CATALOG.read(bad), "确定", Effect.CONTINUE) != Verdict.SENT


@pytest.mark.parametrize("noun", ["蓝币", "门票"])
def test_only_unpriced_reveal_titles(canvas, noun):
    layout = layout_of_frame(canvas)
    rows = (word(noun, 420, 250), word("点击任意位置跳过", layout.canvas_width//2, layout.canvas_height-60, 220))
    obs = Observation(1, 0., canvas, rows)
    assert overlay_pages._reveal_skip(obs)
    seen = CATALOG.read(obs)
    assert seen.page == "reveal" and review(seen, "跳过", Effect.CONTINUE) == Verdict.SENT
    for cue in ("￥6", "99", "确认", "购买", "花费", "使用", "价格"):
        assert not overlay_pages._reveal_skip(replace(obs, rows=(*rows, word(cue, 500, 350))))
    for key, color in (("left_btn", 255), ("right_btn", LIME)):
        x, y, w, h = layout.roi_xywh_to_canvas(PURCHASE_MODAL_ROIS_720P[key], "center", v_anchor="center")
        canvas[y:y+h, x:x+w] = color
    assert not overlay_pages._reveal_skip(replace(obs))


@pytest.mark.parametrize("key", ["pending", "paid_used", "free_used", "detached"])
def test_retry_rechecks_refiller_after_job(tmp_path, key):
    state = {}
    refiller = SimpleNamespace(report=lambda: state)
    port = SimpleNamespace(ticket_refiller=refiller)
    assert bridge.navigation_retry(port, None) is True
    retry = bridge.navigation_retry(port, refiller)
    assert retry()

    def fail(n):
        if n == 2:
            if key == "detached":
                port.ticket_refiller = None
            else:
                state[key] = 1
        return failed(Fault.TRANSIENT)

    clock = VirtualClock()
    job = FakeJob("daily.cups", fail, SimpleNamespace(clock=clock), seconds=1)
    campaign = Campaign([Plan(job)], StartLedger(None, clock.wall), clock, tmp_path / "board.json",
                        restart=None, retry_navigation=retry)
    assert campaign.run(seconds=600).status == "halted"
    assert len(job.runs) == 2 and not retry()
    state.clear()
    port.ticket_refiller = refiller
    assert not retry()
