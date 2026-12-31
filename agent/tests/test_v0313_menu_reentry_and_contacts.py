"""Offline Android dispatch, real interrupted ledgers and projected selection captures."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np
import pytest

from ma9_agent.android_host import AndroidHostSession
from ma9_agent.engine import ledger, menu_evidence as menu
from ma9_agent.engine.car_picker.scroll_driver import main_card_point
from ma9_agent.engine.evidence import Observation, PageSpec, Risk, RiskReport, Sighting
from ma9_agent.vehicle_screen import detect_cards
from ma9_agent.viewport import capture_canvas


@pytest.fixture
def interrupted():
    from test_session_reentry import ReentryTests

    replay = ReentryTests()
    replay.setUp()
    try:
        replay.interrupted(ledger.UNRESOLVED)
        yield replay
    finally:
        replay.doCleanups()


def test_only_tool_may_archive_on_unknown_frames(interrupted, tmp_path):
    session = AndroidHostSession(tmp_path, tmp_path)
    before = interrupted.path.read_bytes()
    for page in ("unknown", "purchase", "loading", "rewards", "home"):
        host = interrupted.host(page)
        if page == "home":
            host.observer._recognize = lambda _: [dict(text="蓝币", box=[400, 300, 80, 24], confidence=.96)]
        with patch("ma9_agent.engine.host.Host", return_value=host):
            result = session.run_task("verify_interrupted_at_menu")
        assert not result.ok and not result.report.get("menu_verified")
        assert interrupted.path.read_bytes() == before and not interrupted.taps
    with patch("ma9_agent.engine.host.Host", return_value=interrupted.host("unknown")):
        manual = session.run_task("clear_interrupted")
    assert manual.ok and manual.report["archived"] and not manual.report.get("menu_verified")
    assert not interrupted.taps


@pytest.mark.parametrize("label", ["使用50蓝币", "购买50"])
def test_scoped_lobby_cannot_archive_checkout(interrupted, label):
    from ma9_agent.engine.reentry import resume_at_menu

    host = interrupted.host("lobby")
    before = interrupted.path.read_bytes()
    frame = np.full((800, 1280, 3), 32, np.uint8)
    row = dict(text=label, box=[550, 380, 180, 40], confidence=.99)
    # Even an otherwise cleared navigation vote cannot overrule checkout evidence.
    def look(*, force_ocr, force_full):
        assert force_ocr and force_full
        obs = Observation(look.seq, host.clock.monotonic(), frame.copy(), (row,))
        look.seq += 1
        return Sighting(obs, "lobby", spec=PageSpec("lobby", lambda _: None), raw=RiskReport(Risk.OFFER))

    look.seq = 1
    with patch.object(host.gateway, "look", look), pytest.raises(ledger.StartBlocked):
        resume_at_menu(host, manual=False, verify_only=True)
    assert interrupted.path.read_bytes() == before and not interrupted.taps


def test_verified_menu_requires_fresh_pair_even_when_only_android_marker_remains(interrupted, tmp_path):
    session = AndroidHostSession(tmp_path, tmp_path)
    for archived in (True, False):
        bad = interrupted.host("home", "unknown")
        with patch("ma9_agent.engine.host.Host", return_value=bad):
            assert not session.run_task("verify_interrupted_at_menu").ok
        host = interrupted.host("home")
        with patch("ma9_agent.engine.host.Host", return_value=host):
            result = session.run_task("verify_interrupted_at_menu")
        assert result.ok and result.task_id == "verify_interrupted_at_menu"
        assert result.report["menu_verified"] and result.report["archived"] is archived
        assert host.observer.full_ocr_calls == 2 and not host.ledger.in_flight and not interrupted.taps


@pytest.mark.parametrize("width,height", [(1280, 800), (2560, 1600), (3040, 1904)])
def test_real_garage_pixels_and_injected_contact_icons(width, height):
    """Project native card targets, isolating the pixel gate from text and ownership."""
    captures = Path(__file__).resolve().parents[2] / "captures"
    paths = sorted(captures.glob("多人游戏_选车_*.png"))
    assert len(paths) >= 49
    platinum = cv2.imdecode(np.fromfile(captures / "多人游戏_选车_白金起点_仅拥有开启.png", np.uint8), cv2.IMREAD_COLOR)
    # Native 25x23 pentagon with its antialiased outline and enclosed A.
    icon = platinum[16:43, 648:675]
    icons = [cv2.resize(icon, (side, side)) for side in range(16, 29)]
    contacts = 0
    for path in paths:
        source = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        frame, _ = capture_canvas(cv2.resize(source, (width, height)))
        scale = len(frame) / len(source)
        seen = Sighting(Observation(1, 0., frame), "garage")
        assert not menu.navigation_modal(seen), path.name
        boxes = detect_cards(source)
        assert boxes, path.name
        for x, y, w, h in boxes:
            native = NS(box=(x, y, w, h), point=(x+w//2, y+h//2))
            cx, cy = main_card_point(source, native)
            point = cx, round(cy*scale)
            card = NS(box=(x, round(y*scale), w, round(h*scale)), fuel=2, vehicle_id="A", uncertain=False)
            assert not menu.vehicle_card_tap_risk(seen, card, point), (path.name, point)
            contacts += 1
            cx, cy = point
            for line in (False, True):
                attack = frame.copy()
                attack[cy-9:cy+9, cx-9:cx+9] = (220, 130, 20)
                if line:
                    attack[cy:cy+2, cx-35:cx+35] = (220, 130, 20)
                covered = Sighting(Observation(2, .2, attack), "garage")
                assert menu.vehicle_card_tap_risk(covered, card, point), (path.name, point, line)
            for badge in icons:
                side = len(badge)
                left, top = cx-side//2, cy-side//2
                attack = frame.copy()
                attack[top:top+side, left:left+side] = badge
                covered = Sighting(Observation(2, .2, attack), "garage")
                assert menu.vehicle_card_tap_risk(covered, card, point), (path.name, point, side)
    print(f"{width}x{height}: {len(paths)} frames, {contacts} contacts, "
          f"{contacts*2} flat badges, {contacts*len(icons)} real icons")
