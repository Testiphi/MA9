"""No device. Exercise the last boundary before a settlement input is delivered."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent.device_port import CallableDevicePort
from ma9_agent.mp_control import click
from ma9_agent.settlement_watch import SettlementWindow, SettlementTimeout, captured


def device(**kw):
    return CallableDevicePort(capture_fn=Mock(), ocr_fn=Mock(), **kw)


class ActionBoundaryTests(unittest.TestCase):
    def test_a_callback_that_fails_after_delivery_is_never_retried_without_contact(self):
        for operation, args in (("tap", (14, 20)), ("swipe", (12, 15, 30, 40, 200))):
            with self.subTest(operation=operation):
                sent = []
                def broken(*values):
                    sent.append(values)
                    raise TypeError("callback failed after dispatch")
                port = device(**{operation + "_fn": broken})
                with self.assertRaisesRegex(TypeError, "after dispatch"):
                    getattr(port, operation)(*args)
                self.assertEqual(sent, [args + (0,)])
                self.assertEqual(port.action_epoch, 1)

    def test_keyword_only_contact_is_not_silently_dropped(self):
        sent = []
        def posted(x, y, *, contact=0):
            sent.append((x, y, contact))
            return True

        self.assertTrue(device(tap_fn=posted).tap(18, 23, contact=2))
        self.assertEqual(sent, [(18, 23, 2)])

    def test_legacy_contactless_callbacks_are_adapted_without_a_probe(self):
        sent = []
        port = device(tap_fn=lambda x, y: not sent.append((x, y)),
                      swipe_fn=lambda a, b, c, d, t: not sent.append((a, b, c, d, t)))
        self.assertFalse(sent)
        self.assertTrue(port.tap(11, 13))
        self.assertTrue(port.swipe(10, 11, 12, 13, 14))
        self.assertEqual(sent, [(11, 13), (10, 11, 12, 13, 14)])

    @patch("ma9_agent.mp_control.canvas_point_to_controller", return_value=(7, 9))
    def test_a_failed_attempt_also_consumes_the_current_capture(self, _):
        for android in (False, True):
            with self.subTest(android=android), SettlementWindow(60) as window:
                sent = []
                def send(x, y, contact=0):
                    sent.append((x, y))
                    return False
                port = device(tap_fn=send)
                def post(x, y):
                    return SimpleNamespace(succeeded=(port.tap if android else send)(x, y))
                tasker = SimpleNamespace(stopping=False, controller=SimpleNamespace(post_click=post))
                ctx = SimpleNamespace(tasker=tasker)
                captured()
                window.poll()
                self.assertFalse(click(ctx, 7, 9))
                with self.assertRaises(SettlementTimeout):
                    click(ctx, 7, 9)
                window.poll()
                with self.assertRaises(SettlementTimeout):
                    click(ctx, 7, 9)
                self.assertEqual(len(sent), 1)
                captured()
                self.assertFalse(click(ctx, 7, 9))
                self.assertEqual(len(sent), 2)
                self.assertEqual(window.inputs, 2)

    def test_direct_device_dispatch_cannot_spend_the_same_frame_twice(self):
        send = Mock(return_value=True)
        port = device(tap_fn=send, swipe_fn=send)
        with SettlementWindow(60) as window:
            captured()
            window.poll()
            self.assertTrue(port.tap(10, 20))
            with self.assertRaises(SettlementTimeout):
                port.swipe(10, 20, 30, 40, 100)
            self.assertEqual(send.call_count, 1)
            self.assertEqual(window.inputs, 1)

    def test_a_pending_server_result_blocks_the_next_poll_before_reinspection(self):
        with SettlementWindow(60) as window:
            window.poll()
            captured()
            pending = [{"text":"比赛结果你的用时00:35.500正在连接服务器",
                        "box":[0, 5, 520, 28], "confidence":.99}]
            self.assertTrue(window.inspect_page(np.zeros((720, 1280, 3), np.uint8), pending))
            window.poll()
            captured()
            send = Mock(return_value=True)
            with self.assertRaises(SettlementTimeout):
                device(tap_fn=send).tap(5, 5)
            send.assert_not_called()

    def test_android_pause_must_not_transfer_an_old_decision_to_another_frame(self):
        send = Mock(return_value=True)
        port = device(tap_fn=send, pause_wait_fn=lambda: captured() or False)
        ctx = SimpleNamespace(tasker=SimpleNamespace(
            stopping=False, controller=SimpleNamespace(post_click=port.tap)))
        with SettlementWindow(60) as window, patch(
            "ma9_agent.mp_control.canvas_point_to_controller", return_value=(7, 9)
        ):
            window.poll()
            captured()
            with self.assertRaises(SettlementTimeout):
                click(ctx, 7, 9)
            self.assertEqual(window.inputs, 1)
            send.assert_not_called()

    def test_desktop_port_respects_a_held_or_already_used_capture(self):
        from ma9_agent.device_port import MaaDeviceAdapter
        ctrl = Mock()
        port = MaaDeviceAdapter(SimpleNamespace(tasker=SimpleNamespace(controller=ctrl, stopping=False)))
        with SettlementWindow(60) as window, patch.object(
                port, "_to_controller_xy", side_effect=lambda x, y, *args: (x, y)):
            window.poll()
            captured()
            window.hold("transition")
            for call in (lambda: port.tap(4, 5), lambda: port.swipe(1, 2, 3, 4), lambda: port.touch_down(4, 5)):
                with self.assertRaises(SettlementTimeout):
                    call()
            self.assertEqual(port.action_epoch, 0)
            window.poll()
            captured()
            self.assertTrue(port.tap(4, 5))
            with self.assertRaises(SettlementTimeout):
                port.touch_down(4, 5)
            ctrl.post_click.assert_called_once()
            ctrl.post_touch_down.assert_not_called()
            ctrl.post_swipe.assert_not_called()

    def test_swipe_charges_once_and_still_releases_contact(self):
        from ma9_agent.mp_control import touch_swipe

        up = Mock(return_value=True)
        port = device(touch_down_fn=Mock(return_value=True), touch_move_fn=Mock(return_value=False), touch_up_fn=up)
        def proxy(op):
            def post(*args, **kwargs):
                result = SimpleNamespace(succeeded=op(*args, **kwargs))
                return SimpleNamespace(wait=lambda: result)
            return post
        ctrl = SimpleNamespace(post_touch_down=proxy(port.touch_down), post_touch_move=proxy(port.touch_move),
                               post_touch_up=proxy(port.touch_up))
        ctx = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl, stopping=False))
        with SettlementWindow(60) as window, patch(
            "ma9_agent.mp_control.canvas_point_to_controller", side_effect=lambda _, x, y: (x, y)
        ):
            captured()
            window.poll()
            self.assertFalse(touch_swipe(ctx, (4, 3), (16, 4), 50, sleep=lambda _: None))
            up.assert_called_once_with(0)
            self.assertEqual(window.inputs, 1)
            with self.assertRaises(SettlementTimeout):
                port.tap(5, 5)


    @patch("ma9_agent.mp_control.canvas_point_to_controller", return_value=(7, 9))
    def test_partial_drag_always_releases_without_replaying_a_lost_down(self, _):
        from ma9_agent.mp_control import touch_swipe

        for reason in ("lost_down", "expired", "observer"):
            with self.subTest(reason=reason):
                now = [0.]
                controller = Mock()
                for op in ("down", "up", "move"):
                    getattr(controller, "post_touch_" + op).return_value.wait.return_value.succeeded = True
                if reason == "lost_down":
                    controller.post_touch_down.side_effect = RuntimeError("lost_down")
                def observe(op, contact):
                    if op == "up" and reason == "observer":
                        raise RuntimeError(reason)

                def wait(seconds):
                    if reason == "expired":
                        now[0] = 61

                tasker = SimpleNamespace(controller=controller, stopping=False)
                with SettlementWindow(60, clock=lambda: now[0]) as window:
                    captured()
                    window.poll()
                    with self.assertRaisesRegex(RuntimeError, "settlement_timeout" if reason == "expired" else reason):
                        touch_swipe(SimpleNamespace(tasker=tasker), (1, 2), (3, 4), 40,
                                    contact=2, sleep=wait, observer=observe)
                    controller.post_touch_down.assert_called_once()
                    controller.post_touch_up.assert_called_once_with(contact=2)
                    if reason != "observer":
                        controller.post_touch_move.assert_not_called()
                    self.assertEqual(window.inputs, 1)

    def test_no_poll_without_pixels_can_be_used_for_input_or_return(self):
        send = Mock(return_value=True)
        with SettlementWindow(30) as window:
            window.poll()
            self.assertFalse(window.returned("hub", required=1))
            window.poll()
            with self.assertRaises(SettlementTimeout):
                device(tap_fn=send).tap(3, 8)
            send.assert_not_called()

    def test_no_port_can_spend_an_unobserved_or_changed_frame(self):
        for op, args in (("tap", (5, 8)), ("swipe", (3, 4, 6, 8))):
            for state in ("unobserved", "new_capture", "new_poll"):
                with self.subTest(op=op, state=state), SettlementWindow(60) as window:
                    if state != "unobserved":
                        window.poll()
                        captured()
                    def pause():
                        if state == "new_capture":
                            captured()
                        elif state == "new_poll":
                            window.poll()
                        return False

                    send = Mock(return_value=True)
                    port = device(tap_fn=send, swipe_fn=send, pause_wait_fn=pause)
                    with self.assertRaises(SettlementTimeout):
                        getattr(port, op)(*args)
                    send.assert_not_called()
                    self.assertEqual(port.action_epoch, 0)
                    self.assertEqual(window.snapshot()["input_veto"],
                                     "no_observation" if state == "unobserved" else "frame_changed")

    def test_trace_distinguishes_reuse_from_expiry(self):
        from ma9_agent.settlement_watch import stop_detail, stop_label

        now = [100]
        send = Mock(return_value=False)
        port = device(tap_fn=send)
        with SettlementWindow(5, clock=lambda: now[0]) as window:
            captured()
            window.poll()
            self.assertFalse(port.tap(5, 8))
            with self.assertRaises(SettlementTimeout):
                port.tap(5, 8)
            detail = stop_detail("result", "settlement_timeout", receipt=window.snapshot())
            self.assertEqual(detail["receipt"]["input_veto"], "frame_spent")
            self.assertIn("同帧", stop_label(detail))
            self.assertNotIn("超时", stop_label(detail))
            send.assert_called_once()
        with SettlementWindow(5, clock=lambda: now[0]) as window:
            window.poll()
            now[0] += 6
            with self.assertRaises(SettlementTimeout):
                port.tap(5, 8)
            detail = stop_detail("result", "settlement_timeout", receipt=window.snapshot())
            self.assertNotIn("input_veto", detail["receipt"])
            self.assertIn("超时", stop_label(detail))
            send.assert_called_once()

    def test_polls_do_not_manufacture_return_or_reuse_consumed_evidence(self):
        port = device(tap_fn=Mock(return_value=True))
        with SettlementWindow(60) as window:
            # Daily settlement explicitly hands its first frame to the window.
            captured()
            window.poll()
            self.assertFalse(window.returned("hub", required=2))
            window.poll()
            self.assertFalse(window.returned("hub", required=2))
            captured()
            window.poll()
            window.hold("overlay")
            window.poll()
            self.assertFalse(window.returned("hub", required=1))
            captured()
            window.poll()
            self.assertTrue(port.tap(10, 15))
            self.assertFalse(window.returned("hub", required=1))
            for expected in (False, False, True):
                captured()
                window.poll()
                self.assertEqual(window.returned("hub", required=3), expected)

    def test_failed_capture_is_neither_an_input_nor_a_return(self):
        from ma9_agent.mp_observation import FrameReader

        for failure in (None, RuntimeError("no pixels")):
            with self.subTest(failure=type(failure).__name__), SettlementWindow(60) as window:
                reader = FrameReader(Mock(side_effect=[failure]), Mock(), lambda: None)
                send = Mock(return_value=True)
                port = device(tap_fn=send)
                window.poll()
                if failure is None:
                    self.assertIsNone(reader.capture(None))
                else:
                    with self.assertRaisesRegex(RuntimeError, "no pixels"):
                        reader.capture(None)
                window.poll()
                self.assertFalse(window.returned("hub", required=1))
                with self.assertRaises(SettlementTimeout):
                    port.tap(3, 4)
                send.assert_not_called()
                captured()
                window.poll()
                self.assertTrue(port.tap(3, 4))
                send.assert_called_once()

    def test_a_prompt_breaks_recovery_even_if_the_timer_matches(self):
        from ma9_agent.settlement_watch import ResultConnection, ResultInterrupted

        result = dict(text="比赛结果你的用时00:35.500继续", confidence=.99, box=[30, 35, 420, 40])
        server = dict(text="正在连接服务器", confidence=.99, box=[390, 280, 280, 34])
        frame = np.zeros((720, 1280, 3), np.uint8)
        for text in ("是否", "重试", "授权", "重新登录", "价格"):
            with self.subTest(prompt=text), SettlementWindow(60) as window:
                window.poll()
                self.assertTrue(window.inspect_page(frame, [result, server]))
                window.poll()
                captured()
                with self.assertRaises(ResultInterrupted):
                    window.inspect_page(frame, [result, dict(text=text, confidence=.15)])
                self.assertEqual(window.connection.reason, ResultConnection.RISK)
                self.assertFalse(window.returned("hub", required=1))
                self.assertEqual(window.inputs, 0)


class StartDeliveryTests(unittest.TestCase):
    def test_unacknowledged_start_is_locked_before_abort_and_cannot_be_credited(self):
        from tempfile import TemporaryDirectory
        import json
        from ma9_agent.basic_cycle import BasicCycle
        from test_basic_cycle import sample

        for key in ("trial", "daily_loot"):
            for outcome in ("error", "false", "missing", "success"):
                with self.subTest(key=key, outcome=outcome), TemporaryDirectory() as root:
                    run = BasicCycle(root, "regular", "30m", scope="skip_classic", target_races=10)
                    run.take_json()
                    if key == "trial":
                        self.assertIsNone(run.authorize_mp(key, *sample(key, score=0)))
                    else:
                        run.accept_json(json.dumps(dict(task_id="multiplayer", status="skipped", ok=True,
                            report=dict(mode="race", event="trial", phase="event_absent", start_attempted=False))))
                        run.take_json()
                        self.assertTrue(run.authorize_loot((500, 10000), 0))

                    issued = []
                    def dispatch():
                        self.assertTrue(run.permit_tap())
                        issued.append(1)
                        if outcome == "error":
                            raise TypeError("acknowledgement lost")
                        return None if outcome == "missing" else outcome == "success"

                    if outcome == "error":
                        with self.assertRaisesRegex(TypeError, "acknowledgement lost"):
                            run.send_start(dispatch)
                    else:
                        run.send_start(dispatch)
                    self.assertFalse(run.sending)
                    with self.assertRaises(RuntimeError):
                        run.send_start(dispatch)
                    self.assertEqual(issued, [1])
                    self.assertEqual(run.suspected_start, outcome != "success")
                    self.assertEqual(run.permit_tap(), outcome == "success")
                    if outcome != "success":
                        row = json.loads((run.log / "summary.json").read_text("utf-8"))
                        self.assertTrue(row["suspected_start"])
                        if key == "daily_loot":
                            with self.assertRaises(RuntimeError):
                                run.settled_loot((500, 14200), 1, 4200, session="late")
                        else:
                            start, stats = sample(key, score=0)
                            stats.update(start_operations=1, matches_completed=1, blue_tokens_spent=0,
                                         balance_confidence="sampled", rating_start=1234, rating_latest=1234,
                                         rating_delta=0, coins_earned=4200, coins_latest=14200, blue_tokens_latest=500)
                            report = dict(event=key, mode="race", stats=stats, post_rating_verified=True,
                                          start_attempted=True, post_lobby=start["lobby"])
                            with self.assertRaises(RuntimeError):
                                run.accept_mp(key, report, False)
                        self.assertEqual(run.wallet, (500, 10000))
                        from ma9_agent.device_port import MaaDeviceAdapter
                        from ma9_agent.mp_control import stopping
                        tasker = SimpleNamespace(stopping=False, controller=Mock())
                        ctx = SimpleNamespace(tasker=tasker, basic_cycle=run)
                        self.assertTrue(stopping(ctx))
                        self.assertFalse(MaaDeviceAdapter(ctx).swipe(8, 3, 9, 4))
                        tasker.controller.post_swipe.assert_not_called()
                    run.close()
                    self.assertFalse(run.permit_tap())
                    self.assertEqual(run.total_settled(), 0)
                    self.assertTrue(run.suspected_start)
                    self.assertIsNotNone(run.active_start)

    def test_positive_ack_without_dispatch_proof_cannot_unlock_the_reservation(self):
        from tempfile import TemporaryDirectory
        from ma9_agent.basic_cycle import BasicCycle
        from test_basic_cycle import sample

        with TemporaryDirectory() as root:
            run = BasicCycle(root, "regular", "30m", scope="skip_classic", target_races=10)
            run.take_json()
            self.assertIsNone(run.authorize_mp("trial", *sample("trial", score=0)))
            with self.assertRaises(RuntimeError):
                run.send_start(lambda: True)
            self.assertTrue(run.suspected_start)
            self.assertFalse(run.permit_tap())
            with self.assertRaises(RuntimeError):
                run.send_start(lambda: True)
            run.close()
            self.assertEqual(run.total_settled(), 0)


    def test_invalid_receipt_cannot_commit_partial_income_rating_or_wallet(self):
        from tempfile import TemporaryDirectory
        from ma9_agent.basic_cycle import BasicCycle
        from test_basic_cycle import sample

        for key in ("trial", "daily_loot"):
            for fault in ("no_delivery", "wrong_gain", "duplicate", "decrease"):
                with self.subTest(key=key, fault=fault), TemporaryDirectory() as root:
                    run = BasicCycle(root, "regular", "30m", scope="skip_classic", target_races=10,
                                     clock=lambda: 100, now=lambda: 100)
                    if key == "daily_loot":
                        run.stop_event("trial", "里程碑已满")
                    run.take_json()
                    entry, stats = sample("trial", score=0)
                    if key == "trial":
                        self.assertIsNone(run.authorize_mp(key, entry, stats))
                    else:
                        self.assertTrue(run.authorize_loot((500, 10000), 0))
                    if fault != "no_delivery":
                        self.assertTrue(run.send_start(run.permit_tap))
                    if fault == "duplicate":
                        self.assertTrue(run.receipt_ledger.record_once(key, "probe", 1, 4200))

                    def snapshot():
                        return (run.wallet, run.online_wallet(), run.total_settled(), run.coins, run.income.copy(),
                                run.latest.copy(), run.last_trial_score, run.receipt_ledger.keys())

                    prior = snapshot()
                    earned = 4201 if fault == "wrong_gain" else 4200
                    blue = 499 if fault == "decrease" else 500
                    stats.update(start_operations=1, matches_completed=1, blue_tokens_spent=0,
                                 balance_confidence="sampled", rating_start=1234, rating_latest=1235,
                                 rating_delta=1, coins_earned=earned, coins_latest=14200, blue_tokens_latest=blue)
                    def acknowledge():
                        if key == "trial":
                            run.accept_mp(key, dict(event=key, session="probe", mode="race", stats=stats,
                                          post_rating_verified=True, start_attempted=True,
                                          post_lobby=dict(entry["lobby"], rating=1235, milestone_score=20)), False)
                        else:
                            run.settled_loot((blue, 14200), 1, earned, session="probe")
                    if fault in ("decrease", "wrong_gain"):
                        acknowledge()
                        self.assertEqual(run.total_settled(), 1)
                        self.assertFalse(run.active_start or run.suspected_start)
                        with self.assertRaises(RuntimeError):
                            acknowledge()
                        self.assertEqual(run.total_settled(), 1)
                        run.close()
                        continue
                    with self.assertRaises(RuntimeError):
                        acknowledge()
                    self.assertEqual(snapshot(), prior)
                    self.assertTrue(run.active_start and run.suspected_start)
                    self.assertFalse(run.permit_tap())
                    with self.assertRaises(RuntimeError):
                        run.send_start(run.permit_tap)
                    run.close()


class ConversionEvidenceTests(unittest.TestCase):
    def test_interleaved_balances_and_icon_can_only_wait_for_a_new_receipt(self):
        from ma9_agent.common_popups import classify_common_popup
        from ma9_agent.mp_event_rewards import promotion_recheck
        from mp_promotion_fixtures import label

        proof = dict(start_sent=True, entered=True, race_finished=True, result_confirmed=True,
                     result_evidence=["result_screen", "settlement_ocr"], promotion_claimed=True,
                     promotion_receipt="cards")
        for height, dx in ((720, 40), (802, -38)):
            dy = height - 720
            image = np.zeros((height, 1280, 3), dtype=np.uint8)
            base = [label("恭喜!", 630, 51), label("你获得了这些奖励", 640, 94),
                    label("金币", 720, 243), label("42,000", 642, 472),
                    label("继续", 1150, 656 + dy), label("红币", 231 + dx, 592 + dy),
                    label("你获得了满级车辆的额外图纸，或重复的独特奖励。多余的卡牌将被兑换为红",
                          433 + dx, 619 + dy),
                    label("16,438", 996 + dx, 631 + dy), label("币。", 216 + dx, 633 + dy)]
            gain = label("+240", 1033 + dx, 597 + dy)
            icon = dict(text="T", box=[772 + dx, 591 + dy, 56, 58], confidence=.31)

            def pending(rows):
                det = classify_common_popup(rows, frame=image, allow_settlement=True)
                self.assertIsNone(det.target)
                return promotion_recheck(image, rows, det, proof)

            self.assertTrue(pending([*base, gain, icon]))
            self.assertTrue(pending([*base, gain]))
            for rejected in ([icon], [dict(gain, confidence=.22), icon], [gain, dict(icon, confidence=.99)],
                             [gain, dict(icon, text="£")], [gain, dict(icon, text="价格")],
                             [gain, dict(icon, box=[555, 302, 52, 57])], [gain, icon, icon],
                             [gain, icon, dict(text="允许")], [gain, icon, dict(text="确认")]):
                with self.subTest(height=height, variant=rejected):
                    self.assertFalse(pending([*base, *rejected]))


class DailyReceiptVetoTests(unittest.TestCase):
    def sample(self, extra, height=720):
        from pathlib import Path
        from ma9_agent.daily_loot import Loot

        runner = Loot(None, Path.cwd(), Path.cwd())
        runner.frame = np.zeros((height, 1280, 3), dtype=np.uint8)
        runner.rows = [
            dict(text="比赛结果", confidence=.99, box=[30, 37, 120, 45]),
            dict(text="你的用时00:35.500", confidence=.99, box=[244, 110, 225, 30]),
            dict(text="时间", confidence=.99, box=[976, 162, 51, 24]),
            dict(text="继续", confidence=.99, box=[1014, height-91, 75, 38]),
        ] + [dict(text=t, confidence=.21, box=[390 + i*35, 288, 32, 30])
             for i, t in enumerate(extra)]
        runner.text = "".join(r["text"] for r in runner.rows)
        runner.tap, runner.record = Mock(), Mock()
        runner.read = Mock(side_effect=RuntimeError("end of sample"))
        return runner

    def test_result_with_weak_or_fragmented_prompt_does_not_issue_continue(self):
        for height in (720,802):
            for extra in (("确认",), ("是否",), ("取消",), ("确定",), ("重试",), ("售价",),
                          ("6元",), ("元", "购买"), ("确", "认"), ("充", "值"), ("允", "许"), ("拒", "绝"),
                          ("PAY", "NOW"), ("CON", "FIRM"), ("PRICE",), ("网络异常",)):
                with self.subTest(height=height, signal=extra):
                    runner = self.sample(extra, height)
                    with self.assertRaises(RuntimeError):
                        runner.settle((105,210))
                    runner.tap.assert_not_called()

    def test_clean_result_same_button_still_works(self):
        for height in (720,802):
            runner = self.sample([], height)
            with self.assertRaisesRegex(RuntimeError, "end of sample"):
                runner.settle((105,210))
            runner.tap.assert_called_once()
            self.assertEqual(runner.tap.call_args.args[-1], "result")

    def test_ordinary_targets_cannot_be_issued_from_a_weak_prompt(self):
        from ma9_agent.common_popups import classify_common_popup
        from ma9_agent.popup_model import PopupActionKind

        for height in (720,802):
            for label, reason in (
                    ("继续", "bottom_right_settlement_continue"),
                    ("点击任意位置继续", "fullscreen_settlement_tap_continue"),
                    ("错失机会", "settlement_miss_out_skip_ad")):
                clean = self.sample([], height)
                clean.rows[-1]["text"] = label
                if label == "错失机会":
                    clean.rows.append(dict(text="观看广告", confidence=.98, box=[525, 432, 130, 22]))
                pop = classify_common_popup(clean.rows, frame=clean.frame, allow_settlement=True)
                self.assertEqual((pop.reason, pop.action), (reason, PopupActionKind.CLICK_TARGET))
                for risk in ("确认", "取消", "是否", "确定", "重试", "PRICE", "RETRY", "6元", "网络异常", "购买", "揭晓后支付"):
                    with self.subTest(height=height, control=label, risk=risk):
                        hazard = [dict(text=risk, confidence=.10, box=[510, 350, 88, 22])]
                        detection = classify_common_popup(clean.rows + hazard, frame=clean.frame,
                                                          allow_settlement=True)
                        self.assertIsNone(detection.target)
                        self.assertEqual(detection.action, PopupActionKind.ABORT_SAFE)
                for cue in ("允许", "拒绝", "确 认", "DENY", "ALLOW", "付费", "是否", "权 限", "是否允许"):
                    with self.subTest(unlocated=cue, control=label):
                        popup = classify_common_popup(clean.rows + [dict(text=cue, confidence=.12)],
                                                      frame=clean.frame, allow_settlement=True)
                        self.assertIsNone(popup.target)
                        self.assertEqual(popup.action, PopupActionKind.ABORT_SAFE)
                # Reading order is not enough. Geometric neighbours can be separated in OCR output.
                mixed = [dict(text="确", confidence=.21, box=[512, 344, 22, 25]), *clean.rows,
                         dict(text="认", confidence=.31, box=[536, 344, 23, 24])]
                result = classify_common_popup(mixed, frame=clean.frame, allow_settlement=True)
                self.assertIsNone(result.target)
                self.assertEqual(result.action, PopupActionKind.ABORT_SAFE)

    def test_reward_titles_do_not_override_dialog_or_unrelated_confirmation(self):
        from ma9_agent.common_popups import classify_common_popup
        from ma9_agent.popup_model import PopupActionKind

        for height in (720, 802):
            for title, control, y, x in (
                ("恭喜！你获得了这些奖励", "继续", height-67, 1065),
                ("你已降级", "确定", height//2 + 166, 640),
                ("动态奖励从这组奖励中选一个", "确认", height-112, 640),
            ):
                f = self.sample([], height).frame
                rows = [dict(text=title, confidence=.99, box=[258, 51, 470, 53]),
                        dict(text=control, confidence=.98, box=[x-35, y-18, 70, 36])]
                clean = classify_common_popup(rows, frame=f, allow_settlement=True)
                self.assertEqual(clean.target, (x, y))
                for text in ("确认", "是否", "取消", "登录", "售价", "付费", "重试", "价格", "授权", "6元"):
                    for score in (.10, .98):
                        with self.subTest(title=title, prompt=text, score=score, height=height):
                            danger = dict(text=text, confidence=score, box=[285, 316, 66, 32])
                            det = classify_common_popup([*rows, danger], frame=f, allow_settlement=True)
                            self.assertIsNone(det.target)
                            self.assertIsNone(det.checkbox_target)
                            self.assertEqual(det.action, PopupActionKind.ABORT_SAFE)

    def test_missing_or_weak_league_button_does_not_default_to_the_center(self):
        from ma9_agent.common_popups import classify_common_popup

        f = self.sample([]).frame
        title = dict(text="你已升级", confidence=.99, box=[290, 50, 370, 39])
        for button in ([], [dict(text="确定", confidence=.18, box=[608, 494, 64, 36])]):
            det = classify_common_popup([title, *button], frame=f, allow_settlement=True)
            self.assertFalse(det and det.target)

    def test_title_only_receipt_needs_two_safe_frames_at_actual_dispatch(self):
        from ma9_agent.common_popups import classify_common_popup, recheck_dismissal

        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        for title, control, y, x in (("你已晋级", "确定", 526, 640), ("恭喜！", "继续", 649, 1080)):
            frame = self.sample([]).frame
            frame[y-24:y+24, x-88:x+88] = (30, 250, 190)
            rows = [dict(text=title, confidence=.99, box=[260, 50, 380, 55]),
                    dict(text=control, confidence=.99, box=[x-36, y-18, 72, 36])]
            det = classify_common_popup(rows, frame=frame, allow_settlement=True)
            self.assertEqual(det.target, (x, y))

            def verify(fresh, words, previous=rows):
                capture = Mock(return_value=fresh)
                result = recheck_dismissal(ctx, frame, previous, det, capture_fn=capture,
                                           ocr_fn=lambda *_: words, sleep=lambda _: None, allow_settlement=True)
                if result:
                    capture.assert_called_once_with(ctx)
                return result

            self.assertTrue(verify(frame.copy(), rows))
            self.assertFalse(verify(frame.copy(), rows[:1]))
            shifted = frame.copy()
            shifted[y-16:y+16, x-21:x+21] = 255
            self.assertFalse(verify(shifted, rows))
            for prompt in ("是否", "确认", "交易价格：", "支付", "价格", "允许", "蓝币"):
                with self.subTest(title=title, prompt=prompt):
                    danger = rows + [dict(text=prompt, confidence=.98, box=[244, 238, 78, 24])]
                    # The ordinary handler has no separate proof of earned cards.
                    self.assertFalse(verify(frame.copy(), danger))
                    self.assertFalse(verify(frame.copy(), rows, previous=danger))

    def test_ordinary_continue_or_refusal_requires_a_new_safe_observation(self):
        from ma9_agent.common_popups import dismiss_common_popups
        from mp_promotion_fixtures import label, result

        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        white = np.zeros((720, 1280, 3), dtype=np.uint8)
        white[610:686, 982:1232] = 252
        decline = [label("观看广告", 1080, 513), label("错失机会", 1100, 653)]
        full = [label("点击任意位置继续", 640, 645)]
        for name, frame, rows in (("result", *result()[:2]), ("decline", white, decline), ("full", white, full)):
            def attempt(next_words, fresh=None):
                observations = []
                def capture(_):
                    observations.append(1)
                    return frame.copy() if len(observations) == 1 or fresh is None else fresh
                def ocr(*_):
                    return rows if len(observations) == 1 else next_words
                attempts = []
                with patch("ma9_agent.common_popups.click",
                           side_effect=lambda *_: attempts.append(len(observations)) or True):
                    dismiss_common_popups(ctx, max_rounds=1, stop_on_spend=True, allow_settlement=True,
                                          capture_fn=capture, ocr_fn=ocr, sleep=lambda _: None)
                return attempts

            with self.subTest(page=name, case="clean"):
                self.assertEqual(attempt(rows), [2])
            with self.subTest(page=name, case="missing"):
                self.assertEqual(attempt([]), [])
            with self.subTest(page=name, case="changed"):
                self.assertEqual(attempt(rows, 255 - frame), [])
            for cue in ("确认", "购买", "价格", "允许", "£", "蓝币", "其他设备"):
                with self.subTest(page=name, cue=cue):
                    self.assertEqual(attempt(rows + [label(cue, 548, 323, .1)]), [])
            if name == "decline":
                self.assertEqual(attempt(rows[1:]), [])
                changed = frame.copy()
                changed[633:673, 1020:1040] = 0  # outside the small central patch
                self.assertEqual(attempt(rows, changed), [])
