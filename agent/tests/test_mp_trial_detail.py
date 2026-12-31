import os
from dataclasses import replace
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
from engine_kit import Rig, Screen, VirtualClock
from engine_sim import SPECS
from test_engine_series import Table, see
from test_mp_event_runtime import intro, word
from test_mp_hub_layout import hub
from ma9_agent.engine.mp_flow import CLASSIC, Choice, Goal, MultiplayerJob, Selection
from ma9_agent.mp_event_pool import Event
from ma9_agent.mp_event_screen import locate_entry
from tools.replay_android_ocr import AndroidReplayOcr
from ma9_agent.engine.car_picker import TrialCardReader
from ma9_agent.engine.evidence import Car, Risk
from ma9_agent.engine.gateway import Observer
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, read_roi_batch
from ma9_agent.viewport import capture_canvas


class TrialReturn(TestCase):
    def test_transient_score_mismatch_waits_for_original_car(self):
        t = Table(self)
        choose = t.port.choose

        def flicker(league):
            picked = choose(league)
            frame, rows = t.boards["detail"]
            t.boards["flicker"] = frame, [dict(r, text="4,392") if r["text"] == "4,393" else r for r in rows]
            t.page, t.later = "flicker", [(t.clock.monotonic() + 1., "detail")]
            return picked

        with patch.object(t.port, "choose", flicker):
            self.assertEqual(t.run(preview=True).result, "preview")
        self.assertEqual([p for p, _ in t.taps], ["intro", "list"])

    def test_retry_excludes_rejected_car_without_leaving_garage(self):
        t = Table(self)
        card, = TrialCardReader(t.host.root, player_league="小白").read_visible(*t.boards["list"])
        other = replace(card, vehicle_id="second", title="Second", score=card.score - 1,
                        point=(card.point[0], card.point[1] + card.box[3]))
        t.after["list"][other.point] = "second"
        t.after["second"] = t.after["detail"]
        t.after["detail"] = {(40, 30): "list"}
        frame, rows = t.boards["detail"]
        t.boards["second"] = frame, [dict(r, text=f"{other.score:,}") if r["text"] == f"{card.score:,}" else r
                                     for r in rows]
        choose = t.port.choose

        def mismatch(league):
            first = choose(league)
            return replace(first, car=first.car._replace(figures=("different",)))

        with patch.object(t.port, "choose", mismatch), patch.object(TrialCardReader, "read_visible", return_value=(card, other)):
            outcome = t.run()
        self.assertEqual(outcome.result, "round")
        self.assertEqual([p for p, _ in t.taps[:5]], ["intro", "list", "detail", "list", "second"])
        self.assertEqual([pt for p, pt in t.taps if p == "list"], [card.point, other.point])
        self.assertEqual(len(t.phases), 1)

    def test_cutout_detail_handoff_with_android_onnx(self):
        root = Path(__file__).resolve().parents[2]
        qa = root.parents[1] / "v026_dual_qa_20261229/w3_mumu"
        raw = cv2.imread(str(qa / "49_mid_detail.png"))
        ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", Path(__file__).resolve().parents[2] / "assets/resource/model/ocr")))
        catalog = DEFAULT_REGISTRY.catalog_for(
            ["series.trial"], root=root, read_part=ocr,
            read_line=lambda f, r, **kw: ocr(f, r, only_rec=True, **kw))
        for width, inset in ((1584, 71), (1570, 81)):
            with self.subTest(width=width, inset=inset):
                resized = cv2.resize(raw, (width, raw.shape[0]), interpolation=cv2.INTER_AREA)
                frame, layout = capture_canvas(resized, safe_inset_left=inset)
                self.assertEqual(layout.safe_inset_left, inset)
                observer = Observer(lambda: frame, ocr, catalog, VirtualClock(), lambda: False,
                                    batch_roi=lambda f, rects: read_roi_batch(ocr, f, rects),
                                    roi_provider=DEFAULT_ROI_PROVIDER)
                chosen = Car.of(observer.look().facts)
                self.assertEqual((chosen.score, chosen.fuel, chosen.tank), (4963, 4, 4))
                self.assertEqual(len(chosen.figures), 4)
                for _ in range(2):
                    seen = observer.look(force_ocr=True)
                    self.assertEqual((seen.page, seen.risk.level), ("detail", Risk.CLEAR))
                    self.assertEqual(Car.of(seen.facts), chosen)
                    self.assertTrue(seen.facts["touchdrive"] and seen.facts["playable"])
                    self.assertIsNone(seen.facts["price"])
                    self.assertIn("发车", seen.read.controls)


