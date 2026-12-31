"""Reproduce poster ownership, wide free-pack exits, depleted pass and inert MP tabs."""
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import cv2
import pytest

from ma9_agent import free_rewards
from ma9_agent.engine import common_pages, loot_pages, overlay_pages
from ma9_agent.engine.chart import Go, State
from ma9_agent.engine.evidence import Observation, Risk, Sighting, assess_risk
from ma9_agent.engine.gallery_navigation import GallerySweep, gallery_approach, gallery_search, hub_home
from ma9_agent.engine.loot_flow import LOOT_STATES, LootRound, at_daily_gallery, seek_gallery
from ma9_agent.engine.menu_evidence import button_risk
from ma9_agent.engine.nav import DEFAULT_NAV_GRAPH
from ma9_agent.nav_index import NavGraph, ScreenObservation, identify_screen
from ma9_agent.reward_controls import reward_control
from ma9_agent.viewport import capture_canvas
from test_engine_pages import shot
from test_nav_geometry import ROOT, arrows, image, word
from test_p0a3_portal_pages_and_takeover import CAT
from test_ultrawide_cutout_loot import _stamp_template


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
    assert shelf.discovered["pack_claimed"] is True
    assert exp.tap_canvas.call_args_list == [call(785, 642), call(x, 655)]


def test_classic_pack_lime_free():
    frame, rows, _ = preview()
    frame[609:675, 661:909] = (15, 240, 180)
    rows.append(word("经典包", 345, 100))
    control = reward_control(frame, rows, identify_screen(frame, rows), allow_pack=True)
    assert (control.kind, control.point) == ("pack", (785, 642))


@pytest.mark.parametrize("risk", ["购买商品包", "蓝币", "确认购买", "¥6", "广告", "blue", "lime_priced", "white"])
def test_preview_never_opens_paid_pack(risk):
    frame, rows, obs = preview()
    if risk == "blue":
        frame[635:644, 690:700] = (235, 115, 20)
    elif risk == "lime_priced":
        frame[609:675, 661:909] = (15, 240, 180)
        rows.append(word("¥6", 870, 642))
    elif risk == "white":
        frame[609:675, 661:909] = 240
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


def test_verified_loot_garage_survives_new_round_until_relocation():
    port = SimpleNamespace(event_context_verified=True)
    garage = SimpleNamespace(page="loot_garage")
    enter = LOOT_STATES["approach"].on["loot_garage"]
    for _ in range(2):
        memo = LootRound(port)
        run = SimpleNamespace(memo=memo, state_visits=1, streak=2)
        assert enter(run, garage) == Go("choose")
        assert memo.recovery.visit == 1 and port.event_context_verified
        assert memo.garage_arrival is garage
    memo.garage_request_input = 0
    assert enter(run, garage) == Go("choose")
    run.state_visits += 1
    assert enter(run, garage).control == "返回"
    assert not port.event_context_verified and memo.garage_request_input is None


def test_gallery_recovery_preserves_sweep_but_invalidates_home_and_hub_return():
    port = SimpleNamespace(event_context_verified=True)
    memo = LootRound(port, gallery_sweeps=3)
    run = SimpleNamespace(memo=memo)
    state = State("approach", on={"menu": Mock(return_value=Go("hub"))})
    handle = gallery_approach(state, set()).on["menu"]
    assert handle(run, SimpleNamespace()) == Go("hub")
    run.state_visits = 2
    assert handle(run, SimpleNamespace(page="menu")) == Go("hub")
    assert memo.gallery_sweeps == 3 and port.event_context_verified
    memo.hub_seen = True
    run.state_visits += 1
    handle(run, SimpleNamespace(page="menu"))
    assert not port.event_context_verified and memo.gallery_sweeps == 0
    port.event_context_verified = True
    handle(SimpleNamespace(memo=LootRound(port)), SimpleNamespace(page="home"))
    assert not port.event_context_verified


@pytest.mark.parametrize("run", [SimpleNamespace(), SimpleNamespace(memo=SimpleNamespace())])
def test_gallery_wrappers_delegate_without_recovery(run):
    handler, search = Mock(), Mock()
    now = SimpleNamespace(page="daily_gallery")
    state = State("approach", on={"daily_gallery": handler})
    assert gallery_approach(state, set()).on[now.page](run, now) is handler.return_value
    assert gallery_search(search, set())(run) is search.return_value
    handler.assert_called_once_with(run, now)
    search.assert_called_once_with(run)
    assert hub_home(run, SimpleNamespace(page="home")) == Go("approach")


def test_gallery_poster_with_minimal_run_still_respects_pending_launch():
    memo = LootRound(SimpleNamespace(event_context_verified=True))
    run = SimpleNamespace(memo=memo)
    now = SimpleNamespace(page="daily_gallery", risk=SimpleNamespace(level=Risk.OFFER),
                          read=SimpleNamespace(controls={}))
    guard = gallery_approach(State("approach", on={now.page: Mock()}), set()).on[now.page]
    assert guard(run, now) == Go("gallery_seek")
    assert memo.recovery.poster and memo.port.event_context_verified
    run.permit = object()
    assert guard(run, now).reason == "nav_start_pending"
    hub_home(run, SimpleNamespace(page="home"))
    assert not memo.port.event_context_verified and not memo.recovery.poster


def test_token_award_stays_on_race_rewards():
    frame, rows = shot("结算_奖励")
    obs = Observation(1, 0., frame, (*rows, word("50蓝币", 630, 343)))
    assert overlay_pages.purchase(obs) is None
    seen = CAT.read(obs)
    assert seen.page == "rewards" and seen.facts["coins_earned"] == 2520
    assert seen.raw.level == Risk.NOUN and "继续" in seen.read.controls


