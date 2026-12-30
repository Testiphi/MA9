"""Regression coverage for free pack transitions, paid neighbours and shop exits."""
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from ma9_agent import android_host, free_rewards as rewards
from ma9_agent.engine.daily_event_flow import CONDITION_EVENT_CHART, CUPS_EVENT_CHART, HUNT_EVENT_CHART
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gateway import Effect, Verdict
from ma9_agent.nav_index import ScreenObservation, identify_screen
from ma9_agent.navigation import navigation_template, route
from ma9_agent.reward_controls import reward_control
from ma9_agent.viewport import REF_HEIGHT, REF_WIDTH, action_layout, bind_capture
from popup_fixtures import paint_close
from test_android_mvp_host import _FakeKotlinBridge
from test_nav_geometry import ROOT, arrows, image, word
from test_p0a3_portal_pages_and_takeover import CAT, replay


def sample(frame, text, x, y, **kwargs):
    h, w = frame.shape[:2]
    return word(text, x*w, y*h, **kwargs)


def reveal(width=REF_WIDTH):
    frame = image(width)
    h, w = frame.shape[:2]
    rows = [sample(frame, "恭喜！你获得了以下卡牌：", .5, .16)]
    for cx, text in ((.34, "购买1 65"), (.60, "购买10 650"), (.88, "继续")):
        frame[round(.86*h):round(.96*h), round((cx-.09)*w):round((cx+.09)*w)] = (
            240 if text == "继续" else (20, 225, 170))
        frame[round(.89*h):round(.93*h), round((cx-.015)*w):round((cx+.015)*w)] = (
            30 if text == "继续" else (232, 116, 12))
        rows.append(sample(frame, text, cx, .91))
    return frame, rows, identify_screen(frame, rows)


@pytest.mark.parametrize("width", [REF_WIDTH, round(REF_WIDTH*1.25)])
def test_reveal_continues_only_at_white_exit_after_two_frames(width):
    frame, rows, obs = reveal(width)
    assert obs.node_id == "reward.reveal"
    button = reward_control(frame, rows, obs)
    assert button and button.point == (round(.88*width), round(.91*len(frame)))
    shop = ScreenObservation("shop.packs")
    fade = frame, [sample(frame, "购买商品包", .5, .65)], ScreenObservation("unknown")
    exp = Mock(port=object())
    exp.stop_check.return_value = False
    exp.observe.side_effect = [(frame, rows, obs)]*2 + [fade, (frame, [], shop)]
    assert rewards.settle_rewards(exp, "shop.packs", source="多人游戏", archive=None) is shop
    exp.tap_canvas.assert_called_once_with(*button.point)


@pytest.mark.parametrize("risk", ["购买", "65", "蓝币", "确认购买", "继续", "￥6", "蓝币图标", "绿色", "无字", "遮挡"])
def test_card_button_vetoes(risk):
    frame, rows, obs = reveal()
    h, w = frame.shape[:2]
    if risk == "蓝币图标":
        frame[round(.88*h):round(.9*h), round(.79*w):round(.8*w)] = (220, 130, 20)
    elif risk in ("绿色", "无字"):
        frame[round(.86*h):round(.96*h), round(.79*w):round(.97*w)] = (
            (15, 240, 170) if risk == "绿色" else 245)
    elif risk == "遮挡":
        bind_capture(frame, overlay=(round(.83*w), round(.86*h), w, h))
    else:
        rows.append(sample(frame, risk, .79, .91, score=.03))
    assert reward_control(frame, rows, obs) is None


def test_modal_stops_instead_of_accepting_shelf():
    frame = image()
    exp = Mock(port=object())
    exp.stop_check.return_value = False
    exp.observe.return_value = frame, [sample(frame, "确认购买", .5, .5)], ScreenObservation("shop.packs")
    with pytest.raises(RuntimeError, match="购买"):
        rewards.settle_rewards(exp, "shop.packs", source="商店", archive=None)
    exp.tap_canvas.assert_not_called()


def active_shop():
    frame = image()
    title = "多人游戏"
    obs = ScreenObservation("shop.packs", layout=action_layout(frame), discovered=dict(
        active_tab=title, shop_tabs=[dict(title=title, yellow_badge=True)]))
    exp = Mock(total_edges_executed=0, max_total_edges=10, floor_balances=None)
    exp.stop_check.return_value = False
    exp.observe.return_value = frame, [], obs
    return exp, obs


def test_reverse_swipe_also_spends_the_three_swipe_budget():
    exp, _ = active_shop()
    session = rewards.FreeRewardsSession(exp, shop_tabs=("多人游戏",))
    session.process_shop_free_packs()
    assert exp.port.swipe.call_count == 3


