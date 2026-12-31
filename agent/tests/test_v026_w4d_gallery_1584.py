"""Offline daily.cups regression for a preview that enters another event."""
from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from engine_kit import Rig, Screen, VirtualClock, spec
from ma9_agent.engine.chart import Go
from ma9_agent.engine.daily_event_flow import CUPS_EVENT_CHART, CupsEventJob, CupsRound
from ma9_agent.engine.daily_event_host import DailyEventHost
from ma9_agent.engine.evidence import Observation, Sighting
from ma9_agent.engine.gallery_navigation import GallerySweep, gallery_failure
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.recovery import Fault


ROOT = Path(__file__).resolve().parents[2]
CANVASES = ((1280, 720), (1280, 802), (1560, 720), (1584, 720), (1600, 720), (1606, 720))


def gallery(width, height):
    frame = np.full((height, width, 3), 45, np.uint8)
    frame[:55] = 185
    return Sighting(Observation(1, 0., frame), "daily_gallery")


class CupsGalleryTests(unittest.TestCase):
    def test_selected_hunt_confirmed_by_fresh_full_gallery(self):
        import os
        from types import SimpleNamespace
        from ma9_agent.engine.daily_event_flow import HuntRound, _seek_gallery
        from ma9_agent.engine.gallery_semantics import footer_faces
        from ma9_agent.engine.gateway import Gateway, Observer
        from ma9_agent.engine.ledger import StartLedger
        from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, read_roi_batch
        from ma9_agent.viewport import capture_canvas
        from tools.replay_android_ocr import AndroidReplayOcr, DEFAULT_MODELS

        qa = ROOT.parents[1] / "v026_dual_qa_20261229/v3_mumu_5e2ee592"
        ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", DEFAULT_MODELS)))
        line = lambda f, box, **kw: ocr(f, box, only_rec=True, **kw)
        catalog = DEFAULT_REGISTRY.catalog_for(("daily.hunt",), root=ROOT, read_line=line, read_part=ocr)
        for name in ("view_5", "hunt_boundary"):
            with self.subTest(name=name):
                frame, _ = capture_canvas(cv2.imdecode(np.fromfile(qa / (name + ".png"), np.uint8), 1))
                clock = VirtualClock()
                host = Mock(root=ROOT, data_root=ROOT, clock=clock, read_line=line, read_part=ocr)
                observer = Observer(lambda: frame, ocr, catalog, clock, lambda: False, roi=ocr,
                                    batch_roi=lambda f, rects: read_roi_batch(ocr, f, rects),
                                    roi_provider=DEFAULT_ROI_PROVIDER)
                host.gateway = Gateway(observer, host.tap, StartLedger(None, clock.wall))
                port = DailyEventHost(host, Mock(bundle={}), mode_key="daily.hunt", event_arg="hunt", preview=True)
                run = SimpleNamespace(memo=HuntRound(port, preview=True))
                self.assertEqual(_seek_gallery(run), Go("approach"))
                self.assertEqual((observer.full_ocr_calls, observer.roi_ocr_calls), (2, 0))
                self.assertEqual(port.hunt_session.title, "Lamborghini Miura Concept")
                host.tap.assert_called_once()
                px, py = host.tap.call_args.args
                (x, y, w, h), = footer_faces(frame)
                self.assertGreater(px, 1000)
                self.assertTrue(x <= px < x+w and y <= py < y+h)
                self.assertIsNone(port._sweep.pending_art)
                obs = Observation(3, 2., frame, tuple(ocr(frame)))
                self.assertTrue(any(t.text == "领取" and t.x > x+w for t in obs.evidence.words))
                self.assertEqual(port._match_gallery_entry(obs).point, (px, py))
                misplaced = tuple(dict(r, box=[x-w, y, 50, h]) if r["text"] == "进入" else r for r in obs.rows)
                self.assertIsNone(port._match_gallery_entry(replace(obs, rows=misplaced)))
                if name == "hunt_boundary":
                    toast, = (r for r in obs.rows if "未能确认" in r["text"])
                    for changed in (dict(toast, text=toast["text"] + "确认支付"), dict(toast, box=[x, y, w, h])):
                        rows = tuple(changed if r is toast else r for r in obs.rows)
                        self.assertIsNone(port._match_gallery_entry(replace(obs, rows=rows)))
                for text in ("确认", "确认购买", "补充票券", "蓝币10", "¥6"):
                    extra = dict(text=text, confidence=.99, box=[x, y, w, h])
                    self.assertIsNone(port._match_gallery_entry(replace(obs, rows=(*obs.rows, extra))), text)

    def test_proactive_hunt_and_condition_entry_replay(self):
        import os
        from types import SimpleNamespace
        from ma9_agent.daily_events import DailyEvents
        from ma9_agent.engine.daily_event_flow import ConditionRound, HuntRound, _at_gallery, _seek_gallery
        from ma9_agent.engine.daily_event_pages import match_gallery_daily_entry
        from ma9_agent.engine.gallery_semantics import footer_faces
        from ma9_agent.viewport import capture_canvas
        from tools.replay_android_ocr import AndroidReplayOcr, DEFAULT_MODELS

        qa = ROOT.parents[1] / "v026_dual_qa_20261229/v2_proactive_matrix_mumu/repro_samples"
        ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", DEFAULT_MODELS)))
        for kind, name, car in (("hunt", "hunt_current", "Lamborghini Miura Concept"),
                                ("hunt", "hunt_next", "Nissan Z GT4"),
                                ("condition", "swipe_1", None), ("condition", "boundary", None)):
            with self.subTest(name=name):
                raw = cv2.imdecode(np.fromfile(qa / kind / (name + ".png"), np.uint8), 1)
                frame, _ = capture_canvas(raw)
                obs = Observation(1, 0., frame, tuple(ocr(frame)))
                mode = "daily." + kind
                catalog = DEFAULT_REGISTRY.catalog_for((mode,), root=ROOT)
                host = Mock(root=ROOT, data_root=ROOT, clock=VirtualClock(), read_line=None, read_part=None)
                port = DailyEventHost(host, Mock(bundle={}), mode_key=mode, event_arg=kind, preview=True)
                memo = (HuntRound if car else ConditionRound)(port, preview=True)
                run = SimpleNamespace(memo=memo, inputs=0, streak=1, purse=Mock())
                seen = catalog.read(obs)
                self.assertEqual(seen.page, "daily_gallery")
                self.assertNotEqual(_at_gallery(run, seen), Go("gallery_seek"))
                run.streak = 3 if car else 2
                self.assertEqual(_at_gallery(run, seen), Go("gallery_seek"))
                fresh = Observation(2, 1., frame, tuple(ocr(frame)))
                host.gateway.look.side_effect = [seen, catalog.read(fresh)]
                self.assertEqual(_seek_gallery(run), Go("approach"))
                host.tap.assert_called_once()
                point = host.tap.call_args.args
                if name == "swipe_1":
                    self.assertTrue(any(w.text == "09天20小时" and abs(w.x-point[0]) < w.width/2
                                        and w.y < point[1] for w in obs.evidence.words))
                    continue
                btn = port._match_gallery_entry(obs)
                self.assertEqual((btn.label, btn.point), ("进入", point))
                (x, y, w, h), = footer_faces(frame)
                self.assertTrue(x <= point[0] < x+w and y <= point[1] < y+h)
                self.assertTrue(any(t.text == "领取" and t.x > x+w for t in obs.evidence.words))
                if car:
                    self.assertEqual((btn.title, btn.ranked, port.hunt_session.title), (car, False, car))
                    legacy = object.__new__(DailyEvents)
                    legacy.frame, legacy.rows, legacy.vehicles = frame, obs.rows, port._vehicles
                    legacy.hunt, legacy.event, legacy.hunt_car = True, None, None
                    self.assertEqual(legacy.enter_point(), point)
                    self.assertIsNone(match_gallery_daily_entry(obs, ranking=True, vehicles=port._vehicles))
                    # The ticket icon may be read as 今 with much higher confidence on a fresh pass.
                    rows = tuple(dict(r, confidence=.99) if r["text"] == "今2" else r for r in obs.rows)
                    inset, _ = capture_canvas(raw, safe_inset_left=81)
                    self.assertEqual(port._match_gallery_entry(replace(obs, rows=rows, frame=inset)), btn)
                for label in ("确认购买", "补充票券", "¥6", "蓝币10"):
                    offer = dict(text=label, confidence=.99, box=[x, y, w, h])
                    self.assertIsNone(port._match_gallery_entry(replace(obs, rows=(*obs.rows, offer))))

    def test_recorded_gallery_and_upcoming_title_variants(self):
        import os
        from ma9_agent import daily_event_screen as screen
        from ma9_agent.engine.daily_event_pages import match_gallery_daily_entry
        from ma9_agent.engine.gallery_navigation import can_scroll_gallery
        from ma9_agent.viewport import capture_canvas
        from tools.replay_android_ocr import AndroidReplayOcr, DEFAULT_MODELS

        qa = ROOT.parents[1] / "v026_dual_qa_20261229"
        path = qa / "v2_mumu_3455472f/repro_samples/cup_seek.png"
        models = Path(os.getenv("MA9_OCR_MODELS", DEFAULT_MODELS))
        if not path.is_file() or not (models / "det.onnx").is_file():
            self.skipTest("private MuMu captures and OCR models required")
        frame, _ = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), 1))
        rows = tuple(AndroidReplayOcr(models)(frame))
        catalog = DEFAULT_REGISTRY.catalog_for(("daily.cups",), root=ROOT)
        self.assertEqual(sum(r["text"] == "冬至庆典" for r in rows), 1)
        self.assertEqual(catalog.read(Observation(1, 0., frame, rows)).page, "daily_gallery")
        vehicles = screen.catalog(ROOT)
        # Vary the selected heading and rules. Keep real HUD, countdowns and controls.
        for heading, hunt in (("寻车赛事：Nissan GT-R Nismo", "Nissan GT-R Nismo"),
                              ("史诗寻车：Mazda RX-7 Spirit R", "Mazda RX-7 Spirit R"),
                              ("巅峰赛事：Nissan GT-R Nismo", None), ("新年登录礼", None),
                              ("周末爆冲：Mazda RX-7 Spirit R", None), ("极速回溯：Pagani Huayra R", None),
                              ("狂飙寻宝：Koenigsegg Chimera", None)):
            with self.subTest(heading=heading):
                variant = tuple(dict(r, text=heading) if r["text"] == "冬至庆典" else r for r in rows)
                obs = Observation(2, 1., frame, variant)
                seen = catalog.read(obs)
                self.assertEqual(seen.page, "daily_gallery")
                self.assertTrue(can_scroll_gallery(seen))
                self.assertEqual(screen.event_title(variant, vehicles, True, frame=frame), hunt)
                entry = match_gallery_daily_entry(obs, hunt_any=True, vehicles=vehicles)
                self.assertEqual(getattr(entry, "title", None), hunt)
                self.assertEqual(match_gallery_daily_entry(obs) is not None, heading.startswith("极速回溯"))
                self.assertIsNone(match_gallery_daily_entry(obs, ranking=True, vehicles=vehicles))
                if hunt:
                    self.assertEqual(match_gallery_daily_entry(obs, car_name=hunt, vehicles=vehicles), entry)
                    self.assertIsNone(match_gallery_daily_entry(obs, car_name="Nissan Z GT4", vehicles=vehicles))
                    self.assertIsNone(match_gallery_daily_entry(obs, keyword=hunt))
                for rule in ("寻车竞赛", "专属排名赛事", "史诗寻车活动规则", "寻车赛事活动规则"):
                    detail = tuple(dict(r, text=rule) if "参与活动" in r["text"] else r for r in variant)
                    ruled = replace(obs, rows=detail)
                    self.assertIsNone(match_gallery_daily_entry(ruled))
                    ranked = match_gallery_daily_entry(ruled, ranking=True, vehicles=vehicles)
                    self.assertEqual(ranked is not None, rule == "寻车竞赛" and heading.startswith("巅峰赛事"))
                    if hunt and rule.startswith(heading[:4]):
                        self.assertEqual(match_gallery_daily_entry(ruled, hunt_any=True, vehicles=vehicles), entry)
                dialog = dict(text="确认购买", confidence=.99, box=[745, 320, 90, 30])
                blocked = replace(obs, rows=(*variant, dialog))
                self.assertFalse(can_scroll_gallery(catalog.read(blocked)))
                self.assertIsNone(match_gallery_daily_entry(blocked, hunt_any=True, vehicles=vehicles))

    def test_fast_scan_requires_fresh_full_gallery_and_cannot_certify_absence(self):
        host = Mock(root=ROOT, data_root=ROOT, clock=VirtualClock())
        port = DailyEventHost(host, Mock(bundle={}), event_arg="cups", preview=True)
        sweep, seen = port._sweep, gallery(1584, 720)
        host.observer.seq = seen.obs.seq
        host.observer.glance.return_value = seen.obs
        host.observer.last_roi_mode = "roi"
        self.assertFalse(sweep.can_scan_cups(port, seen))
        host.observer.last_roi_mode = "full"
        for weak in (replace(seen, obs=replace(seen.obs, ocr_reused=True)),
                     replace(seen, read=replace(seen.read, provisional=True)),
                     replace(seen, spec=spec("daily_gallery", modal=True))):
            self.assertFalse(sweep.can_scan_cups(port, weak))
        sweep.direction, sweep.edges = 1, 1
        with patch("ma9_agent.engine.gallery_navigation.swipe_canvas", return_value=True):
            self.assertTrue(sweep.scan_cups(port, seen))
        self.assertFalse(sweep.complete)
        self.assertFalse(sweep.can_scan_cups(port, seen))
        self.assertEqual((sweep.direction, sweep.edges), (-1, 1))
        sweep.reset()
        self.assertTrue(sweep.can_scan_cups(port, seen))

    def test_full_hub_return_scans_right_directly_until_cup_art(self):
        for grade in ("c", "b"):
            with self.subTest(grade=grade):
                host = Mock(root=ROOT, data_root=ROOT, clock=VirtualClock())
                port = DailyEventHost(host, Mock(bundle={}), event_arg="cups", preview=True)
                back = (("condition_event_hub", ()), "返回", Effect.BACK)
                run = Mock(memo=CupsRound(port), inputs=1, last_press=(back, 0.), streak=2)
                approach = CUPS_EVENT_CHART.states["approach"]
                self.assertGreaterEqual(approach.frames, 2)
                seek = CUPS_EVENT_CHART.states["gallery_seek"].run
                host.observer.last_roi_mode = "full"
                first, middle, target = (gallery(1584, 720) for _ in range(3))
                for view, shade in zip((first, middle, target), (45, 75, 105)):
                    view.obs.frame[530:620] = shade
                    view.obs.frame[482:510, 281:404] = (67, 0, 249)
                art = cv2.imdecode(np.fromfile(port._ev_dir / f"cup_{grade}.png", np.uint8), 1)
                h, w = art.shape[:2]
                target.obs.frame[543:543+h, 326:326+w] = art
                port._sweep.pending_art = np.zeros((24, 80, 3), np.uint8)
                directions = []

                def drag(host, start, end, duration):
                    directions.append((start[0] > end[0], start[0]-end[0], duration))
                    return True

                with patch("ma9_agent.engine.gallery_navigation.swipe_canvas", drag):
                    host.observer.glance.side_effect = [middle.obs]*2 + [target.obs]*2
                    def look(*, force_full):
                        self.assertTrue(force_full)
                        host.observer.seq += 1
                        return replace(view, obs=replace(view.obs, seq=host.observer.seq))
                    host.gateway.look.side_effect = look
                    for seq, view in zip((1, 3, 4), (first, middle, target)):
                        host.observer.seq = seq
                        view = replace(view, obs=replace(view.obs, seq=seq))
                        self.assertEqual(approach.on["daily_gallery"](run, view), Go("gallery_seek"))
                        self.assertEqual(seek(run), Go("approach"))
                        run.inputs = 0
                        if seq < 4:
                            host.gateway.look.assert_not_called()
                            host.tap.assert_not_called()
                            self.assertIsNone(port._sweep.pending_art)
                self.assertEqual(directions, [(True, 960, 280)] * 2)
                host.gateway.look.assert_called_once_with(force_full=True)
                host.tap.assert_called_once_with(362, 575)
                self.assertIsNotNone(port._sweep.pending_art)

    def run_preview(self, seen, destination, *, repeat=False):
        pages = DEFAULT_REGISTRY.catalog_for(("daily.cups",)).pages.values()
        specs = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in pages]
        current = Screen("daily_gallery")

        def back(x, y):
            nonlocal current
            current = Screen("daily_gallery")
            return True

        rig = Rig(specs, lambda: current, back)
        self.addCleanup(rig.close)

        def preview(x, y):
            nonlocal current
            if destination and (repeat or not port._inspected_tiles):
                current = Screen(destination, buttons=("返回",))
            return True

        def choice(frame, directory, inspected, *, allow_slots, rows):
            self.assertTrue(allow_slots)
            x = 560 - 180 * (len(inspected) % 2)
            return x, False, frame[-180:-110, x-50:x+50]

        # Rig handles chart navigation. The delegated gallery reader gets the same poster on every visit.
        host = Mock(root=ROOT, data_root=ROOT, clock=rig.clock, tap=Mock(side_effect=preview))
        host.gateway.look.return_value = seen
        port = DailyEventHost(host, Mock(bundle={}), event_arg="cups", preview=True)
        port.cups_rotation.preview_tile = choice
        sweep = port._sweep
        sweep.direction, sweep.edges = 1, 1
        outcome = CupsEventJob(rig.gateway, rig.clock, port, target_grade="cups", preview=True,
                               journal=rig.journal).run()
        # Both distinct slots are exhausted before the old 20-visit budget.
        expected = (Fault.HOST, "gallery_input_unconfirmed")
        self.assertEqual((outcome.fault, outcome.result), expected, rig.events)
        self.assertEqual((sweep.direction, sweep.edges, sweep.complete), (1, 1, False))
        self.assertTrue(sweep.unconfirmed)
        self.assertEqual(len(port._inspected_tiles), host.tap.call_count)
        return rig.taps, [call.args for call in host.tap.call_args_list]

    def test_hub_back_consumes_only_the_preview_that_opened_it(self):
        for width, height in CANVASES:
            with self.subTest(width=width, height=height):
                back, taps = self.run_preview(gallery(width, height), "condition_event_hub")
                self.assertEqual(back, ["返回"])
                self.assertEqual(taps, [(560, height-145), (380, height-145)])

    def test_frozen_gallery_or_unrelated_back_does_not_confirm_preview(self):
        for destination in (None, "daily_event_garage"):
            with self.subTest(destination=destination):
                back, taps = self.run_preview(gallery(1584, 720), destination)
                self.assertEqual(back, ["返回"] if destination else [])
                self.assertEqual(taps, [(560, 575), (380, 575)])

    def test_repeated_hub_returns_do_not_reset_search_budget(self):
        back, taps = self.run_preview(gallery(1584, 720), "daily_hunt_hub", repeat=True)
        self.assertEqual(back, ['返回', '返回'])
        self.assertEqual(taps, [(560, 575), (380, 575)])

    def test_weak_or_blocked_return_cannot_clear_pending_preview(self):
        seen = gallery(1584, 720)
        buy = dict(text="确认购买", confidence=.99, box=[745, 320, 90, 30])
        weak = [
            replace(seen, obs=replace(seen.obs, complete=False)),
            replace(seen, obs=replace(seen.obs, ocr_reused=True)),
            replace(seen, obs=replace(seen.obs, reused_from=1)),
            replace(seen, read=replace(seen.read, provisional=True)),
            replace(seen, read=replace(seen.read, facts={"guide": True})),
        ]
        blocked = [replace(seen, spec=spec("daily_gallery", modal=True)),
                   replace(seen, obs=replace(seen.obs, rows=(buy,)))]
        for frames, reason in ((weak, "gallery_search_unconfirmed"), (blocked, "gallery_risk")):
            for frame in frames:
                sweep = GallerySweep()
                tile = seen.obs.frame[540:610, 510:610]
                self.assertTrue(sweep.preview(Mock(_inspected_tiles=[]), seen, (560, False, tile)))
                sweep.confirm_hub_return(frame)
                self.assertEqual(gallery_failure(frame, sweep), reason)
                self.assertIsNotNone(sweep.pending_art)
                self.assertFalse(sweep.can_preview(560))
                self.assertIsNone(gallery_failure(seen, sweep))
                self.assertIsNone(sweep.pending_art)
                self.assertFalse(sweep.can_preview(560))