@pytest.mark.parametrize("store", [False, True])
def test_wallet_label_cannot_clear_store_or_forbidden_purchase(store):
    frame = image(1280)
    rows = [word("50蓝币", 630, 343)]
    if store:
        rows.extend(word(label, 115, y) for label, y in (("热销", 155), ("新手专属", 230), ("卡牌包", 305)))
    reason = "unverified_spend" if store else "forbidden_purchase_no_safe_dismiss"
    popup = SimpleNamespace(kind=overlay_pages.Kind.FORBIDDEN_PURCHASE, reason=reason)
    with patch.object(overlay_pages, "_popup", return_value=popup):
        read = overlay_pages.purchase(Observation(1, 0., frame, tuple(rows)))
    assert read is not None and not read.controls


@pytest.mark.parametrize("cue", ["购买", "花费", "消耗", "确认", "取消", "£20", "支付密码"])
def test_token_award_never_clears_spend_cues(cue):
    frame, rows = shot("结算_奖励")
    obs = Observation(1, 0., frame, (*rows, word("50蓝币", 630, 343), word(cue, 620, 420)))
    popup = SimpleNamespace(kind=overlay_pages.Kind.FORBIDDEN_PURCHASE, reason="unverified_spend")
    with patch.object(overlay_pages, "_popup", return_value=popup):
        read = overlay_pages.purchase(obs)
    assert read is not None and not read.controls


def _gallery_landing(label, *, cup_offset=None):
    frame = image(1280)
    arrows(frame, 0, 1280)
    # Simulate a blue first card, then an unrelated preview on the same timed strip.
    frame[540:610, 350:450] = (200, 115, 45)
    rows = [word("每日赛事", 200, 94), word("1小时20分", 385, 460, width=100),
            word("1小时20分", 585, 460, width=100)]
    if label:
        rows.append(word(label, 400, 560))
    if cup_offset is not None:
        cx = 400 + cup_offset
        frame[480:511, cx-81:cx+41] = (60, 40, 240)
        _stamp_template(frame, "daily_events/cup_c.png", cx, 575)
    obs = Observation(1, 0., frame, tuple(rows))
    read = loot_pages.daily_gallery(obs, root=ROOT)
    assert read and not read.facts["loot_selected"] and "战利品卡片" not in read.controls
    return Sighting(obs, "daily_gallery", read)


@pytest.mark.parametrize("label,offset,direction", [
    ("寻车竞赛", None, -1), ("C级杯", None, -1), ("热带天堂", None, -1), ("金币赛", None, -1),
    ("", 45, -1), ("冬至庆典", None, 1),
])
def test_first_loot_sweep_uses_landing_landmarks(label, offset, direction):
    seen = _gallery_landing(label, cup_offset=offset)
    sweep = GallerySweep(direction=-direction)
    moves = []
    port = SimpleNamespace(_sweep=sweep, searching_art=True, seek_gallery=lambda: moves.append(sweep.direction) or True)
    run = SimpleNamespace(memo=LootRound(port), inputs=0, streak=2, purse=Mock())
    assert at_daily_gallery(run, seen) == Go("gallery_seek")
    assert seek_gallery(run) == Go("approach")
    assert moves == [direction]
    sweep.direction = -direction
    seek_gallery(run)
    assert moves == [direction, -direction]
    run.memo.recovery.reset(run.memo)
    assert not run.memo.mid_right_entry and sweep.direction == -direction


@pytest.mark.parametrize("directed,edges", [(True, 0), (False, 1)])
def test_landing_cannot_override_gallery_order_or_measured_edge(directed, edges):
    sweep = GallerySweep(direction=1, directed=directed, edges=edges)
    port = SimpleNamespace(_sweep=sweep, seek_gallery=lambda: True)
    seek_gallery(SimpleNamespace(memo=LootRound(port, mid_right_entry=True)))
    assert sweep.direction == 1


@pytest.mark.parametrize("label,offset", [("C级杯", None), ("热带天堂", None), ("天堂", None),
                                         ("金币赛", None), ("", 45), ("", -45)])
def test_loot_preview_excludes_only_the_cup_or_credits_card(label, offset):
    seen = _gallery_landing(label, cup_offset=offset)
    assert seen.facts["cup_cards"] is (offset is not None)
    previews = [c.point for name, c in seen.read.controls.items() if name.startswith("预览赛事卡")]
    assert previews == [(600, 575)]
    port = SimpleNamespace(searching_art=False)
    run = SimpleNamespace(memo=LootRound(port), inputs=0, streak=3, purse=Mock())
    choice = at_daily_gallery(run, seen)
    assert seen.read.controls[choice.control].point == (600, 575)


@pytest.mark.parametrize("risk", ["legible", "ink", "face", "price", "confirmation"])
def test_reward_paragraph_does_not_clear_real_cancel_or_spend(risk):
    frame, _ = poster()
    rows = [word("精选奖励", 1120, 185), word("1小时20分", 385, 460, width=100),
            word("1小时20分", 585, 460, width=100), word("规则：参加挑战赢取奖励", 300, 330, width=360),
            word("奖励：大量金币和蓝币。", 270, 375, width=300),
            word("取消", 640, 410, score=.99 if risk == "legible" else .1)]
    if risk == "ink":
        frame[402:418, 635:645] = 240
    elif risk == "face":
        frame[382:438, 530:750] = 245
    elif risk in ("price", "confirmation"):
        rows.append(word("¥6" if risk == "price" else "确认购买", 480, 420, score=.1))
    obs = Observation(1, 0., frame, tuple(rows))
    assert overlay_pages.purchase(obs) is not None