@pytest.mark.parametrize("page", ["reward.reveal", "unknown"])
def test_timeout_prevents_count_and_further_tasks(page):
    exp, obs = active_shop()
    frame, rows, _ = exp.observe.return_value
    obs.discovered["free_buttons"] = [dict(center=(frame.shape[1]//2, len(frame)//2))]
    session = rewards.FreeRewardsSession(exp, mode="claim")
    session._check_archive = Mock()
    session.process_daily_goals = Mock()
    control = Mock(point=obs.discovered["free_buttons"][0]["center"])
    exp.tap_canvas.side_effect = lambda *_: setattr(exp.observe, "return_value", (frame, rows, ScreenObservation(page)))
    with patch.object(rewards, "free_pack", return_value=control), patch.object(rewards, "record_session_event") as log:
        rep = session.run()
    assert rep.status == "nav_stalled" and not rep.shop_free_claimed
    log.assert_not_called()
    session.process_daily_goals.assert_not_called()


@pytest.mark.parametrize("end", ["unknown", "shop.packs"])
def test_host_does_not_advance_after_failed_return(tmp_path, end):
    exp, _ = active_shop()
    exp.port.stopping.return_value = False
    exp.observe.return_value = image(), [], ScreenObservation(end)
    exp.navigate_to.return_value = ScreenObservation(end)
    rep = rewards.FreeRewardsReport("claim")
    args = SimpleNamespace(mode="claim", targets=("shop",))
    with (patch("ma9_agent.engine.host.Host"), patch("ma9_agent.engine.nav.navigator.reset_portal", return_value=True),
          patch("ma9_agent.device_port.as_device_port", return_value=exp.port),
          patch.object(rewards, "NavExplorer", return_value=exp),
          patch.object(rewards.FreeRewardsSession, "run", return_value=rep)):
        assert not rewards.run_free_rewards_task(Mock(), ROOT, tmp_path, args)
        assert json.loads((tmp_path/"report.json").read_text("utf8"))["status"] == "nav_stalled"
        rep.status = "completed"
        with patch.object(android_host, "NavExplorer", return_value=exp):
            result = android_host.AndroidHostSession._run_free_rewards(Mock(), {}, 0.)
        assert not result.ok and result.status == "nav_stalled"


def shelf(title, back=False):
    frame = image()
    w = frame.shape[1]
    arrows(frame, 0, w)
    if back:
        frame[:round(.10*len(frame)), round(.90*w):] = 35
    rows = [sample(frame, label, .09, y) for label, y in (
        ("新手专属", .17), ("热销", .27), ("限时商品包", .38), (title, .53))]
    rows += [sample(frame, "购买商品包¥68", .32, .79), sample(frame, "观看广告", .72, .79)]
    return Observation(1, 0., frame, tuple(rows))


@pytest.mark.parametrize("title", rewards.FreeRewardsSession.DEFAULT_SHOP_TABS)
@pytest.mark.parametrize("back", [False, True])
def test_shop_exits_through_gateway_and_legacy_route(title, back):
    obs = shelf(title, back)
    host, taps = replay(obs)
    gate = host.gateway
    seen = gate.look(force_ocr=True, force_full=True)
    assert seen.page == "shop_packs" and seen.risk.level == Risk.CLEAR
    assert seen.raw.level >= Risk.OFFER and set(seen.read.controls) <= {"返回", "主页"}
    target = "返回" if back else "主页"
    for chart in (CUPS_EVENT_CHART, HUNT_EVENT_CHART, CONDITION_EVENT_CHART):
        run = SimpleNamespace(purse=gate.purse, inputs=0)
        decision = chart.states["approach"].on[seen.page](run, seen)
        assert (decision.control, decision.effect) == (target, Effect.BACK)
    assert gate.press(target, Effect.BACK).verdict == Verdict.SENT
    assert taps == [seen.read.controls[target].point] and not gate.ledger.in_flight
    key, point = route(obs.frame, obs.rows, "daily", navigation_template(ROOT))
    assert key == ("back_menu" if back else "home")
    assert abs(point[0]-taps[0][0]) < .01*obs.frame.shape[1]


@pytest.mark.parametrize("risk", ["确认购买", "取消", "蓝币不足", "X", "按钮价格"])
def test_shop_modal_or_local_price_never_gets_exit(risk):
    obs = shelf("特殊赛事", back=True)
    frame, rows = obs.frame, list(obs.rows)
    h, w = frame.shape[:2]
    if risk == "X":
        paint_close(frame, round(.8*w), round(.25*h), size=round(.08*h))
    elif risk == "按钮价格":
        rows.append(sample(frame, "65", .024, .04))
    else:
        rows.append(sample(frame, risk, .5, .5))
    seen = CAT.read(Observation(1, 0., frame, tuple(rows), done=0., ocr_done=.1))
    assert seen.page != "shop_packs"


def test_bridge_retries_only_stale_capture_and_ocr(tmp_path):
    bridge = _FakeKotlinBridge(image(), [], safe_left=0)
    meta = bridge.captureFrameMeta()
    stale = RuntimeError("capture_stale")
    bridge.captureFrameMeta = Mock(side_effect=[stale, meta, meta])
    bridge.ocrBgr = Mock(side_effect=[stale, "[]"])
    result = android_host.run_chaquopy_task(str(ROOT), str(tmp_path), "screen_probe", "{}", bridge)
    assert json.loads(result)["ok"]
    assert bridge.captureFrameMeta.call_count == 3 and bridge.ocrBgr.call_count == 2
    assert not bridge.taps and not bridge.swipes


def test_badge_disappears_before_second_read():
    exp, obs = active_shop()
    frame, rows, _ = exp.observe.return_value
    obs.discovered["free_buttons"] = [dict(center=(frame.shape[1]//2, len(frame)//2))]
    _, next_obs = active_shop()
    next_obs.discovered["shop_tabs"][0]["yellow_badge"] = False
    exp.observe.side_effect = [(frame, rows, obs), (frame, rows, next_obs)]
    with patch.object(rewards, "free_pack", return_value=Mock()):
        session = rewards.FreeRewardsSession(exp, mode="claim")
        assert not session._claim_visible_shop_free_on_tab("多人游戏", expect_free=True)
    exp.tap_canvas.assert_not_called()


def test_host_surfaces_chinese_navigation_failure():
    exp, _ = active_shop()
    exp.observe.side_effect = RuntimeError("nav_tap_failed")
    with pytest.raises(RuntimeError, match="导航点击失败"):
        rewards.FreeRewardsSession(exp).run_verified(max_hops=4)


def test_bridge_and_explorer_share_one_retry_budget(tmp_path):
    bridge = _FakeKotlinBridge(image(), [], safe_left=0)
    bridge.captureFrameMeta = Mock(wraps=bridge.captureFrameMeta)
    bridge.ocrBgr = Mock(side_effect=RuntimeError("capture_stale"))

    def run(session, *_):
        explorer = rewards.NavExplorer(session.port, tmp_path, bundle_root=ROOT)
        with pytest.raises(RuntimeError, match="新画面"):
            explorer.observe()
        return SimpleNamespace(to_json=lambda: "{}")

    with patch.object(android_host.AndroidHostSession, "run_task", run):
        android_host.run_chaquopy_task(str(ROOT), str(tmp_path), "free_rewards", "{}", bridge)
    assert bridge.captureFrameMeta.call_count == bridge.ocrBgr.call_count == 3
    assert not bridge.taps and not bridge.swipes

def test_multiplayer_pack_records_once_after_shelf_and_returns_home():
    exp, shop = active_shop()
    exp.port.stopping.return_value = False
    frame = image()
    h, w = frame.shape[:2]
    frame[round(.45*h):round(.55*h), round(.42*w):round(.58*w)] = (15, 180, 215)
    shop.discovered["free_buttons"] = [dict(center=(w//2, h//2))]
    start = frame, [sample(frame, "免费", .5, .5)], shop
    _, after = active_shop()
    after.discovered["shop_tabs"][0]["yellow_badge"] = False
    shelf_read = frame, [], after
    fade = frame, [sample(frame, "购买商品包", .38, .78)], ScreenObservation("unknown")
    home = ScreenObservation("home.daily")
    cards = reveal(w)
    exp.observe.side_effect = [start]*4 + [cards, cards, fade, shelf_read, shelf_read, shelf_read,
                                           shelf_read, (frame, [], home)]
    exp.navigate_to.return_value = home
    session = rewards.FreeRewardsSession(exp, mode="claim", targets=("shop",), shop_tabs=("多人游戏",))
    session._check_archive = Mock()
    with patch.object(rewards, "record_session_event") as log:
        rep = session.run_verified(max_hops=4)
    assert rep.status == "completed" and rep.shop_free_claimed == ["多人游戏:免费包"]
    assert [tap.args for tap in exp.tap_canvas.call_args_list] == [(w//2, h//2), (round(.88*w), round(.91*h))]
    log.assert_called_once()
    exp.port.swipe.assert_not_called()
