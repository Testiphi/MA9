"""Redmi free-pack replay, grade-scoped farming and delivered pass rewards."""
from dataclasses import replace
import os
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, call, patch

import cv2
import numpy as np
import pytest

from ma9_agent import free_rewards, nav_index
from ma9_agent.daily_event_screen import Goal
from ma9_agent.engine import cups_rotation as cups, daily_event_flow as flow, daily_event_host as daily
from ma9_agent.engine import loot_flow, loot_cycle_bridge as bridge
from ma9_agent.engine.car_picker import PickerResult, PickerStatus, ScanSummary
from ma9_agent.engine.chart import Outcome, Press
from ma9_agent.engine.evidence import Control, Risk, RiskReport
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.loot_wallet import reconcile_loot_coins
from ma9_agent.engine.solo_finish import CheckedResult, record_result
from ma9_agent.reward_controls import _free_preview, reward_control
from ma9_agent.viewport import capture_canvas
from test_car_picker_column_memory import _cand
from test_daily_event_ticket_refill import Scenario
from test_nav_control_scope import explorer, execute, preview
from test_nav_geometry import board, image, word
from test_v032_free_pack_and_shop_exit import active_shop
from tools.replay_android_ocr import AndroidReplayOcr


ROOT = Path(__file__).resolve().parents[2]


def test_redmi_onnx_replays_embedded_stop_capture():
    source = Path.home() / ".gemini/antigravity/brain/c00d57bb-82cc-4296-9465-d3e215d37bcb/.user_uploaded"
    path = Path(os.environ.get("MA9_REDMI_CAPTURE", source / "media_1798681879122_910feca2.jpg"))
    models = Path(os.environ.get("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr"))
    if not path.is_file() or not (models / "det.onnx").is_file():
        pytest.skip("Private Redmi capture or OCR models not available")
    shot = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    assert shot.shape[:2] == (864, 1920)
    # Only the embedded stop frame. The underlying live game has a second copy of this modal.
    frame, layout = capture_canvas(cv2.resize(shot[100:557, 446:1550], (1600, 720)), safe_inset_left=63)
    rows = AndroidReplayOcr(models)(frame)
    obs = nav_index.identify_screen(frame, rows)
    assert obs.node_id == "shop.pack_detail" and any(row["text"] == "经典包" for row in rows)
    point = obs.discovered["modal_free_point"]
    assert _free_preview(frame, rows, layout, point)
    action = reward_control(frame, rows, obs, allow_pack=True)
    assert action.kind == "pack" and action.point == tuple(point)


@pytest.mark.parametrize("risk", ["clean", "price", "token", "white", "blue", "weak", "extra", "advert", "prompt"])
def test_lime_accepts_only_pure_free(risk):
    frame, layout = capture_canvas(image(1600), safe_inset_left=63)
    frame[600:681, 650:950] = (14, 248, 188)
    rows = [word("经典包", 260, 95), word("此包内可能包含的物品", 400, 160), word("掉落几率", 1230, 160),
            word("免费", 800, 640, .89 if risk == "weak" else .99)]
    if risk == "token":
        frame[640, 875] = (235, 115, 20)
    elif risk in ("blue", "white"):
        frame[600:681, 650:950] = (235, 115, 20) if risk == "blue" else 245
    elif risk in ("extra", "price"):
        rows.append(word("6" if risk == "price" else "赠", 865, 640, .1))
    elif risk in ("advert", "prompt"):
        rows.append(word("观看广告" if risk == "advert" else "确认购买", 500, 300))
    assert _free_preview(frame, rows, layout, (800, 640)) == (risk == "clean")


def test_close_only_does_not_count_or_reopen():
    exp, shelf = active_shop()
    shelf.discovered["free_buttons"] = [dict(center=(800, 400))]
    start = exp.observe.return_value
    detail = preview()
    exp.observe.side_effect = [start, start, detail, detail, start]
    session = free_rewards.FreeRewardsSession(exp, mode="claim")
    session._check_archive = Mock()
    with patch.object(free_rewards, "free_pack", return_value=Mock(point=(800, 400))), \
            patch.object(free_rewards, "record_session_event") as record:
        assert session._claim_visible_shop_free_on_tab("多人游戏") == 0
    assert not session.report.shop_free_claimed
    assert exp.tap_canvas.call_args_list == [call(800, 400), call(*detail[2].modal_close_x)]
    record.assert_not_called()


@pytest.mark.parametrize("edge", [True, False])
@pytest.mark.parametrize("retry_success", [True, False])
def test_nav_retries_once_at_same_point(edge, retry_success):
    exp = explorer(*board())
    exp.port.tap.side_effect = [False, retry_success]
    def send():
        return execute(exp, "escape:back_arrow") if edge else exp.tap_canvas(800, 640)
    with patch.object(nav_index.time, "sleep") as sleep:
        if retry_success:
            send()
        else:
            with pytest.raises(RuntimeError, match="nav_tap_failed"):
                send()
    sleep.assert_called_once_with(.25)
    assert exp.port.tap.call_count == 2
    assert exp.port.tap.call_args_list[0] == exp.port.tap.call_args_list[1]