class ClassicArrival(TestCase):
    def test_garage_before_lobby_checks(self):
        for goal, expected in ((Goal(), "empty"), (Goal(milestone=10), "goal")):
            lobby = Screen("lobby", dict(series=CLASSIC, league="黄金", rating=1200, milestone=11,
                                        blue_tokens=1, coins=1), buttons=("开始#选车",))
            garage = Screen("garage", buttons=("返回",))
            initial = iter((lobby, lobby))
            rig = Rig(SPECS, lambda: next(initial, lobby if rig.taps == ["返回"] else garage))
            self.addCleanup(rig.close)
            port = Mock()
            port.choose.return_value = Selection(Choice.EMPTY)
            outcome = MultiplayerJob(rig.gateway, rig.clock, port, goal).run()
            self.assertEqual(outcome.result, expected)
            self.assertEqual(rig.taps, ["返回", "开始#选车"] if expected == "empty" else ["返回"])
            self.assertEqual(port.choose.call_count, int(expected == "empty"))
            self.assertFalse(rig.ledger.in_flight)


class NewYearTrial(TestCase):
    def test_title_and_series_must_agree(self):
        for name in ("新年挑战赛", "特殊多人赛", "试驾挑战特殊多人赛"):
            for sub in ("大师系列赛", "周末系列赛", "世界系列赛", "特殊多人赛"):
                if sub == name:
                    continue
                with self.subTest(title=name, subtitle=sub):
                    def rename(rows):
                        return [dict(r, text={"试驾挑战": name, "大师系列赛": sub}.get(r["text"], r["text"])) for r in rows]
                    frame, rows = intro(Event.TRIAL)
                    seen = see(frame, rename(rows))
                    valid = sub in ("大师系列赛", "特殊多人赛")
                    self.assertEqual(seen.page == "series", valid)
                    if valid:
                        self.assertEqual((seen.facts["series"], seen.facts["title"]), (Event.TRIAL.value, name))
                    for weekend in (True, False):
                        cards = rename(hub(weekend)) + [word("俱乐部", 975, 676)]
                        board = see(frame, cards)
                        self.assertEqual(Event.TRIAL.value in board.read.controls, valid)
                        self.assertIsNone(locate_entry(cards + [word("已结束", 497 if weekend else 640, 300)], Event.TRIAL))

    def test_unlisted_regulated_model_requires_free_matching_detail(self):
        for change in ({}, {"ZENITH X7": "ZENITH X8"}, {"免费试驾": "升级"}, {"免费试驾": "购买"}):
            with self.subTest(change=change):
                t = Table(self)
                names = {"试驾挑战": "新年挑战赛", "ZENVO": "NOVUS", "AURORA AGIL": "ZENITH X7"}
                for k in ("intro", "list", "detail", "done"):
                    frame, rows = t.boards[k]
                    labels = [names.get(r["text"], r["text"]) for r in rows]
                    t.boards[k] = frame, [dict(r, text=change.get(v, v) if k == "detail" else v)
                                          for r, v in zip(rows, labels)]
                t.boards["list"][1].append(word("最高", 820, 397))
                result = t.run()
                self.assertEqual(len(t.phases), int(not change))
                if not change:
                    self.assertEqual(result.result, "round")
                    self.assertEqual(result.facts["selection"]["vehicle_id"], "trial:novuszenithx7")
