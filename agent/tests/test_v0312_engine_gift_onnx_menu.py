"""Wave 1 offline evidence. No device input, account state or ledger writes."""
from dataclasses import replace
import os
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from engine_kit import VirtualClock
from test_loot_degraded_gallery import _fixture, _row
from test_v0311_newyear_signin_reward import legacy
from ma9_agent.engine.chart import Budget, Chart, Engine, Press, State, Wait
from ma9_agent.engine.evidence import Observation, PageCatalog, PageRead, PageSpec, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Verdict
from ma9_agent.engine.host import Journal
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.nav import DEFAULT_NAV_GRAPH
from ma9_agent.engine.observer import poll_frame
from ma9_agent.engine.recovery import Fault
from ma9_agent.ocr_rapidocr import RapidOcrEngine
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
RUN = next((d / "debug/codex_pipeline/runs/v0311_wave1" for d in (ROOT, *ROOT.parents)
            if (d / "debug/codex_pipeline").is_dir()), ROOT)


@pytest.fixture(scope="module")
def ocr():
    return RapidOcrEngine(AndroidReplayOcr(Path(os.environ.get("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr"))))


def image(name):
    path = RUN / name
    if not path.is_file():
        pytest.skip(f"Missing offline capture {path}")
    return capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR))[0]


@pytest.fixture(scope="module")
def gift(ocr):
    frame = image("mumu129_verify/1d_stall_01.png")
    return Observation(1, 0., frame, tuple(ocr(frame)))


def gate(frame, recognize, catalog=None):
    clock, taps = VirtualClock(), []
    catalog = catalog or DEFAULT_REGISTRY.catalog_for(("classic",), root=ROOT)
    reader = Observer(lambda: frame, recognize, catalog, clock, lambda: False)
    return Gateway(reader, lambda *p: taps.append(p) or True, StartLedger(None, clock.wall)), clock, taps


def test_onnx_letter_to_receipt_then_home(ocr, gift):
    assert gift.has("礼物", "专属好礼", "继续")
    frames = [gift.frame, image("newyear_signin_reward.jpg"), image("mumu129_verify/home.png")]
    taps, clock = [], VirtualClock()
    catalog = DEFAULT_REGISTRY.catalog_for(("daily.hunt",), root=ROOT)
    reader = Observer(lambda: frames[len(taps)], ocr, catalog, clock, lambda: clock.now > 10)
    gateway = Gateway(reader, lambda *p: taps.append(p) or True, StartLedger(None, clock.wall))
    for frame in frames[:2]:
        seen = gateway.look(force_ocr=True, force_full=True)
        assert seen.page == "receipt" and seen.risk.level == Risk.CLEAR
        assert set(seen.read.controls) == {"继续"}
        assert gateway.press("继续", Effect.CONTINUE).verdict == Verdict.SENT
        x, y = taps[-1]
        assert .83 < x/frame.shape[1] < .95 and .85 < y/frame.shape[0] < .96
    assert gateway.look().page == "home" and len(taps) == 2 and not gateway.ledger.entries
    assert legacy(gift)[1] == taps[:1]


@pytest.mark.parametrize("cue", ["确认购买", "充值￥6", "是否花费88代币", "补充油量", "取消", "88"])
def test_gift_payment_veto_including_changed_second_capture(gift, cue):
    bad = replace(gift, rows=(*gift.rows, _row(1090, 650, 45, 25, cue)))
    gateway, _, taps = gate(bad.frame, lambda _: bad.rows)
    gateway.look()
    assert gateway.press("继续", Effect.CONTINUE).verdict != Verdict.SENT and not taps
    assert not legacy(gift, bad)[1]


def wide(text):
    frame, _, _ = _fixture((1576, 720, 79), "empty")
    return frame, [_row(660, 405, 175, 36, text)]


@pytest.mark.parametrize("text", ["系列赛分数", "我的评级分", "赛季结束", "段位奖励"])
def test_wide_exit_verified_locally(text):
    frame, rows = wide(text)
    gateway, _, taps = gate(frame, lambda _: rows)
    seen = gateway.look(force_ocr=True, force_full=True)
    assert seen.page == "menu" and seen.raw.level == Risk.CLEAR
    graph = DEFAULT_NAV_GRAPH
    route = graph.plan_route(graph.resolve_node(seen), "lobby", available_controls=seen.read.controls)
    assert route and route[0].control == "返回"
    assert gateway.review("返回", Effect.BACK).verdict == Verdict.SENT
    x, y = seen.read.controls["返回"].point
    rows.append(_row(x, y, 32, 20, "￥68"))
    gateway.look()
    assert gateway.review("返回", Effect.BACK).verdict != Verdict.SENT
    rows.pop()
    covered = bind_capture(frame.copy(), layout=layout_of_frame(frame), overlay=(x-10, y-10, x+10, y+10))
    gateway, _, _ = gate(covered, lambda _: rows)
    gateway.look()
    assert gateway.review("返回", Effect.BACK).verdict != Verdict.SENT and not taps


