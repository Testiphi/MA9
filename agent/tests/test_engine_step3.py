"""Unit and security tests for Step 3:
1. Controlled static-frame OCR deduplication (`Observer` / `Gateway` / `Purse`);
2. Pure-data external resource hot-override layer (`engine/resource_pack.py`);
3. Desensitized diagnostic & ledger aggregator (`engine/dashboard_data.py` & `status_server.py`).
"""
from __future__ import annotations

import json
from http.client import HTTPConnection
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import cv2
import numpy as np

from engine_kit import EPOCH, VirtualClock
from test_engine_daily_cups_and_host import _cup_hub_frame
from test_engine_pages import J50, ROOT, shot
from ma9_agent.engine.chart import Budget, Chart, Engine, Finish, Press, State, Wait
from ma9_agent.engine.daily_event_host import DailyEventHost
from ma9_agent.engine.daily_event_pages import build_daily_events_page_pack
from ma9_agent.engine.dashboard_data import build_dashboard_snapshot
from ma9_agent.engine.evidence import Control, Observation, PageCatalog, PageRead, PageSpec, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Observer
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER
from ma9_agent.engine.ledger import BOOKED, UNRESOLVED, Receipt, StartLedger
from ma9_agent.engine.loot_pages import build_daily_loot_page_pack
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.resource_pack import (
    ResourceImageDir,
    ResourceResolver,
    build_override_pack,
    install_override_pack,
    normalize_rel_path,
    override_status,
    resolve_resource,
)
from ma9_agent.engine.resource_updater import (
    import_local_override_pack,
    pull_online_override_pack,
)
from ma9_agent.loot_replay import daily_replay, load_loot_rules
from ma9_agent.runtime_config import RuntimeConfig, load_resolved_strategies
from ma9_agent.status_server import start_local