def test_stop_during_retry_delay_cancels_touch():
    exp = explorer(*board())
    exp.port.tap.return_value = False
    with patch.object(nav_index.time, "sleep", side_effect=lambda _: setattr(exp.port.stopping, "return_value", True)):
        with pytest.raises(RuntimeError, match="已停止"):
            exp.tap_canvas(800, 640)
    assert exp.port.tap.call_count == 1


def host(tmp_path, mode="daily.cups", **options):
    stub = NS(root=ROOT, data_root=tmp_path, context=Mock(), clock=Mock())
    return daily.DailyEventHost(stub, None, mode_key=mode, event_arg="D", options=options)


def test_multi_select_grade_order_gallery_and_finalization(tmp_path):
    port = host(tmp_path, cup_grades=["S", "a", "A"])
    rot = port.cups_rotation
    assert rot.target_grades == ("A", "S") and port.cup_grade == "cups"
    assert rot.excluded == set("DCB")
    with patch.object(daily, "match_gallery_daily_entry") as entry:
        port._match_gallery_entry(Mock())
        assert entry.call_args.kwargs["exclude_grades"] == set("DCB")
    with patch.object(cups, "cup_preview", return_value=None) as tile:
        rot.preview_tile(None, None, [], allow_slots=True, rows=[])
        assert [c.args[2] for c in tile.call_args_list] == ["A", "S"]
    assert not rot.record(NS(grade="B"), Outcome("finished", "goal", "hub"))
    assert not rot.completed
    assert rot.record(NS(grade="A"), Outcome("finished", "goal", "hub"))
    assert rot.excluded == set("DCBA")
    end = Outcome("finished", "closed", "hub", facts={"reason": "pass_required"})
    assert not rot.record(NS(grade="S"), end)
    assert rot.finalize(end).facts["completed_cup_grades"] == ["A"]
    assert rot.finalize(end).facts["closed_cup_grades"] == ["S"]


def hub(port, **facts):
    memo = flow.CupsRound(port, target_grade="cups")
    run = NS(memo=memo, purse=Mock(), inputs=0, log=Mock())
    goals = tuple(Goal(name, 2, 2, 50) for name in ("car1", "car2", "car3"))
    now = NS(facts=dict(dict(grade="A", goals=goals, tickets=3, ticket_cost=1), **facts),
             risk=RiskReport(Risk.CLEAR), read=NS(controls={"选车": Mock()}))
    return run, now


def test_pack_farming_uses_best_fueled_car_then_rotates(tmp_path):
    port = host(tmp_path, cup_grades={"S", "A"}, cups_continue_for_packs=True)
    run, now = hub(port)
    assert flow.at_cups_hub(run, now).control == "选车"
    assert run.memo.pending_cars == ()
    policy, reader = port._build_picker_policy_and_reader("A", ())
    assert reader.catalog and {v["class"] for v in reader.catalog.values()} == {"A"}
    cars = [_cand("1", "low", 300, score=2100), _cand("2", "best", 550, score=3800),
            _cand("3", "dry", 820, score=4400, fuel=0)]
    scan = ScanSummary(0, True, True, True, 0, tuple(cars))
    assert policy.decide(cars, scan)[1] == cars[1]
    run.memo.rejected.add("low")
    port.choose = Mock(return_value=PickerResult(PickerStatus.EMPTY, "no_car_with_fuel"))
    run.launched, run.permit, run.race = False, None, None
    empty = flow._choose_event(run)
    port.choose.assert_called_once_with(run, "A", ())
    assert empty.result == "empty"
    assert port.cups_rotation.advance(run.memo, Outcome("finished", "empty", "choose", facts=empty.facts), Mock())
    assert port.cups_rotation.exhausted == {"A"} and port.cups_rotation.accepts("S")


def test_full_cup_with_free_refill_rechecks_car_and_settles():
    trial = Scenario("cups_all")
    try:
        trial.hub_overrides = dict(grade="A", goals=tuple(
            Goal(name, 2, 2, 10) for name in (trial.car_title, "second", "third")))
        trial.candidate = replace(trial.candidate, tier="A")
        result = trial.execute(cup_grades=["A", "S"], cups_continue_for_packs=True)
        assert result.report["rounds_settled"] == trial.launches == 1
        assert result.report["ticket_refill"]["free_used"] == 1
        assert result.report["ticket_refill"]["blue_spent"] == 0
        assert result.report["ticket_reconciliations"][0]["cup_win"] is None
    finally:
        trial.rig.close()