def test_bounded_hold_forces_fresh_review_and_visible_halt(tmp_path):
    frame, rows = wide("新年挑战赛")
    gateway, clock, taps = gate(frame, lambda _: rows)
    state = State("approach", {"menu": lambda *_: Press("返回", Effect.BACK)},
                  effects=frozenset({Effect.BACK}), budget=Budget(150))
    log = []
    journal = Journal(tmp_path / "hold.jsonl", log.append)
    engine = Engine(Chart("guard", state.name, {state.name: state}), gateway, clock, journal=journal)
    with patch.object(gateway, "look", wraps=gateway.look) as look:
        result = engine.run("classic")
    assert result.fault == Fault.INPUT and "检查当前弹窗" in result.result
    assert sum(c.kwargs == dict(force_ocr=True, force_full=True) for c in look.call_args_list) == 1
    assert len(log) == 2 and "重新核对" in log[0] and "已停止" in log[1]
    assert not taps and clock.now < 12


def test_home_entrance_and_exit(ocr):
    frame = image("mumu129_verify/home.png")
    rows = ocr(frame)
    gateway, _, taps = gate(frame, lambda _: rows)
    seen = gateway.look()
    graph = DEFAULT_NAV_GRAPH
    assert graph.problems(DEFAULT_REGISTRY) == []
    route = graph.plan_route(graph.resolve_node(seen), "garage.hub", available_controls=seen.read.controls)
    assert len(route) == 1 and route[0].control == "车库" and route[0].effect == Effect.OPEN
    assert gateway.press("车库", Effect.OPEN).verdict == Verdict.SENT
    x, y = taps[0]
    assert x < .15*frame.shape[1] and y < .09*frame.shape[0]
    rows.append(_row(x, y, 42, 22, "购买"))
    assert "车库" not in gateway.look().read.controls
    frame, rows = wide("车库等级")
    rows.append(_row(700, 490, 100, 32, "已拥有"))
    gateway, _, _ = gate(frame, lambda _: rows)
    seen = gateway.look()
    assert graph.resolve_node(seen) == "garage.hub"
    for name in ("主页", "返回"):
        route = graph.plan_route("garage.hub", "home.*", available_controls={name})
        assert len(route) == 1 and route[0].effect == Effect.BACK
        assert gateway.review(name, Effect.BACK).verdict == Verdict.SENT


def test_onnx_inference_counts_and_forced_reads(ocr):
    frame = image("mumu129_verify/home.png")
    gateway, _, _ = gate(frame, ocr)
    with patch("ma9_agent.engine.account_memo.get_account_memo_store"):
        previous = ocr.snapshot()
        for i in range(6):
            seen = poll_frame(gateway, starting=False, recheck=False, waiting=True)
            current = ocr.snapshot()
            assert seen.obs.ocr_reused == bool(i % 2)
            if i % 2:
                assert current == previous and not seen.complete and not seen.facts and not seen.read.controls
            else:
                assert current["det_runs"] == previous["det_runs"] + 1
                assert current["rec_runs"] > previous["rec_runs"] + 1
            previous = current
        for flags in ({"force_ocr": True}, {"force_full": True}, {"force_ocr": True, "force_full": True}):
            poll_frame(gateway, starting=False, recheck=False, waiting=True)
            previous = ocr.snapshot()
            assert not gateway.look(**flags).obs.ocr_reused
            assert ocr.snapshot()["det_runs"] == previous["det_runs"] + 1


@pytest.mark.parametrize("name,facts", [("detail", {}), ("purchase", {}), ("shop_packs", {}),
                                          ("menu", {"price": 0}), ("menu", {"tickets": 1}),
                                          ("menu", {"balance": 100})])
def test_no_reuse_of_safety_evidence(name, facts):
    frame, rows = wide("排行榜")
    recognize = Mock(return_value=rows)
    catalog = PageCatalog([PageSpec(name, lambda _: PageRead(facts=facts))])
    gateway, _, _ = gate(frame, recognize, catalog)
    for _ in range(3):
        assert not poll_frame(gateway, starting=False, recheck=False, waiting=True).obs.ocr_reused
    assert recognize.call_count == 3


