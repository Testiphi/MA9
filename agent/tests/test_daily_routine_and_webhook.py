"""Offline unit tests for Daily Routine head/tail orchestration, Webhook notifier, and 16:10 nav."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path, PureWindowsPath
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "agent", ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from ma9_agent.daily_routine import ensure_home_handoff, routine_options, run_routine_head, run_routine_tail
from ma9_agent.device_port import CallableDevicePort
from ma9_agent.milestone_archive import archive_star_or_unlock, record_session_event
from ma9_agent.nav_index import HOME_TAB_COORDS_720P, identify_screen
from ma9_agent.webhook_notifier import (
    RoutineSessionSnapshot,
    WebhookConfig,
    build_provider_payload,
    detect_provider,
    format_hangup_digest,
    notify_periodic_if_due,
    post_webhook_json,
    prepare_channel_request,
    redact_notification_text,
    send_hangup_notification,
    validate_webhook_url,
)


class _FakeHTTPResponse:
    def __init__(self, status: int = 200, body: bytes = b"") -> None:
        self.status = status
        self._body = body

    def read(self, _n: int = -1) -> bytes:
        return self._body

    def getcode(self) -> int:
        return self.status

    def close(self) -> None:
        pass


class WebhookAndRoutineTests(unittest.TestCase):
    def test_webhook_url_validation_provider_detection_and_path_redaction(self) -> None:
        with self.assertRaises(ValueError):
            validate_webhook_url("")
        with self.assertRaises(ValueError):
            validate_webhook_url("http://example.com/hook")
        with self.assertRaises(ValueError):
            validate_webhook_url("file:///etc/passwd")
        self.assertEqual(
            validate_webhook_url("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc"),
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc",
        )
        self.assertEqual(
            validate_webhook_url("http://127.0.0.1:9000/hook", allow_loopback_http=True),
            "http://127.0.0.1:9000/hook",
        )

        self.assertEqual(detect_provider("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=1"), "wecom")
        self.assertEqual(detect_provider("https://open.feishu.cn/open-apis/bot/v2/hook/1"), "feishu")
        self.assertEqual(detect_provider("https://oapi.dingtalk.com/robot/send?access_token=1"), "dingtalk")
        self.assertEqual(detect_provider("https://sctapi.ftqq.com/SCT123.send"), "serverchan")
        self.assertEqual(detect_provider("https://api.day.app/AbCdEf/"), "bark")
        self.assertEqual(detect_provider("https://ntfy.sh/ma9_hangup"), "ntfy")
        self.assertEqual(detect_provider("https://discord.com/api/webhooks/1/abc"), "discord")
        self.assertEqual(detect_provider("https://hooks.slack.com/services/T/B/X"), "slack")
        self.assertEqual(detect_provider("https://hooks.example.org/ma9"), "custom")

        local = PureWindowsPath("Z:", "\\", "sample-account")
        sample = local / "debug" / "player-stop.json"
        self.assertTrue(sample.is_absolute())
        scrubbed = redact_notification_text(f"日志位于 {sample} 与 /home/user/secret.json")
        self.assertNotIn(str(local), scrubbed)
        self.assertNotIn("/home/user", scrubbed)
        self.assertIn("<本地路径>", scrubbed)

        for prov, key in (
            ("wecom", "msgtype"),
            ("feishu", "msg_type"),
            ("dingtalk", "msgtype"),
            ("bark", "group"),
            ("serverchan", "desp"),
            ("ntfy", "topic"),
            ("discord", "content"),
            ("slack", "text"),
            ("custom", "event"),
        ):
            payload = build_provider_payload(prov, "MA9 提醒", f"路径 {sample}")
            self.assertIn(key, payload)
            self.assertNotIn(local.name, json.dumps(payload, ensure_ascii=False))

        # Verify ntfy topic URL normalization, Bark trailing slash cleanup, and Feishu/DingTalk HMAC signing
        ntfy_url, ntfy_body = prepare_channel_request("ntfy", "https://ntfy.sh/my_topic", "标题", "内容")
        self.assertEqual(ntfy_url, "https://ntfy.sh")
        self.assertEqual(ntfy_body["topic"], "my_topic")
        bark_url, _ = prepare_channel_request("bark", "https://api.day.app/Key123/", "标题", "内容")
        self.assertEqual(bark_url, "https://api.day.app/Key123")
        _, fs_signed = prepare_channel_request(
            "feishu", "https://open.feishu.cn/open-apis/bot/v2/hook/1", "标题", "内容", secret="SEC123"
        )
        self.assertIn("sign", fs_signed)
        dt_signed_url, _ = prepare_channel_request(
            "dingtalk", "https://oapi.dingtalk.com/robot/send?access_token=1", "标题", "内容", secret="SEC123"
        )
        self.assertIn("&timestamp=", dt_signed_url)
        self.assertIn("&sign=", dt_signed_url)

        # Verify HTTP-200 JSON errcode != 0 is caught as failure instead of false success
        ok_bad_json, reason_bad_json = post_webhook_json(
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=bad",
            {"msgtype": "text"},
            opener_fn=lambda _req, timeout=4.0: _FakeHTTPResponse(200, b'{"errcode":93000,"errmsg":"invalid"}'),
        )
        self.assertFalse(ok_bad_json)
        self.assertEqual(reason_bad_json, "api_errcode_93000")

    def test_cumulative_hangup_digest_and_periodic_rate_limit(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            t1 = datetime.now().replace(microsecond=0)
            t0 = t1 - timedelta(hours=1, minutes=25)

            snap = RoutineSessionSnapshot.load(root, now=t0)
            snap.bump(
                task="车辆战利品",
                mp_classic=12,
                mp_trial=4,
                mp_weekend=2,
                daily_races=5,
                season_races=3,
                loot_races=20,
                now=t0,
            )
            snap.save(root, now=t0)

            record_session_event(root, "shop_free", "领取免费包", now=t0 + timedelta(minutes=3))
            record_session_event(root, "treasure_toss", "狂飙寻宝 3/3", now=t0 + timedelta(minutes=40))

            # Archive star-up readiness and verify it bumps star_unlocks + writes formatted display
            frame = np.full((720, 1280, 3), 30, dtype=np.uint8)
            star_rows = [
                {"text": "升星就绪!", "confidence": 0.98, "box": [500, 120, 280, 46]},
                {"text": "你有足够的图纸", "confidence": 0.96, "box": [460, 210, 360, 34]},
                {"text": "Hennessey Venom GT", "confidence": 0.95, "box": [450, 270, 380, 36]},
            ]
            png = archive_star_or_unlock(root, frame, star_rows, source="test", now_monotonic=100.0)
            self.assertIsNotNone(png)

            digest = format_hangup_digest(root, now=t1)
            self.assertIn("已运行 1 小时 25 分钟", digest)
            self.assertIn("多人赛事：18 次（多人上 12 / 多人中 4 / 多人右 2）", digest)
            self.assertIn("条件与特赛：8 次（每日 5 / 赛季 3）", digest)
            self.assertIn("车辆战利品：20 次", digest)
            self.assertIn(f"领取免费包 ({(t0 + timedelta(minutes=3)).strftime('%H:%M:%S')})", digest)
            self.assertIn("升星就绪: Hennessey Venom GT", digest)

            # Configure Webhook and verify periodic summary rate limiting
            sent_requests: list[dict] = []

            def fake_opener(req, timeout=4.0):
                sent_requests.append(
                    {"url": req.full_url, "timeout": timeout, "body": json.loads(req.data.decode("utf-8"))}
                )
                return _FakeHTTPResponse(200)

            cfg = WebhookConfig(
                enabled=True,
                url="https://open.feishu.cn/open-apis/bot/v2/hook/demo",
                provider="auto",
                interval_minutes=30,
            )
            ok1, r1 = notify_periodic_if_due(
                root, current_task="车辆战利品", config=cfg, opener_fn=fake_opener, now=t1, mono_now=1000.0
            )
            self.assertTrue(ok1, r1)
            self.assertEqual(len(sent_requests), 1)
            self.assertEqual(sent_requests[0]["body"]["msg_type"], "text")

            # interval_minutes == 0 ("仅收尾与异常时") skips periodic pushes cleanly
            cfg_no_periodic = WebhookConfig(
                enabled=True,
                url="https://open.feishu.cn/open-apis/bot/v2/hook/demo",
                interval_minutes=0,
            )
            ok_zero, r_zero = notify_periodic_if_due(
                root, current_task="车辆战利品", config=cfg_no_periodic, opener_fn=fake_opener, now=t1, mono_now=5000.0
            )
            self.assertFalse(ok_zero)
            self.assertEqual(r_zero, "periodic_disabled")

            # Network failure is safely caught without raising
            def broken_opener(_req, timeout=4.0):
                raise OSError("network unreachable")

            ok_err, reason_err = post_webhook_json("https://hooks.example.org/x", {"a": 1}, opener_fn=broken_opener)
            self.assertFalse(ok_err)
            self.assertIn("OSError", reason_err)

    def test_daily_routine_handoff_and_head_tail_orchestration(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data/generated").mkdir(parents=True)
            (root / "data/generated/vehicle_catalog.json").write_text('{"vehicles":[]}', encoding="utf-8")
            (root / "config").mkdir(parents=True)
            (root / "config/webhook.json").write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test",
                        "provider": "wecom",
                    }
                ),
                encoding="utf-8",
            )

            # Simulate starting stranded on daily.gallery -> clicking Home icon returns to home.daily
            state = {"on_home": False}
            taps: list[tuple[int, int]] = []

            def make_frame() -> np.ndarray:
                img = np.full((800, 1280, 3), 35, dtype=np.uint8)
                img[10:48, 60:1220] = 185  # bright top bar
                if not state["on_home"]:
                    # White top-left back chevron + top-right Home icon
                    img[:48, :58] = 240
                    img[28:32, 32:36] = 20
                    img[16:20, 42:46] = 20
                    img[40:44, 42:46] = 20
                    img[14:46, 1236:1268] = 235
                else:
                    # 16:10 (1280x800) active bottom tab tile at home.daily (x=535, y=722..786)
                    cx, _ = HOME_TAB_COORDS_720P["home.daily"]
                    img[722:786, cx - 70 : cx + 70] = 240
                return img

            def fake_ocr(_img: np.ndarray, _roi):
                if not state["on_home"]:
                    return [
                        {"text": "精选奖励", "confidence": 0.96, "box": [1080, 235, 110, 28]},
                        {"text": "11天22小时", "confidence": 0.95, "box": [510, 560, 120, 26]},
                        {"text": "全新组合包", "confidence": 0.92, "box": [1040, 16, 120, 22]},
                    ]
                # 16:10 bottom tabs at y=735..765 (> 720!)
                return [
                    {"text": "传奇通行证", "confidence": 0.98, "box": [70, 735, 110, 30]},
                    {"text": "赛季赛事", "confidence": 0.98, "box": [280, 735, 100, 30]},
                    {"text": "每日赛事", "confidence": 0.99, "box": [490, 735, 100, 30]},
                    {"text": "多人游戏", "confidence": 0.98, "box": [700, 735, 100, 30]},
                    {"text": "我的俱乐部", "confidence": 0.98, "box": [910, 735, 110, 30]},
                    {"text": "单人模式", "confidence": 0.98, "box": [1120, 735, 100, 30]},
                    {"text": "探索赛事", "confidence": 0.98, "box": [960, 590, 120, 36]},
                ]

            def on_tap(x: int, y: int, _c: int = 0) -> bool:
                taps.append((x, y))
                if y <= 60:
                    state["on_home"] = True
                return True

            port = CallableDevicePort(
                capture_fn=make_frame,
                ocr_fn=fake_ocr,
                tap_fn=on_tap,
                sleep_fn=lambda _s: None,
            )

            # Verify 16:10 (1280x800) Home screen identifies cleanly with y > 720 bottom tabs
            state["on_home"] = True
            home_frame = make_frame()
            obs_16_10 = identify_screen(home_frame, fake_ocr(home_frame, None))
            self.assertEqual(obs_16_10.node_id, "home.daily")

            # Now test cross-mode handoff from daily.gallery -> home.daily
            state["on_home"] = False
            self.assertTrue(ensure_home_handoff(port, root))
            self.assertTrue(state["on_home"])

            # Verify head + tail orchestration with mocked inner sessions & live Webhook payload capture
            webhook_posts: list[dict] = []

            def fake_opener(req, timeout=4.0):
                webhook_posts.append(json.loads(req.data.decode("utf-8")))
                return _FakeHTTPResponse(200)

            fake_free_rep = SimpleNamespace(
                to_dict=lambda: {
                    "shop_free_claimed": ["卡牌包", "狂飙寻宝"],
                    "daily_goals_claimed": ["完成3场比赛"],
                    "club_milestones_claimed": 0,
                    "legend_pass_claimed": True,
                }
            )
            fake_th_rep = SimpleNamespace(
                to_dict=lambda: {"status": "ok", "tosses_performed": 3, "final_toss_progress": [3, 3]}
            )

            with (
                patch("ma9_agent.daily_routine.FreeRewardsSession") as mock_fr,
                patch("ma9_agent.daily_routine.TreasureHuntSession") as mock_th,
            ):
                mock_fr.return_value.run.return_value = fake_free_rep
                mock_th.return_value.run.return_value = fake_th_rep

                head_out = run_routine_head(port, root, reset_session=True)
                self.assertEqual(head_out["stage"], "head")
                self.assertEqual(len(head_out["free_rewards"]["shop_free_claimed"]), 2)

                tail_out = run_routine_tail(port, root, opener_fn=fake_opener)
                self.assertEqual(tail_out["stage"], "tail")
                self.assertTrue(tail_out["parked_home"])
                self.assertEqual(tail_out["treasure_hunt"]["tosses_performed"], 3)
                self.assertTrue(tail_out["webhook"]["sent"])
                self.assertEqual(len(webhook_posts), 1)
                self.assertIn("日常赛事与福利收尾已完成", webhook_posts[0]["text"]["content"])

            opts = routine_options(SimpleNamespace(get_node_data=lambda _k: None), '{"stage":"tail"}')
            self.assertEqual((opts.stage, opts.run_treasure, opts.run_free_rewards), ("tail", True, True))


if __name__ == "__main__":
    unittest.main()
