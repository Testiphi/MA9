"""Reproduce poster ownership, wide free-pack exits, depleted pass and inert MP tabs."""
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import cv2
import pytest

from ma9_agent import free_rewards
from ma9_agent.engine import common_pages, overlay_pages
from ma9_agent.engine.evidence import Observation, Risk, assess_risk
from ma9_agent.engine.menu_evidence import button_risk
from ma9_agent.engine.nav import DEFAULT_NAV_GRAPH
from ma9_agent.nav_index import NavGraph, ScreenObservation, identify_screen
from ma9_agent.reward_controls import reward_control
from ma9_agent.viewport import capture_canvas
from test_nav_geometry import ROOT, arrows, image, word
from test_p0a3_portal_pages_and_takeover import CAT


def poster():
    frame = image(1280)
    arrows(frame, 0, 1280)
    return frame, [word("每日赛事", 200, 94), word("立即充值", 430, 330)]


def test_gallery_poster_keeps_offer_and_contact_veto():
    frame, rows = poster()
    rows.extend(word("1小时20分", x, 460, width=90) for x in (500, 700))
    obs = Observation(1, 0., frame, tuple(rows))
    assert obs.once(overlay_pages._popup).reason in overlay_pages._ONLY_WORDS
    assert overlay_pages.purchase(obs) is None
    seen = CAT.read(obs)
    assert (seen.page, seen.raw.level) == ("daily_gallery", Risk.OFFER)
    assert assess_risk(rows, frame).level == Risk.OFFER
    assert button_risk(obs, (430, 330))
    assert not button_risk(obs, (38, 28), label="返回")


@pytest.mark.parametrize("case", ["dim", "no_host", "dialog", "pair", "确认购买", "支付密码", "cross", "visual"])
def test_paid_foreground_keeps_ownership(case):
    frame, rows = poster()
    if case == "dim":
        frame[:65] = 30
    elif case == "no_host":
        frame[:65] = 245
        rows.pop(0)
    elif case == "dialog":
        cv2.rectangle(frame, (190, 130), (1090, 600), (245,)*3, 3)
    elif case == "pair":
        frame[490:560, 260:530] = 240
        frame[490:560, 750:1020] = (10, 245, 180)
    elif case == "visual":
        frame[:65] = 25
        frame[153:158, 180:1100] = 230
        frame[320:360, 145:160] = (190, 90, 30)
        frame[320:360, 185:1100] = (80, 50, 35)
        frame[510:595, 295:585] = 250
        frame[510:595, 695:985] = (40, 245, 200)
        assert overlay_pages.purchase_visual(frame)
    elif case == "cross":
        for start, end in [(130, 158), (158, 130)]:
            cv2.line(frame, (1030, start), (1058, end), (245,)*3, 4)
    else:
        rows.append(word(case, 640, 300))
    seen = CAT.read(Observation(1, 0., frame, tuple(rows)))
    assert seen.page == "purchase" and not seen.read.controls


def preview():
    frame, layout = capture_canvas(image(1570), safe_inset_left=81)
    assert layout.safe_inset_left == 81
    frame[609:675, 661:909] = (12, 188, 237)
    rows = [word("购买商品包", 105, 170), word("此包内可能包含的物品", 515, 160),
            word("掉落几率", 1120, 160), word("免费", 785, 642)]
    return frame, rows, identify_screen(frame, rows)


def cards(x=1150, warm=False):
    frame, _ = capture_canvas(image(1570), safe_inset_left=81)
    paper = (165, 201, 224) if warm else (240,)*3
    frame[220:320, 300:1250] = paper
    frame[488:512, 450:550] = (85, 30, 216)
    frame[622:688, 190:390] = paper
    frame[622:688, 550:800] = (20, 235, 170)
    frame[636:670, 574:605] = (230, 115, 15)
    frame[622:688, x-115:x+115] = paper
    frame[641:669, x-22:x+22] = 28
    rows = [word("恭喜！你获得了以下卡牌", 785, 90), word("交易价格", 500, 500),
            word("£20", 500, 528), word("观看广告", 290, 655), word("购买蓝币包￥6", 690, 655),
            word("继续", x, 655)]
    return frame, rows, identify_screen(frame, rows)


@pytest.mark.parametrize("x,warm", [(1125, False), (1185, True)])
def test_two_stable_frames_per_tap_then_shelf(x, warm):
    first, second = preview(), cards(x, warm)
    assert first[2].node_id == "shop.pack_detail" and second[2].node_id == "reward.reveal"
    exp = Mock(port=object())
    exp.stop_check.return_value = False
    shelf = ScreenObservation("shop.packs")
    exp.observe.side_effect = [first, first, second, second, (first[0], [], shelf)]
    assert free_rewards.settle_rewards(exp, "shop.packs", source="免费", archive=None, allow_pack=True) is shelf
    assert exp.tap_canvas.call_args_list == [call(785, 642), call(x, 655)]