def test_mutated_capture_and_independent_confirmation():
    frame, rows = wide("排行榜")
    recognize = Mock(return_value=rows)
    gateway, _, _ = gate(frame, recognize)
    for i in range(3):
        seen = poll_frame(gateway, starting=False, recheck=False, waiting=True)
        assert not seen.obs.ocr_reused
        if i == 0:
            frame[frame.shape[0]//2, frame.shape[1]//2] ^= 1
        else:
            gateway.observer.confirm_next_capture(seen)
    assert recognize.call_count == 3


@pytest.mark.parametrize("reason,skips", [("nav_control_unavailable", 4), ("verify_loot_cost", 0),
                                           ("reward_wallet_refresh", 0), ("confirm_generic_menu", 0)])
def test_chart_waits_never_vote_with_cached_evidence(reason, skips):
    frame, rows = wide("排行榜")
    recognize = Mock(return_value=rows)
    gateway, clock, taps = gate(frame, recognize)
    handler = Mock(return_value=Wait(reason))
    state = State("approach", {"menu": handler}, budget=Budget(30, polls=10))
    outcome = Engine(Chart("wait", state.name, {state.name: state}), gateway, clock).run("classic")
    assert outcome.result == "budget" and not taps
    assert recognize.call_count == 10 - skips and gateway.observer.ocr_skips == skips
    assert all(call.args[1].complete for call in handler.call_args_list)


@pytest.fixture(scope="module")
def reward_frame(ocr):
    frame = image("newyear_signin_reward.jpg")
    return Observation(1, 0., frame, tuple(ocr(frame)))


@pytest.mark.parametrize("cue", ["CNY 6.00 立即订购", "cny 6.00", "6 RMB", "USD 1.49", "HKD 12",
                                 "￥6", "¥ 6", "$9", "6.00 元", "立即订购", "立即购买", "确认购买",
                                 "充值", "直购", "订阅", "特惠礼包 6.00", "ＵＳＤ|９．９９",
                                 "人民币 6.00 限时抢购", "人民币", "港币：6.00", "台币 ６", "美元",
                                 "TWD | 6.00", "6 JPY", "eur: 5,99", "6块", "6元", "€6.00",
                                 "抢购", "限时抢购", "秒杀", "首充", "开通", "付费", "售价", "现价", "原价",
                                 "限时优惠 | 6.00", "6,00|折扣", "SALE|5.99", "首充特卖 6.00", "立即搶購", "新臺幣 6", "HK$ 6",
                                 "澳门币 6.00 立即选购", "6.00 圆", "NT$ 30 选购", "澳门币|30", "30澳門幣",
                                 "6.00", "价格:6.00", "蓝币 6.00", "金币88优惠", "赛季代币88加购",
                                 "選購", "预购", "换购", "内购", "買入", "續訂", "充", "付",
                                 "6圓", "30塊", "MOP 30", "30 SGD", "KRW 30", "AUD 30", "CAD 30",
                                 "£30", "₩30", "US$ 30", "30（澳门币）", "MOP（30）", "30 [SGD]",
                                 "（6）圆", "块【30】", "30《测试币》", "測試幣·/-30", "澳门币", "韓元",
                                 "新币", "马币", "MOP", "SGD", "MYR", "THB", "VND", "PHP", "IDR", "INR"])
def test_fiat_and_orders_anywhere_veto_both_receipt_paths(gift, reward_frame, cue):
    from ma9_agent.engine.common_pages import receipt
    from ma9_agent.engine.menu_evidence import gift_letter
    from ma9_agent.engine.overlay_pages import gift_safe
    from ma9_agent.engine.evidence import assess_risk
    for clean in (gift, reward_frame):
        extra = tuple(dict(text=text, box=[9, 48+i*30, 155, 26], confidence=.09)
                      for i, text in enumerate(cue.split("|")))
        bad = replace(clean, rows=clean.rows+extra)
        assert assess_risk(bad.rows, bad.frame, explained=extra).level >= Risk.OFFER
        assert not gift_safe(bad) and not gift_letter(bad) and not receipt(bad)
        assert not legacy(clean, bad)[1]
        if cue in ("30（澳门币）", "MOP（30）", "30 [SGD]", "澳门币 6.00 立即选购", "6.00 圆", "NT$ 30 选购", "CNY 6.00 立即订购", "人民币 6.00 限时抢购"):
            assert not legacy(bad)[1]
            gateway, _, taps = gate(bad.frame, lambda _: bad.rows)
            seen = gateway.look(force_ocr=True, force_full=True)
            assert "继续" not in seen.read.controls and seen.risk.level >= Risk.OFFER
            assert gateway.press("继续", Effect.CONTINUE).verdict != Verdict.SENT and not taps


@pytest.mark.parametrize("safe", ["蓝币 88", "金币 88", "赛季代币 88", "88 藍幣", "银币30", "代币30", "俱乐部币30", "赛季币30", "版本 1.23.45", "v0.3.12"])
def test_race_time_and_holiday_are_not_fiat_evidence(safe):
    from ma9_agent.screen_evidence import merged
    from ma9_agent.screen_risk import RECEIPT_OFFER
    rows = [dict(text=s) for s in (safe, "元旦快乐", "比赛用时 01:36.00", "领取奖励", "继续")]
    assert not RECEIPT_OFFER.search(merged(rows))