def _make_rendered_lobby_frame(width: int = 1280, height: int = 720) -> np.ndarray:
    """Create a realistic textured dark-UI lobby frame (non-blank dynamic range)."""
    frame = np.full((height, width, 3), 28, dtype=np.uint8)
    frame[:54, :] = (46, 52, 68)
    frame[int(height * 0.22):int(height * 0.72), int(width * 0.08):int(width * 0.48)] = (62, 78, 108)
    frame[height - 96:height - 24, width - 250:width - 44] = (36, 175, 120)
    cv2.putText(frame, "WORLD SERIES", (int(width * 0.10), int(height * 0.30)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.9, (225, 232, 245), 2)
    return frame


class ControlledStaticOcrSkipTests(unittest.TestCase):
    """Anchor-ROI Observer hot path, modal escalation, foreign_input invalidation, and Purse safety."""

    def _lobby_catalog(self) -> PageCatalog:
        spec = PageSpec(
            "lobby",
            lambda o: PageRead(
                ("classic",),
                {"blue_tokens": 1200, "coins": 50000},
                {"选车": Control("开始", (1110, 650), (120, 48), navigates=True)},
            ) if "世界系列赛" in o.text else None,
            rotating=True,
        )
        return PageCatalog((spec,), visual=lambda _f: False)

    def test_known_page_batch_roi_cuts_pixels_and_two_miss_recovers_full_frame(self):
        clock = VirtualClock()
        detail_frame, detail_rows = shot(J50)
        stand_frame, stand_rows = shot("结算_成绩")
        stream = [
            (detail_frame, detail_rows),
            (detail_frame, detail_rows),
            (detail_frame, detail_rows),
            (stand_frame, stand_rows),
            (stand_frame, stand_rows),
        ]
        idx = [0]

        def capture():
            clock.sleep(0.05)
            item = stream[min(idx[0], len(stream) - 1)]
            idx[0] += 1
            return item[0].copy()

        def full_rec(_im):
            clock.sleep(0.45)
            return list(stream[idx[0] - 1][1])

        def batch_rec(_im, rects):
            clock.sleep(0.10)
            rows = stream[idx[0] - 1][1]
            return [
                dict(r) for r in rows
                if any(l <= r["box"][0] + r["box"][2] / 2 <= r_ and t <= r["box"][1] + r["box"][3] / 2 <= b
                       for l, t, r_, b in rects)
            ]

        cat = PageCatalog(multiplayer_pages(ROOT))
        obs = Observer(capture, full_rec, cat, clock, lambda: False,
                       batch_roi=batch_rec, roi_provider=DEFAULT_ROI_PROVIDER)
        s1 = obs.look()
        self.assertEqual((s1.page, obs.last_roi_mode, obs.full_ocr_calls, obs.roi_ocr_calls), ("detail", "full", 1, 0))
        s2 = obs.look()
        self.assertEqual((s2.page, obs.last_roi_mode, obs.full_ocr_calls, obs.roi_ocr_calls), ("detail", "roi", 1, 1))
        self.assertLessEqual(obs.last_pixel_ratio, 0.255)
        s3 = obs.look()
        self.assertEqual((s3.page, obs.last_roi_mode, obs.roi_ocr_calls), ("detail", "roi", 2))
        s4 = obs.look()  # Silent jump -> miss #1
        self.assertEqual((s4.page, obs.full_ocr_calls), (None, 1))
        s5 = obs.look()  # Miss #2 -> auto L2 full-frame recovery!
        self.assertEqual((s5.page, obs.last_roi_mode, obs.full_ocr_calls), ("standings", "full", 2))

    def test_faint_price_buy_badge_or_modal_dim_anywhere_100_percent_escalates_l1_to_l2(self):
        for width, height in ((1280, 720), (1280, 802)):
            base = _make_rendered_lobby_frame(width, height)
            dy = (height - 720) // 2
            cases = (
                ("center_$99", {"text": "$99", "confidence": 0.91, "box": [560, 320 + dy, 48, 22]}),
                ("center_BUY", {"text": "BUY", "confidence": 0.92, "box": [560, 330 + dy, 48, 22]}),
                ("center_buy_cn", {"text": "购买", "confidence": 0.95, "box": [560, 320 + dy, 48, 24]}),
                ("modal_confirm", {"text": "确认购买", "confidence": 0.96, "box": [540, 535 + dy, 96, 28]}),
            )
            for label, injected_row in cases:
                with self.subTest(res=f"{width}x{height}", hazard=label):
                    clock = VirtualClock()
                    cur = {"rows": [
                        {"text": "世界系列赛", "confidence": 0.99, "box": [120, 140, 160, 36]},
                        {"text": "开始", "confidence": 0.99, "box": [1060, height - 88, 100, 36]},
                    ]}

                    def batch_rec(_im, rects, cur=cur):
                        return [
                            dict(r) for r in cur["rows"]
                            if any(l <= r["box"][0] + r["box"][2] / 2 <= r_ and t <= r["box"][1] + r["box"][3] / 2 <= b
                                   for l, t, r_, b in rects)
                        ]

                    obs = Observer(
                        lambda b=base, clock=clock: (clock.sleep(0.05) or b.copy()),
                        lambda _im, cur=cur: list(cur["rows"]),
                        self._lobby_catalog(), clock, lambda: False,
                        batch_roi=batch_rec, roi_provider=DEFAULT_ROI_PROVIDER,
                    )
                    s1 = obs.look()
                    self.assertEqual((s1.page, obs.last_roi_mode), ("lobby", "full"))
                    s2 = obs.look()
                    self.assertEqual((s2.page, obs.last_roi_mode), ("lobby", "roi"))
                    calls_before = obs.full_ocr_calls

                    cur["rows"] = [*cur["rows"], injected_row]
                    s3 = obs.look()
                    self.assertEqual(obs.last_roi_mode, "full", f"{label} must escalate L1 -> L2")
                    self.assertEqual(obs.full_ocr_calls, calls_before + 1)
                    self.assertGreaterEqual(s3.risk.level, Risk.OFFER)

    def test_start_race_gateway_pre_delivery_foreign_input_and_purse_never_use_skipped_ocr(self):
        detail_frame, detail_rows = shot(J50)
        cat = PageCatalog(multiplayer_pages(ROOT))
        with tempfile.TemporaryDirectory() as td:
            clock = VirtualClock()
            taps: list[tuple[int, int]] = []
            obs = Observer(
                lambda: (clock.sleep(0.22) or detail_frame.copy()),
                lambda _im: (clock.sleep(0.10) or list(detail_rows)),
                cat, clock, lambda: False, roi_provider=DEFAULT_ROI_PROVIDER,
            )
            ledger = StartLedger(Path(td) / "starts.jsonl", clock.wall)
            gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, ledger)

            for _ in range(3):
                seen = gw.look()
                self.assertFalse(seen.obs.ocr_reused)
                gw.purse.read(seen.facts)
            self.assertEqual(obs.ocr_skips, 0)
            self.assertEqual(obs.ocr_calls, 3)

            # Even if a synthetic reused Sighting were pushed, START_RACE review rejects reused frames!
            gw.tracker.reset()
            for i in range(3):
                clock.sleep(0.2)
                gw.tracker.push(cat.read(Observation(100 + i, clock.monotonic(), detail_frame, detail_rows,
                                                     complete=True, ocr_reused=True)))
            permit = ledger.reserve("classic", before=(22606, 17743118))
            verdict = gw.review("发车", Effect.START_RACE, permit)
            self.assertFalse(verdict.dispatched)
            self.assertEqual(verdict.reason, "unstable")
            ledger.cancel_unarmed("test")

            # Purse 3-frame steady proof never advances vote count on ocr_reused frames.
            lobby_frame = _make_rendered_lobby_frame()
            lobby_rows = [
                {"text": "世界系列赛", "confidence": 0.99, "box": [120, 140, 160, 36]},
                {"text": "开始", "confidence": 0.99, "box": [1060, 632, 100, 36]},
            ]
            obs_l = Observer(
                lambda: (clock.sleep(0.05) or lobby_frame.copy()),
                lambda _im: list(lobby_rows),
                self._lobby_catalog(), clock, lambda: False, roi_provider=DEFAULT_ROI_PROVIDER,
            )
            gw_l = Gateway(obs_l, lambda x, y: taps.append((x, y)) or True, ledger)
            gw_l.purse.interrupt()
            s = obs_l.look()
            self.assertEqual(obs_l._roi_hint, "lobby")
            for i in range(3):
                gw_l.purse.watch(self._lobby_catalog().read(
                    Observation(200 + i, clock.monotonic(), lobby_frame, lobby_rows, complete=True, ocr_reused=True)
                ))
            self.assertFalse(gw_l.purse.has_steady)
            self.assertIsNone(gw_l.purse.read(s.facts))

            # foreign_input() immediately clears Observer's page hint so next frame runs full L2 OCR.
            gw_l.foreign_input()
            self.assertIsNone(obs_l._roi_hint)

            # Engine waiting chart polls cleanly via L1 ROI without errors.
            wait_polls = [0]

            def wait_then_done(run, now):
                wait_polls[0] += 1
                return Wait("waiting_match") if wait_polls[0] < 5 else Finish("done")

            chart = Chart(
                "wait_demo",
                "waiting",
                states={"waiting": State("waiting", on={"lobby": wait_then_done}, budget=Budget(20, polls=30))},
            )
            out = Engine(chart, gw_l, clock).run("classic")
            self.assertEqual((out.kind, out.result), ("finished", "done"))