@pytest.mark.parametrize("risk", ["购买商品包", "蓝币", "确认购买", "¥6", "广告", "blue", "lime", "white"])
def test_preview_never_opens_paid_pack(risk):
    frame, rows, obs = preview()
    if risk == "blue":
        frame[635:644, 690:700] = (235, 115, 20)
    elif risk in ("lime", "white"):
        frame[609:675, 661:909] = (15, 240, 180) if risk == "lime" else 240
    else:
        rows.append(word(risk, 775, 210, .2))
    assert reward_control(frame, rows, obs, allow_pack=True) is None


@pytest.mark.parametrize("risk", ["blue", "green", "gold", "no_pair", "cash", "unverified", "观看广告",
                                  "蓝币", "购买", "确认购买", "right", "overlap", "extra"])
def test_reveal_only_accepts_isolated_exit(risk):
    frame, rows, obs = cards()
    if risk in ("blue", "green", "gold"):
        frame[636:650, 1062:1072] = {"blue": (240, 120, 20), "green": (10, 235, 165), "gold": (5, 194, 236)}[risk]
    elif risk == "no_pair":
        frame[488:512, 450:550] = 35
    elif risk == "cash":
        rows[2]["text"] = "¥20"
    elif risk == "unverified":
        rows.append(word("£20", 785, 300))
    elif risk == "right":
        rows.append(word("观看广告", 1420, 655))
    elif risk == "overlap":
        rows.append(word("￥68", 960, 655, width=130))
    elif risk == "extra":
        frame[622:688, 1350:1520] = 240
    else:
        rows.append(word(risk, 1070, 655, .1))
    assert reward_control(frame, rows, obs) is None


@pytest.mark.parametrize("anchor", ["传奇通行证", "等级奖励", "传奇点数", "通行证任务"])
def test_claimed_pass_returns_home_and_completes(anchor, tmp_path):
    frame = image(1280)
    arrows(frame, 0, 1280)
    frame[:64, 1160:] = 35
    rows = [word("距赛季结束剩余", 420, 115), word(anchor, 640, 200)]
    track = identify_screen(frame, rows, root=ROOT)
    assert track.node_id == "pass.rewards" and track.discovered["claim_all_point"] is None
    assert NavGraph().plan_route(track, "home.*")[0].kind == "back_arrow"
    for node in ("pass.rewards", "shop.packs"):
        assert "back_arrow" in {e.kind for e in NavGraph()._applicable_edges(node)}
    for risk in ("确认购买", "购买传奇通行证", "￥30"):
        assert identify_screen(frame, rows+[word(risk, 640, 330)]).node_id != "pass.rewards"
    exp = Mock(root=tmp_path, floor_balances=None, total_edges_executed=0, max_total_edges=10)
    exp.stop_check.return_value = exp.port.stopping.return_value = False
    home = ScreenObservation("home.pass")
    exp.observe.return_value = frame, [], home
    exp.navigate_to.side_effect = [track, home, home]
    args = SimpleNamespace(mode="claim", targets=("pass",))
    with (patch("ma9_agent.engine.host.Host"), patch("ma9_agent.engine.nav.navigator.reset_portal", return_value=True),
          patch("ma9_agent.device_port.as_device_port", return_value=exp.port),
          patch.object(free_rewards, "NavExplorer", return_value=exp)):
        assert free_rewards.run_free_rewards_task(Mock(), ROOT, tmp_path, args)
    assert exp.navigate_to.call_args_list == [call("pass.rewards"), call("home.*"), call("home.*")]
    exp.tap_canvas.assert_not_called()


@pytest.mark.parametrize("mp_label", [True, False])
def test_inert_mp_tab_reopens_hub_only_through_live_sibling(mp_label):
    frame = image(1280)
    rows = [word("世界系列赛", 490, 440), word("每日", 540, 660), word("单人", 1150, 660),
            word("俱乐部", 951, 660), word("赛季", 310, 660)]
    if mp_label:
        rows.append(word("多人", 760, 660))
    home = common_pages.home(Observation(1, 0., frame, tuple(rows)))
    assert home.facts["active_tab"] == "home.multiplayer" and "多人" not in home.controls
    route = DEFAULT_NAV_GRAPH.plan_route
    goals = {"lobby", "series"}
    path = route("home.multiplayer", goals, available_controls={"每日"} & home.controls.keys())
    assert [e.control for e in path[:2]] == ["每日", "多人"] and path[1].dst == "mp.hub"
    assert path[-1].dst in DEFAULT_NAV_GRAPH.expand_targets(goals)
    assert route("home.multiplayer", goals, available_controls=()) is None
    assert route("home.daily", goals, available_controls={"赛季"}) is None
    assert route("home.multiplayer", goals, available_controls={"多人", "每日"})[0].control == "多人"
