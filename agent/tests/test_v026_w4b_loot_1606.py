"""Offline Daily Loot launch checks. No controller, ledger writes or input dispatch."""
from dataclasses import replace
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent.daily_event_screen import _scaled_template, image_folder
from ma9_agent.device_port import CallableDevicePort
from ma9_agent.engine.car_picker import PickerResult, PickerStatus
from ma9_agent.engine.chart import Finish, Go, Press, Wait
from ma9_agent.engine.evidence import Car, Control, Observation, PageCatalog, PageRead, PageSpec
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.host import Host
from ma9_agent.engine.loot_flow import (
    LootJob, LootRound, at_daily_gallery, at_loot_approach_hub, at_loot_detail, at_loot_hub, seek_gallery,
)
from ma9_agent.engine.loot_host import LootHost
from ma9_agent.engine.loot_pages import LootDetailCatalog
from ma9_agent.engine.mp_pages import _start
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER
from ma9_agent.engine.purse import Purse
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame


ROOT = Path(__file__).resolve().parents[2]
IMAGES = image_folder(ROOT)


def row(text, box, confidence=.99):
    return dict(text=text, confidence=confidence, box=list(box))


def line(frame, roi, *, model=""):
    return [row("0" if model == "english_v4" else "开始", roi)]


def launch(seen, preview=False):
    selection = PickerResult(PickerStatus.READY, car=Car.of(seen.facts))
    memo = LootRound(SimpleNamespace(), preview=preview, selection=selection)
    return at_loot_detail(SimpleNamespace(memo=memo, purse=Purse()), seen)


