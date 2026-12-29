"""Offline daily.cups regression for a preview that enters another event."""
from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import Mock

import numpy as np

from engine_kit import Rig, Screen, spec
from ma9_agent.engine.daily_event_flow import CupsEventJob
from ma9_agent.engine.daily_event_host import DailyEventHost
from ma9_agent.engine.evidence import Observation, Sighting
from ma9_agent.engine.gallery_navigation import GallerySweep, gallery_failure
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.recovery import Fault


ROOT = Path(__file__).resolve().parents[2]
CANVASES = ((1280, 720), (1280, 802), (1560, 720), (1584, 720), (1600, 720), (1606, 720))


def gallery(width, height):
    frame = np.full((height, width, 3), 45, np.uint8)
    frame[:55] = 185
    return Sighting(Observation(1, 0., frame), "daily_gallery")


class CupsGalleryTests(unittest.TestCase):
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
        expected = ((Fault.TRANSIENT, "gallery_search_unconfirmed") if repeat
                    else (Fault.HOST, "gallery_input_unconfirmed"))
        self.assertEqual((outcome.fault, outcome.result), expected, rig.events)
        self.assertEqual((sweep.direction, sweep.edges, sweep.complete), (1, 1, False))
        self.assertEqual(sweep.unconfirmed, not repeat)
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
                self.assertEqual(taps, [(560, 575)])

    def test_repeated_hub_returns_do_not_reset_search_budget(self):
        back, taps = self.run_preview(gallery(1584, 720), "daily_hunt_hub", repeat=True)
        self.assertEqual((len(back), len(taps)), (20, 20))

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
                self.assertEqual(gallery_failure(seen, sweep), "gallery_input_unconfirmed")