class ResourceOverridePackTests(unittest.TestCase):
    def test_active_pack_image_directory_rejects_links_and_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            override = root / "data/overrides/resource/image"
            override.mkdir(parents=True)
            outside = root / "outside"
            (outside / "nested").mkdir(parents=True)
            (outside / "nested/test.png").write_bytes(b"outside")
            link = override / "linked"
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(outside), str(link))
            else:
                link.symlink_to(outside, target_is_directory=True)
            images = ResourceResolver(root / "bundle", root / "data").image_dir()
            self.assertFalse((images / "linked").is_dir())
            self.assertFalse(images.joinpath("linked", "nested").exists())
            self.assertEqual(list((images / "linked").glob("**")), [])
            self.assertEqual(list(images.rglob("*")), [])
            for unsafe in ("../outside", "/outside", "C:/outside"):
                with self.assertRaises(ValueError):
                    images.joinpath("folder", unsafe)
                with self.assertRaises(ValueError):
                    list(images.glob(unsafe + "/*"))

    def test_active_pack_daily_event_host_and_cup_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            pack = data / "daily.ma9p"
            rel = "resource/image/daily_events/cost_one.png"
            build_override_pack({rel: ROOT / "assets" / rel}, pack, pack_version="cups")
            self.assertTrue(install_override_pack(pack, data)["active"])
            host = SimpleNamespace(host=SimpleNamespace(root=ROOT, data_root=data))
            sub = DailyEventHost._resolve_event_image_dir(host)
            self.assertEqual(sub, ResourceResolver(ROOT, data).image_dir() / "daily_events")
            self.assertEqual(sub / "cost_one.png", data / "overrides" / rel)

            pages = build_daily_events_page_pack(root=ROOT, data_root=data)
            cup = next(page for page in pages.pages if page.name == "daily_cups_hub")
            frame, rows = _cup_hub_frame("D", ())
            read = cup.read(Observation(1, 0.0, frame, rows))
            self.assertIsNotNone(read)
            self.assertEqual((read.facts["grade"], read.facts["tickets"], read.facts["ticket_cost"]), ("D", 8, 1))

    def test_active_pack_image_directory_protocol(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle, data = Path(tmp) / "bundle", Path(tmp) / "data"
            prefix = "resource/image/daily_events"
            builtin = bundle / "assets" / prefix
            builtin.mkdir(parents=True)
            (builtin / "old.png").write_bytes(b"builtin")
            (builtin / "same.png").write_bytes(b"original")
            png = (ROOT / "assets" / prefix / "tickets.png").read_bytes()
            pack = Path(tmp) / "daily.ma9p"
            build_override_pack({f"{prefix}/{name}": png for name in ("same.png", "new.png", "cups/d.png")},
                                pack, pack_version="images")
            self.assertTrue(install_override_pack(pack, data)["active"])
            override = data / "overrides" / prefix
            (override / "unlisted.png").write_bytes(png)
            resolver = ResourceResolver(bundle, data)
            img_dir = resolver.image_dir()
            sub = img_dir / "daily_events"
            for folder in (img_dir, sub, sub / "cups"):
                self.assertIsInstance(folder, ResourceImageDir)
                self.assertTrue(folder.is_absolute() and folder.is_dir() and folder.exists())
                self.assertFalse(folder.is_file())
            self.assertEqual(str(sub), str(builtin))
            self.assertEqual(sub.as_posix(), builtin.as_posix())
            self.assertEqual((sub.name, sub.stem, sub.suffix), ("daily_events", "daily_events", ""))
            self.assertEqual(sub.parts, tuple(prefix.split("/")))
            self.assertIn(img_dir.joinpath("daily_events"), {sub})
            self.assertFalse((sub / "missing").exists())
            self.assertTrue(ResourceImageDir(resolver, f"{prefix}/same.png").is_file())
            nested = img_dir.joinpath("daily_events", "cups", "d.png")
            self.assertEqual(nested, override / "cups/d.png")
            files = [builtin / "old.png", override / "same.png", override / "new.png"]
            self.assertCountEqual(sub.iterdir(), [*files, sub / "cups"])
            self.assertCountEqual(sub.glob("*.png"), files)
            self.assertCountEqual(sub.rglob("*.png"), [*files, nested])
            self.assertCountEqual(sub.rglob("**/*.png"), [*files, nested])
            self.assertEqual(list(sub.glob("cups/*.png")), [nested])
            (override / "same.png").write_bytes(b"tampered")
            self.assertEqual(list(sub.glob("same.png")), [builtin / "same.png"])

    def test_whitelist_blocks_traversal_code_and_config_paths(self):
        self.assertEqual(
            normalize_rel_path("assets/resource/image/daily_loot/hub_zero.png"),
            "resource/image/daily_loot/hub_zero.png",
        )
        for bad in (
            "",
            "/data/sources/daily_loot_rules.json",
            "C:/data/sources/daily_loot_rules.json",
            "data/sources/../../agent/evil.json",
            "data/sources/hook.py",
            "resource/image/lib.so",
            "data/generated/classes.dex",
            "config/engine_gray.json",
            "data/multiplayer_profile.json",
            "data/generated/user_garage_catalog_overlay.json",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    normalize_rel_path(bad)

    def test_atomic_install_hot_override_and_fail_closed_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "sandbox"
            data_root.mkdir()

            # 0. Without overrides, status is builtin and strategies/loot/templates match ROOT.
            st0 = override_status(data_root)
            self.assertEqual((st0["active"], st0["pack_version"], st0["valid"]), (False, "builtin", True))
            self.assertEqual(
                resolve_resource("data/sources/daily_loot_rules.json", bundle_root=ROOT, data_root=data_root),
                (ROOT / "data/sources/daily_loot_rules.json").resolve(),
            )

            # 1. Build & install a v1 override pack updating:
            #    - all_261_strategies_v2.json
            #    - daily_loot_rules.json (adding Friday event_id=61 route!)
            #    - resource/image/daily_loot/hub_zero.png
            strat_raw = (ROOT / "data/generated/all_261_strategies_v2.json").read_bytes()
            rules_doc = json.loads((ROOT / "data/sources/daily_loot_rules.json").read_text("utf-8"))
            rules_doc["routes"]["61"] = {
                "event_id": 61,
                "city": "沙漠迷雾",
                "track": "国王的复兴",
                "route_id": "daily_ktm_king_hotfix_v1",
                "reason_prefix": "king",
                "independent_drift": False,
                "ktm_only": True,
                "allow_ds_unrated_verified": False,
                "requires_loading_ocr": True,
                "actions": [{"op": "nitro", "progress": 12, "ms": 3100, "xy": [1070, 538], "anchor_ms": 3000}],
            }
            png_raw = (ROOT / "assets/resource/image/daily_loot/hub_zero.png").read_bytes()

            pack_v1 = Path(tmp) / "rules-v1.ma9p"
            build_override_pack(
                {
                    "data/generated/all_261_strategies_v2.json": strat_raw,
                    "data/sources/daily_loot_rules.json": json.dumps(rules_doc, ensure_ascii=False).encode("utf-8"),
                    "resource/image/daily_loot/hub_zero.png": png_raw,
                },
                pack_v1,
                pack_version="2026.12.25-r1",
            )
            st1 = install_override_pack(pack_v1.read_bytes(), data_root)
            self.assertEqual((st1["active"], st1["valid"], st1["pack_version"], st1["file_count"]),
                             (True, True, "2026.12.25-r1", 3))

            # Verify strategy loader, loot rules/replay, and loot_pages template proxy use the override!
            cat_261 = load_resolved_strategies(ROOT, data_root)
            self.assertGreaterEqual(cat_261.total_tracks, 200)
            rt_cfg = RuntimeConfig.load(ROOT)
            self.assertGreaterEqual(rt_cfg.load_race_strategies("all_261", data_root=data_root).total_tracks, 200)

            active_rules = load_loot_rules(ROOT, data_root)
            king_replay = daily_replay(
                {"event_id": 61, "city": "沙漠迷雾", "track": "国王的复兴", "status": "verified_live"},
                {"vehicle_title": "KTM X BOW GTX", "grade": "D", "rating": 1738},
                "loading_ocr_weekly",
                rules=active_rules,
            )
            self.assertIsNotNone(king_replay)
            self.assertEqual(king_replay.route, "daily_ktm_king_hotfix_v1")

            resolver = ResourceResolver(ROOT, data_root)
            img_dir = resolver.image_dir()
            overridden_hub = img_dir / "daily_loot" / "hub_zero.png"
            fallback_garage = img_dir / "daily_loot" / "garage.png"
            self.assertTrue(str(overridden_hub).startswith(str((data_root / "overrides").resolve())))
            self.assertTrue(str(fallback_garage).startswith(str(ROOT.resolve())))
            pack_pages = build_daily_loot_page_pack(root=ROOT, data_root=data_root)
            self.assertEqual(len(pack_pages.pages), 3)

            # 2. Attempting to install a corrupt pack raises ValueError and leaves v1 100% intact!
            corrupt_bytes = bytearray(pack_v1.read_bytes())
            corrupt_bytes[-8] ^= 0xFF
            with self.assertRaises(ValueError):
                install_override_pack(bytes(corrupt_bytes), data_root)
            st_after_bad = override_status(data_root)
            self.assertEqual((st_after_bad["active"], st_after_bad["pack_version"]), (True, "2026.12.25-r1"))

            # 3. Tampering with a file on disk inside overrides/ triggers automatic fail-closed fallback to ROOT!
            tampered_file = data_root / "overrides/data/sources/daily_loot_rules.json"
            tampered_file.write_text('{"schema_version": 1, "tampered": true}', encoding="utf-8")
            with self.assertLogs("ma9.PKG", level="INFO") as logs:
                resolved_after_tamper = resolver.resolve_resource("data/sources/daily_loot_rules.json")
            self.assertEqual(resolved_after_tamper, (ROOT / "data/sources/daily_loot_rules.json").resolve())
            self.assertTrue(any("PKG-003" in ln and "override_fallback" in ln for ln in logs.output))
            st_tampered = override_status(data_root)
            self.assertFalse(st_tampered["valid"])
            self.assertFalse(st_tampered["active"])
            self.assertTrue(any("hash_mismatch" in w for w in st_tampered["warnings"]))

    def test_rule_pack_cli_end_to_end_loader_and_fail_closed_tamper_rejection(self):
        import sys
        import zipfile
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tools.build_rule_pack import build_rule_pack, verify_rule_pack

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Stage a minimal pure-data repo updating Saturday Rocky Valley (event_id=23) route.
            staged = Path(tmp) / "repo"
            (staged / "data/sources").mkdir(parents=True)
            (staged / "data/generated").mkdir(parents=True)
            rules_doc = json.loads((ROOT / "data/sources/daily_loot_rules.json").read_text("utf-8"))
            rules_doc["routes"]["23"] = {
                "event_id": 23,
                "city": "高地穿梭",
                "track": "高原峡谷",
                "route_id": "daily_ktm_rocky_hotfix_v1",
                "reason_prefix": "rocky",
                "independent_drift": False,
                "ktm_only": True,
                "allow_ds_unrated_verified": False,
                "requires_loading_ocr": True,
                "actions": [{"op": "nitro", "progress": 6, "ms": 2200, "xy": [1070, 539], "anchor_ms": 2000}],
            }
            (staged / "data/sources/daily_loot_rules.json").write_text(
                json.dumps(rules_doc, ensure_ascii=False), encoding="utf-8"
            )
            (staged / "data/sources/mp_car_selection_strategy.json").write_bytes(
                (ROOT / "data/sources/mp_car_selection_strategy.json").read_bytes()
            )
            (staged / "data/generated/all_261_strategies_v2.json").write_bytes(
                (ROOT / "data/generated/all_261_strategies_v2.json").read_bytes()
            )

            built = build_rule_pack(
                repo_root=staged,
                out_dir=Path(tmp) / "dist",
                pack_version="2026.12.26-e2e1",
                min_app_version="0.5.76",
                files=[
                    "data/sources/daily_loot_rules.json",
                    "data/sources/mp_car_selection_strategy.json",
                    "data/generated/all_261_strategies_v2.json",
                ],
            )
            self.assertTrue(built["ok"])
            pack_path = Path(built["pack_path"])
            latest_path = Path(built["manifest_path"])
            self.assertTrue(verify_rule_pack(pack_path, manifest_path=latest_path, sandbox_test=True)["ok"])

            # 2. Direct load via resource_pack.install_override_pack (ZIP .ma9p) + runtime strategy/loot loaders.
            data_rp = Path(tmp) / "data_rp"
            st_rp = install_override_pack(pack_path, data_rp)
            self.assertEqual((st_rp["active"], st_rp["valid"], st_rp["pack_version"], st_rp["file_count"]),
                             (True, True, "2026.12.26-e2e1", 3))
            self.assertGreaterEqual(load_resolved_strategies(ROOT, data_rp).total_tracks, 261)
            rocky = daily_replay(
                {"event_id": 23, "city": "高地穿梭", "track": "高原峡谷", "status": "verified_live"},
                {"vehicle_title": "KTM X BOW GTX", "grade": "D", "rating": 1738},
                "loading_ocr_weekly",
                rules=load_loot_rules(ROOT, data_rp),
            )
            self.assertIsNotNone(rocky)
            self.assertEqual(rocky.route, "daily_ktm_rocky_hotfix_v1")

            # 3. Online pull via resource_updater.pull_online_override_pack using generated latest.json.
            data_upd = Path(tmp) / "data_upd"
            latest_bytes = latest_path.read_bytes()
            pack_bytes = pack_path.read_bytes()
            latest_doc = json.loads(latest_bytes.decode("utf-8"))
            pulled = pull_online_override_pack(
                data_upd,
                url="https://mirror.example.com/latest.json",
                app_version="0.5.76-gui",
                fetch_fn=lambda u, **kw: (
                    200, '"e2e1"', latest_bytes if u.endswith("latest.json") else pack_bytes
                ),
            )
            self.assertTrue(pulled["ok"] and pulled["updated"], pulled)
            self.assertEqual(pulled["status"]["pack_version"], "2026.12.26-e2e1")

            # 4. 1-byte tamper & smuggled .py fail-closed across both resource_pack and resource_updater!
            tampered = bytearray(pack_bytes)
            tampered[len(tampered) // 2] ^= 0x01
            v2_manifest = json.dumps({**latest_doc, "pack_version": "2026.12.26-e2e2"}).encode("utf-8")
            bad_online = pull_online_override_pack(
                data_upd,
                url="https://mirror.example.com/latest2.json",
                app_version="0.5.76-gui",
                fetch_fn=lambda u, **kw: (
                    200, None, v2_manifest if u.endswith(".json") else bytes(tampered)
                ),
            )
            self.assertFalse(bad_online["ok"])

            evil_zip = Path(tmp) / "evil.ma9p"
            with zipfile.ZipFile(pack_path, "r") as src_zf, zipfile.ZipFile(evil_zip, "w") as dst_zf:
                for item in src_zf.infolist():
                    dst_zf.writestr(item.filename, src_zf.read(item))
                dst_zf.writestr("data/sources/injected.py", b"raise SystemExit('pwn')")
            self.assertFalse(verify_rule_pack(evil_zip)["ok"])
            with self.assertRaises(ValueError):
                install_override_pack(evil_zip, data_rp)
            with self.assertRaises(ValueError):
                import_local_override_pack(evil_zip, data_upd)
            self.assertEqual(override_status(data_rp)["pack_version"], "2026.12.26-e2e1")
            self.assertEqual(override_status(data_upd)["pack_version"], "2026.12.26-e2e1")
            del latest_doc


class DashboardDataAndServerSecurityTests(unittest.TestCase):
    def test_dashboard_aggregates_ledger_detects_anomalies_and_redacts_private_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp)
            (data_root / "config").mkdir()
            (data_root / "config/status_server.json").write_text(
                json.dumps({"enabled": True, "port": 0}), encoding="utf-8"
            )
            eng = data_root / "debug/engine"
            eng.mkdir(parents=True)
            import time as _time
            now_ts = _time.time() - 300.0
            ledger = StartLedger(eng / "starts.jsonl", lambda: now_ts)

            # Book 1 daily.loot (+4200) and 1 classic (+7280) with private session token & high wallet balances.
            secret_session = "privatesess99"
            secret_blue_balance = 987654
            p1 = ledger.reserve("daily.loot", session=secret_session, before=[secret_blue_balance, 500000])
            ledger.arm(p1)
            ledger.advance("pressed")
            ledger.advance("entered")
            ledger.advance("finished")
            e1 = ledger.settle(Receipt("daily.loot", secret_session, p1.entry.id, 4200,
                                       (secret_blue_balance, 504200), ("0033000", 1)))
            self.assertEqual(e1.phase, BOOKED)

            now_ts += 180.0
            p2 = ledger.reserve("classic", session=secret_session, before=[secret_blue_balance, 504200])
            ledger.arm(p2)
            ledger.advance("pressed")
            ledger.advance("entered")
            ledger.advance("finished")
            e2 = ledger.settle(Receipt("classic", secret_session, p2.entry.id, 7280,
                                       (secret_blue_balance, 511480), ("0120111", 2)))
            self.assertEqual(e2.phase, BOOKED)

            (eng / "journal.jsonl").write_text(
                "\n".join([
                    json.dumps({"at": now_ts - 10, "event": "job", "name": "daily.loot"}),
                    json.dumps({"at": now_ts - 5, "event": "state", "name": "settle"}),
                    json.dumps({"at": now_ts - 1, "event": "end", "kind": "finished", "result": "round",
                                "state": "settle", "fault": None, "ocr_calls": 10, "ocr_skips": 30}),
                ]) + "\n",
                encoding="utf-8",
            )

            snap = build_dashboard_snapshot(data_root, bundle_root=ROOT, now=now_ts)
            raw_json = json.dumps(snap, ensure_ascii=False)
            # Zero private session ID, zero raw absolute blue token count, zero local temp dir path!
            self.assertNotIn(secret_session, raw_json)
            self.assertNotIn(str(secret_blue_balance), raw_json)
            self.assertNotIn(str(data_root), raw_json)

            s = snap["summary"]
            self.assertTrue(s["zero_spend_verified"])
            self.assertEqual(s["blue_tokens_delta"], 0)
            self.assertEqual(s["blue_badge_zh"], "0 消耗已核账")
            self.assertEqual(s["today_rounds"], 2)
            self.assertEqual(s["today_coins_net"], 11480)
            self.assertEqual(s["active_run_s"], 9)
            self.assertEqual(s["coins_per_min"], round(11480 * 60 / 9))
            self.assertEqual(s["coins_per_hour"], 11480 * 400)
            self.assertEqual(s["by_mode"]["daily.loot"]["rounds"], 1)
            self.assertEqual(s["by_mode"]["classic"]["coins"], 7280)
            self.assertEqual(snap["ocr_perf"], {"calls": 10, "skips": 30, "skip_ratio": 0.75})
            self.assertEqual(len(snap["diagnostics"]), 7)

            # Live HTTP server via start_local serves /, /status, /stats, and /api/dashboard on 127.0.0.1 only.
            srv = start_local(data_root, bundle_root=ROOT)
            self.assertIsNotNone(srv)
            assert srv is not None
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            self.assertEqual(srv.server_address[0], "127.0.0.1")

            conn = HTTPConnection(*srv.server_address, timeout=2)
            self.addCleanup(conn.close)
            conn.request("GET", "/api/dashboard")
            resp = conn.getresponse()
            body = json.loads(resp.read())
            self.assertEqual(resp.status, 200)
            self.assertEqual(body["summary"]["today_coins_net"], 11480)

            # Now simulate an UNRESOLVED start lock -> ledger diagnostic turns RED with human advice!
            p3 = ledger.reserve("daily.loot", session=secret_session, before=[secret_blue_balance, 511480])
            ledger.arm(p3)
            ledger.advance(UNRESOLVED, reason="unexpected_menu")
            snap_locked = build_dashboard_snapshot(data_root, bundle_root=ROOT, now=now_ts + 5)
            led_diag = next(d for d in snap_locked["diagnostics"] if d["key"] == "start_ledger")
            self.assertEqual(led_diag["lamp"], "red")
            self.assertIn("上局待确认", led_diag["value_zh"])
            self.assertLessEqual(len(led_diag["advice_zh"]), 20)
            self.assertEqual(snap_locked["summary"]["last_stop"]["level_zh"], "出现异常")


if __name__ == "__main__":
    unittest.main()