class GalleryClaimTests(unittest.TestCase):
    def test_expired_pack_has_no_entry_with_or_without_hint(self):
        from ma9_agent.engine.loot_pages import daily_gallery
        from ma9_agent.engine.gallery_semantics import footer_faces

        frame, layout = capture_canvas(np.full((720, 1584, 3), 40, np.uint8), safe_inset_left=71)
        x, y = layout.canvas_width//2, layout.canvas_height-50
        frame[y-210:y-16, x-98:x+98] = (175, 90, 45)
        frame[y-16:y+16, x-98:x+98] = (5, 205, 250)
        frame[y-70:y, x+80:x+86] = (5, 205, 250)
        frame[y+29:y+37, x-98:x+98] = (0, 245, 199)
        self.assertFalse(footer_faces(frame, gold=True))
        frame[y-10:y+18, x+115:x+285] = (5, 205, 250)
        rows = (row("每日车辆战利品", (x//5, 220, 340, 45)), row("每日车辆战利品活动规则", (x//5, 290, 470, 32)),
                row("可领取", (x-35, 390, 70, 32)), row("领取", (x-24, y-13, 48, 26)),
                row("领取", (x+175, y-10, 48, 26)))
        obs = Observation(1, 0., frame, rows)

        def entry(view):
            page = daily_gallery(view)
            return page and page.controls.get("战利品入口")

        for view in (obs, replace(obs, rows=rows[:2]+rows[3:])):
            for page in (daily_gallery(view), daily_gallery(view, root=ROOT)):
                self.assertFalse(page.facts["loot_selected"])
                self.assertEqual(page.facts["entry_state"], "expired")
                self.assertFalse({"战利品入口", "战利品卡片"} & page.controls.keys())
        for text in ("¥6", "蓝币", "代币", "购买", "充值", "确认", "30", "€", "₩", "USD", "6.00"):
            self.assertIsNone(entry(replace(obs, rows=rows+(row(text, (x+57, y-10, 28, 20), .12),))), text)
        for i in (0, 1, 3):
            self.assertIsNone(entry(replace(obs, rows=rows[:i]+rows[i+1:])))
        self.assertIsNone(entry(replace(obs, ocr_reused=True)))
        self.assertIsNone(entry(replace(obs, rows=rows+(row("2票", (x//3, 150, 40, 30)),))))
        self.assertIsNone(entry(replace(obs, frame=bind_capture(frame.copy(), layout=layout,
                                                              overlay=(x-5, y-5, x+5, y+5)))))
        no_gold = frame.copy()
        no_gold[y-16:y+16, x-98:x+98] = 0
        self.assertIsNone(entry(replace(obs, frame=no_gold)))
        frame[y-8:y+8, x+53:x+70] = (245, 125, 0)
        self.assertIsNone(entry(replace(obs)))
        frame[y-8:y+8, x+53:x+70] = (5, 205, 250)
        frame[y+27:] = 0
        self.assertIsNone(entry(replace(obs)))
        frame[y+29:y+37, x+115:x+285] = (0, 245, 199)
        self.assertIsNone(entry(replace(obs)))

    def test_expired_previews_do_not_consume_the_active_search(self):
        from ma9_agent.engine.gallery_navigation import GallerySweep
        from ma9_agent.engine.evidence import Sighting

        port = Mock(_sweep=GallerySweep())
        run = Mock(memo=LootRound(port, preview_requested=True, preview_uncertain=True), inputs=0, streak=2)
        run.clock.monotonic.return_value = 0.
        read = PageRead(facts=dict(entry_state="expired", loot_selected=False))
        seen = Sighting(Observation(1, 0.), "daily_gallery", read)
        for _ in range(12):
            self.assertEqual(at_daily_gallery(run, seen), Go("gallery_seek"))
            self.assertEqual(seek_gallery(run), Go("approach"))
            self.assertEqual(port._sweep.direction, 1)
        self.assertEqual(port.seek_gallery.call_count, 12)
        self.assertFalse(run.memo.preview_requested or run.memo.preview_uncertain)


class DetailProofTests(unittest.TestCase):
    def setUp(self):
        frame = np.full((720, 1606, 3), 48, np.uint8)
        frame[:, -1] = 0
        badge = _scaled_template(IMAGES / "daily_loot", "start_zero", 1605/1280).copy()
        h, w = badge.shape[:2]
        # Model independent icon and digit rounding without changing the template cache.
        shifted = cv2.warpAffine(badge, np.float32([[1, 0, -1.3], [0, 1, 0]]), (w, h),
                                 borderMode=cv2.BORDER_REPLICATE)
        split = round(w*.66)
        badge[:, split:] = shifted[:, split:]
        frame[603:603+h, 1370:1370+w] = badge
        self.obs = Observation(1, .1, frame, (row("开始", (1300, 615, 70, 38)),))
        self.facts = dict(zero_ticket_verified=False, price=None, playable=True,
                          fuel=6, tank=6, score=1738, touchdrive=True)
        page = PageRead(facts=self.facts, controls={"发车": Control("开始", (1335, 634))})
        self.base = PageCatalog([PageSpec("detail", lambda obs: page)])
        self.catalog = LootDetailCatalog(self.base, ROOT, line)

    def test_offset_needs_both_digit_reads_and_never_changes_original(self):
        self.assertFalse(_start(self.obs, IMAGES, line)[3])
        calls = []

        def read(frame, roi, *, model=""):
            if model:
                calls.append(roi)
            return line(frame, roi, model=model)

        seen = LootDetailCatalog(self.base, ROOT, read).read(self.obs)
        self.assertTrue(seen.facts["zero_ticket_verified"])
        self.assertFalse(self.facts["zero_ticket_verified"])
        self.assertEqual(calls, [(1421, 616, 25, 33), (1420, 616, 25, 33)])
        self.assertEqual(launch(seen).effect, Effect.START_RACE)
        self.assertEqual(launch(seen, True).result, "preview")

    def reject(self, obs, catalog=None):
        seen = (catalog or self.catalog).read(obs)
        self.assertFalse(seen.facts["zero_ticket_verified"])
        for preview in (True, False):
            self.assertNotIsInstance(launch(seen, preview), (Press, Finish))

    def test_never_discard_a_conflicting_row_or_line(self):
        for text in ("1", "2", "10", "¥", "￥", "蓝币"):
            with self.subTest(text=text):
                conflict = row(text, (1409, 615, 31, 33), .12)
                self.reject(replace(self.obs, rows=self.obs.rows + (conflict,)))
                for x in (1420, 1421):
                    def disagree(frame, roi, *, model=""):
                        if model and roi[0] == x:
                            return [row(text, roi)]
                        return line(frame, roi, model=model)
                    self.reject(self.obs, LootDetailCatalog(self.base, ROOT, disagree))
        for price in (1, 2, 10):
            self.facts["price"] = price
            self.reject(self.obs)

    def test_needs_fresh_unobscured_ink(self):
        for change in (dict(complete=False), dict(ocr_reused=True), dict(reused_from=1)):
            self.reject(replace(self.obs, **change))
        for reader in (None, lambda *args, **kwargs: []):
            self.reject(self.obs, LootDetailCatalog(self.base, ROOT, reader))
        for rect, color in (((1420, 616, 1446, 650), (18, 240, 185)),
                            ((1344, 617, 1360, 637), (235, 122, 0))):
            frame = self.obs.frame.copy()
            l, t, r, b = rect
            frame[t:b, l:r] = color
            self.reject(replace(self.obs, frame=frame))
        bind_capture(self.obs.frame, overlay=(1418, 616, 1446, 650))
        self.reject(replace(self.obs))

    def test_real_badges_and_roi_coverage_across_layouts(self):
        for width, height in ((1280, 720), (1280, 802), (1560, 720), (1584, 720), (1600, 720), (1606, 720)):
            for left in (0, 44, 59, 81):
                with self.subTest(width=width, height=height, left=left):
                    self.check_layout(width, height, left)

    def check_layout(self, width, height, left):
        frame, layout = capture_canvas(np.full((height, width, 3), 48, np.uint8), safe_inset_left=left)
        rois = DEFAULT_ROI_PROVIDER.rois_for("detail", frame)
        self.assertLessEqual(DEFAULT_ROI_PROVIDER.pixel_ratio("detail", frame), .255)
        scale = (width-left)/1280 if layout.is_ultrawide else height/720
        if layout.is_ultrawide:
            l, t, r, b = rois[0]
            self.assertLessEqual(l, left + round(695*scale))
            self.assertGreaterEqual(r, left + round(793*scale) + 26)
        for name in ("start_zero", "start_one", "start_two"):
            free = name == "start_zero"
            image = frame.copy()
            bind_capture(image, layout=layout)
            art = _scaled_template(IMAGES / ("daily_loot" if free else "daily_events"), name, scale)
            h, w = art.shape[:2]
            cx, cy = width-round(154*scale), height-round(72*scale)
            x, y = cx-(w//2 if free else round(92*scale)), cy-h//2
            image[y:y+h, x:x+w] = art
            if free:
                self.assertTrue(any(l <= x and t <= y and r >= x+w and b >= y+h for l, t, r, b in rois))
            obs = Observation(1, 0., image, (row("开始", (cx-round(84*scale), cy-19, 60, 38)),))
            self.assertIs(_start(obs, IMAGES, line)[3], free)
            if not free:
                self.reject(obs)


class RecordedLootTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import onnxruntime
        except ImportError as exc:
            raise unittest.SkipTest("optional ONNX Runtime unavailable") from exc
        from ma9_agent.ocr_models import verified_ocr_models
        from tools.replay_android_ocr import AndroidReplayOcr

        debug = ROOT.parents[1]
        cls.folder = Path(os.getenv("MA9_W4B_CAPTURES", debug / "v026_dual_qa_20261229/w3_mumu"))
        models = Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr"))
        if not (models / "det.onnx").is_file() or not cls.folder.is_dir():
            raise unittest.SkipTest("private W4-B captures or ONNX models unavailable")
        cls.ocr = AndroidReplayOcr(models)
        if not (models / "english_v4").is_dir():
            bundle = Path(os.getenv("MA9_ANDROID_BUNDLE", debug.parent / "android/app/src/main/assets/ma9_bundle"))
            if not verified_ocr_models(bundle):
                raise unittest.SkipTest("pinned English digit model unavailable")
            # The primary sessions and vocabulary were loaded above. Only the English reader is lazy.
            cls.ocr.models = bundle / "ocr"

    def replay(self, path, left=0, width=0):
        raw = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        if width:
            raw = cv2.resize(raw, (width, 720), interpolation=cv2.INTER_AREA)
        frame, _ = capture_canvas(raw, safe_inset_left=left)
        port = CallableDevicePort(capture_fn=lambda: frame, ocr_fn=self.ocr)
        host = Host(port, ROOT, modes=("daily.loot",), preview=True)
        catalog = LootDetailCatalog(host.observer.catalog, ROOT, host.read_line)
        return catalog.read(Observation(1, 0., frame, tuple(self.ocr(frame))))

    def review(self, seen, action, name, effect=Effect.OPEN):
        self.assertEqual((action.control, action.effect), (name, effect))
        gate = Gateway(None, self.fail, None)
        gate.tracker.push(seen)
        self.assertEqual(gate.review(name, effect).verdict, Verdict.SENT)

    def test_expired_club_returns_then_skips_the_pack_strip(self):
        feedback = self.folder.parent.parent / "beta_group_feedback_20261229"
        host = Mock()
        with patch.object(LootHost, "__post_init__", return_value=None):
            run = Mock(memo=LootRound(LootHost(host, None)), inputs=0, streak=3)
        club = self.replay(feedback / "Ori_faf6fd2785ddc5b9b506b2a0063171fb.jpg", 71)
        self.assertEqual(club.page, "loot_hub")
        self.assertEqual(set(club.read.controls), {"单人奖励", "返回"})
        run.clock.monotonic.return_value = 0.
        switch = at_loot_approach_hub(run, club)
        self.review(club, switch, "单人奖励")
        switch.on_dispatch({}, True)
        self.assertIsInstance(at_loot_hub(run, club), Wait)
        club = replace(club, obs=replace(club.obs, at=3.))
        x, y = club.read.controls["返回"].point
        self.assertLess(max(x, y), club.obs.frame.shape[0] / 5)
        back = at_loot_hub(run, club)
        self.review(club, back, "返回", Effect.BACK)
        self.assertEqual(back.then, "approach")
        back.on_dispatch({}, True)
        self.assertIsInstance(at_loot_hub(run, club), Wait)

        seen = self.replay(feedback / "iqoo15_loot_claimable_1584x720.png", 71)
        self.assertEqual((seen.page, seen.facts["entry_state"]), ("daily_gallery", "expired"))
        self.assertIn("29天22小时", seen.obs.text)
        self.assertFalse(seen.read.controls)
        self.assertEqual(at_daily_gallery(run, seen), Go("gallery_seek"))
        host.gateway.look.return_value = seen
        with patch("ma9_agent.engine.gallery_navigation.swipe_canvas", return_value=True) as swipe, \
                patch("ma9_agent.engine.gallery_navigation.settled_frame", return_value=seen.obs.frame):
            self.assertEqual(seek_gallery(run), Go("approach"))
            swipe.assert_called_once()
            _, start, end, _ = swipe.call_args.args
            self.assertGreater(start[0], end[0])

    def test_live_claim_opens_hub_and_solo_can_race(self):
        debug = self.folder.parent.parent
        run = Mock(memo=LootRound(None), inputs=0, last_input_at=0., streak=2)
        run.clock.monotonic.return_value = 0.
        gallery = self.replay(debug / "qa-v025-112-20261229/y700/32_vivo_loot_claim_selected.png")
        self.assertEqual(gallery.facts["entry_state"], "claim_ready")
        action = at_daily_gallery(run, gallery)
        self.review(gallery, action, "战利品入口")
        self.assertEqual(action.then, "entry_wait")
        action.on_dispatch({}, True)
        club = self.replay(debug / "beta_group_feedback_20261229/Ori_faf6fd2785ddc5b9b506b2a0063171fb.jpg", 71)
        switch = at_loot_hub(run, club)
        self.review(club, switch, "单人奖励")
        switch.on_dispatch({}, True)
        run.inputs = 1
        solo = self.replay(self.folder.parent / "v2_proactive_y700_16x10/11_loot.png")
        solo = replace(solo, obs=replace(solo.obs, at=3.))
        self.review(solo, at_loot_hub(run, solo), "选车")

    def test_current_card_to_zero_ticket_hub(self):
        qa = self.folder.parent
        tablet = qa / "v2_proactive_y700_16x10"
        for width, left, card, selected, hub in (
            (1606, 0, self.folder / "86_loot.png", self.folder / "87_loot_open.png", self.folder / "88_loot_hub.png"),
            (1584, 71, qa / "v2_mumu_3455472f/gallery3.png", self.folder / "87_loot_open.png",
             self.folder / "88_loot_hub.png"),
            (0, 0, tablet / "10_loot.png", tablet / "17_gallery.png", tablet / "11_loot.png"),
        ):
            with self.subTest(width=width):
                run = Mock(memo=LootRound(None), inputs=0, last_input_at=0., streak=2)
                run.clock.monotonic.return_value = 1.
                tile = self.replay(card, left, width)
                preview = at_daily_gallery(run, tile)
                self.review(tile, preview, "战利品卡片")
                preview.on_dispatch({}, True)
                gallery = self.replay(selected, left, width)
                self.review(gallery, at_daily_gallery(run, gallery), "战利品入口")
                self.assertEqual(gallery.read.controls["战利品入口"].label, "进入")
                race = self.replay(hub, left, width)
                self.assertEqual(race.page, "loot_hub")
                self.assertIn("今0", race.obs.text)
                self.review(race, at_loot_hub(run, race), "选车")
                detail = self.replay(self.folder / "92_loot_picker.png" if width else tablet / "13_loot.png",
                                     left, width)
                self.assertTrue(detail.facts["zero_ticket_verified"])
                self.assertEqual(launch(detail).effect, Effect.START_RACE)

    def test_logged_active_span_and_fractional_scale(self):
        for name in ("91_loot_detail.png", "92_loot_picker.png", "108_high_preview_detail.png"):
            raw = cv2.imdecode(np.fromfile(self.folder / name, np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(raw.shape[:2], (1080, 2408))
            for resize in ("fit", "fractional", "stretch"):
                with self.subTest(name=name, resize=resize):
                    if resize == "stretch":
                        frame = cv2.resize(raw, (1606, 720))
                    else:
                        pixels = cv2.resize(raw, (1605, 720)) if resize == "fit" else cv2.resize(raw, None, fx=2/3, fy=2/3)
                        frame = cv2.copyMakeBorder(pixels, 0, 0, 0, 1, cv2.BORDER_CONSTANT)
                    self.check_host(frame, name.startswith("91"), resize == "stretch")

    def check_host(self, frame, garage, stretch):
        port = CallableDevicePort(capture_fn=lambda: frame, ocr_fn=self.ocr)
        host = Host(port, ROOT, modes=("daily.loot",), preview=True)
        host.observer.catalog = LootDetailCatalog(host.observer.catalog, host.root, host.read_line)
        for mode in ("full", "roi"):
            host.observer.invalidate_cache()
            if mode == "roi":
                host.observer.hint_page("detail")
            seen = host.gateway.look(force_full=mode == "full")
            self.assertEqual(host.observer.last_roi_mode, mode)
            self.assertEqual(layout_of_frame(seen.obs.frame).active_right, 1606 if stretch else 1605)
            self.assertEqual(seen.facts["blue_tokens"], 42296)
            if garage:
                self.assertEqual(seen.page, "loot_garage")
                self.assertNotIn("发车", seen.read.controls)
                continue
            self.assertEqual(seen.page, "detail")
            self.assertEqual((seen.facts["score"], seen.facts["fuel"], seen.facts["tank"]), (1738, 6, 6))
            # Stretching to fill the padding can cause full OCR to report an explicit "10".
            if stretch and mode == "full" and any(r["text"] == "10" and r["box"][1] > 590 for r in seen.obs.rows):
                self.assertIsInstance(launch(seen), Wait)
                self.assertFalse(seen.facts["zero_ticket_verified"])
                continue
            self.assertTrue(seen.facts["zero_ticket_verified"])
            self.assertEqual(launch(seen).effect, Effect.START_RACE)
            self.assertEqual(launch(seen, True).result, "preview")

    def test_job_reviews_new_captures_and_restores_shared_observer(self):
        raw = cv2.imdecode(np.fromfile(self.folder / "108_high_preview_detail.png", np.uint8), 1)
        pixels = cv2.resize(raw, None, fx=2/3, fy=2/3)
        frame = cv2.copyMakeBorder(pixels, 0, 0, 0, 1, cv2.BORDER_CONSTANT)
        for preview in (False, True):
            port = CallableDevicePort(capture_fn=lambda: frame.copy(), ocr_fn=self.ocr)
            host = Host(port, ROOT, modes=("daily.loot",), preview=True)
            original = host.observer.catalog
            picked = PickerResult(PickerStatus.READY, car=Car(None, 1738, 6, 6))
            events = []
            job = LootJob(host.gateway, host.clock, SimpleNamespace(host=host, choose=lambda run: picked),
                          preview=preview, before_launch=lambda *args: "offline",
                          journal=lambda event, **fields: events.append((event, fields)))
            job.engine.chart = replace(job.engine.chart, start="choose")
            outcome = job.run()
            self.assertIs(host.observer.catalog, original)
            self.assertEqual(outcome.result, "preview" if preview else "cycle_withheld", events)
            checks = [fields for event, fields in events if event == "loot_start_check"]
            self.assertTrue(checks and checks[-1]["zero_ticket"] and checks[-1]["blue_read"], events)