def test_pack_mode_default_and_vetoes(tmp_path):
    port = host(tmp_path, cup_grades=["A", "S"])
    assert flow.at_cups_hub(*hub(port)).result == "goal"
    port.options["cups_continue_for_packs"] = True
    assert flow.at_cups_hub(*hub(port, grade="B")).control == "返回"
    assert flow.at_cups_hub(*hub(port, pass_locked=True)).result == "closed"
    assert flow.at_cups_hub(*hub(port, ticket_cost=2)).reason == "unexpected_cup_ticket_cost"
    assert isinstance(flow.at_cups_hub(*hub(port, tickets=None)), flow.Wait)
    port.ticket_refiller = NS(scope=("daily_events", "cups_all", None, "blue"))
    assert flow.at_cups_hub(*hub(port, tickets=0)).result == "empty"
    run, now = hub(port)
    now.risk = RiskReport(Risk.OFFER)
    assert isinstance(flow.at_cups_hub(run, now), flow.Wait)


@pytest.mark.parametrize("keyword", ["ps龙", "PS龙", "乐高PS龙", ""])
def test_condition_nickname_and_default(tmp_path, keyword):
    port = host(tmp_path, "daily.condition", condition_keyword=keyword)
    assert port.condition_rotation.accepts("LEGOTECHNICBUGATTICHIRONPURSPORT:试驾赛事")
    if keyword:
        assert "CHIRONPURSPORT" in port.condition_rotation.keyword
    else:
        assert not port.condition_rotation.keyword


def test_pass_free_ticket_budget_is_live_only_and_shared(tmp_path):
    opts = dict(mode="race", event="cups_all", allow_pass_free_refill=True, cup_grades=["S", "A"])
    def options():
        return bridge.daily_task_options(opts, "daily_events", "cups_all", tmp_path)
    service = options()["ticket_refiller"]
    assert service.report()["mode"] == "free" and not service._budget.can_use("paid", 50)
    assert service is options()["ticket_refiller"]
    assert host(tmp_path, **options()).ticket_refiller is service
    opts["mode"] = "preview"
    assert "ticket_refiller" not in options() and "allow_pass_free_refill" not in options()


def test_explicit_budget_remains_one_service_for_subset(tmp_path):
    grant = dict(event="cups_all", mode="blue", limit=2)
    opts = dict(mode="race", event="cups_all", cup_grades=["A", "S"], ticket_refill=grant)
    options = bridge.daily_task_options(opts, "daily_events", "cups_all", tmp_path)
    port = host(tmp_path, **options)
    assert port.ticket_refiller.scope[3:5] == ("blue", 2)
    assert port.cups_rotation.record(NS(grade="A"), Outcome("finished", "goal", "hub"))
    assert port.ticket_refiller is options["ticket_refiller"]


@pytest.mark.parametrize("live", [False, True])
def test_loot_pass_option(tmp_path, live):
    session = NS(context=NS(), storage=NS(bundle_root=ROOT), _emit_log=Mock())
    execute_job = Mock()
    opts = dict(mode="race" if live else "preview", allow_pass_free_refill=True)
    with patch.object(bridge, "format_android_loot_result"):
        bridge.run_android_loot_task(session, opts, 0, None, execute_job, Mock())
    assert execute_job.call_args.kwargs["daily_options"]["allow_pass_free_refill"] is live


@pytest.mark.parametrize("sent", [False, True])
def test_engine_free_triple_keeps_callback_and_loot_income(sent):
    result = {"coins_earned": 2100}
    run = NS(race=object(), memo=NS(result=result))
    facts = dict(coins_earned=2100, triple_coins=6300, ad_free=True)
    now = NS(page="triple_offer", facts=facts)
    callback = Mock()
    claim = Press("免费三倍", Effect.CONTINUE, on_dispatch=callback)
    with patch.dict(loot_flow.RESULTS, triple_offer=lambda *_: claim):
        decision = loot_flow._loot_offer(run, now)
    decision.on_dispatch(facts, sent)
    callback.assert_called_once_with(facts, sent)
    amount = 6300 if sent else 2100
    assert result["coins_earned"] == amount
    assert reconcile_loot_coins(run.memo, (50, 0), (50, amount), amount) == amount


def test_only_matching_delivered_control_can_triple_once():
    entry, result = NS(job="daily.cups"), {}
    previous = CheckedResult(dict(coins_earned=1500), entry)
    record_result(result, "rewards")(previous, True)
    control = Control("领取", (710, 600))
    seen = NS(page="triple_offer", read=NS(controls={"免费三倍": control}),
              facts=dict(coins_earned=1500, triple_coins=4500, ad_free=True))
    CheckedResult.delivered(previous, entry, seen, replace(control, point=(990, 600)))
    assert result["coins_earned"] == 1500
    for _ in range(2):
        CheckedResult.delivered(previous, entry, seen, control)
    record_result(result, "triple_offer")(seen.facts, True)
    assert result["coins_earned"] == 4500


@pytest.mark.parametrize("changes", [dict(triple_coins=5500), dict(ad_free=False), dict(fading=True)])
def test_triple_rejects_conflicting_or_transient_evidence(changes):
    result = dict(coins_earned=1500)
    facts = dict(coins_earned=1500, triple_coins=4500, ad_free=True)
    record_result(result, "triple_offer", triple=True)({**facts, **changes}, True)
    assert result == dict(coins_earned=1500)
