"""Offline replay through the Android entry point, using private temporary data roots."""
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from ma9_agent import android_host, daily_credits
from ma9_agent.engine import mode_plugin, daily_event_flow
from ma9_agent.engine.daily_event_host_helpers import resolve_daily_event_route
from ma9_agent.account_memo import AccountMemoStore
from test_v0312_mp_widescreen_and_garage_scan import replay

ROOT = Path(__file__).resolve().parents[2]
PKG = "com.test.nine"


def dispatch(tmp_path, monkeypatch, task, opts, port=None):
    callbacks = Mock()
    callbacks.isStopping.return_value = callbacks.waitIfPausedOrStopping.return_value = False
    callbacks.getSafeInsetLeft.return_value = 79
    callbacks.getSafeInsetRight.return_value = 0
    callbacks.getSupportsMultitouch.return_value = False
    callbacks.getInputBackendName.return_value = "accessibility"
    callbacks.getDisplaySize.return_value = (2800, 1280)
    cls = android_host.AndroidHostSession
    monkeypatch.setattr(cls, "_probe_live_account_conflict", lambda _: False)
    if port:
        for name in ("capture", "tap", "swipe", "ocr"):
            monkeypatch.setattr(android_host._AndroidPort, name, getattr(port, name))
    path = AccountMemoStore(tmp_path/"state/account_memo.json", channel_package=PKG).path
    monkeypatch.setenv("MA9_ACCOUNT_MEMO_PATH", str(path))
    host = android_host
    if opts.get("event") == "credits":
        monkeypatch.syspath_prepend(str(ROOT / "android/app/src/main/python"))
        import ma9_credits as host
    out = host.run_chaquopy_task(str(ROOT), str(tmp_path), task, json.dumps(opts), callbacks, None)
    return json.loads(out), callbacks, path


def test_scanned_channel_matches_android_bucket(tmp_path, monkeypatch, replay):
    result, bridge, path = dispatch(tmp_path, monkeypatch, "garage_scan",
                                    dict(channel_package=PKG, target_package=PKG), replay)
    assert result["ok"] and result["status"] == "completed", result
    assert result["report"]["scanned_count"] == 2
    assert result["report"]["whole_inventory_complete"]
    bridge.onGarageProgress.assert_called_with(2)
    assert path.name == "account_memo.20d41bf2c3155796e48a2c2fd98bbcbfb861673243592c1a9f6f379f652cd62f.json"
    assert set(json.loads(path.read_bytes())["owned_vehicles"]) == {"a", "b"}
    assert not (tmp_path/"state/account_memo.json").exists()


def test_scan_cannot_cross_channels(tmp_path, monkeypatch):
    result, bridge, path = dispatch(tmp_path, monkeypatch, "garage_scan",
                                    dict(channel_package=PKG, target_package="com.test.other"))
    assert not result["ok"] and not path.exists()
    bridge.tap.assert_not_called()


def test_mp_catalog_isolation_and_daily_registration():
    registry = mode_plugin.DEFAULT_REGISTRY
    for mode in ("classic", "series.trial"):
        assert "loot_garage" not in registry.catalog_for((mode,)).pages
    assert "loot_garage" in registry.catalog_for(("daily.loot",)).pages
    assert registry.get("daily.credits").chart is daily_event_flow.CREDITS_EVENT_CHART
    assert resolve_daily_event_route("credits")[0] == "daily.credits"


def test_credits_empty_handoff(tmp_path, monkeypatch):
    def empty(race):
        race.skip_reason = "tickets_exhausted"
        return True

    monkeypatch.setattr(daily_credits.DailyCredits, "navigate", empty)
    result, bridge, _ = dispatch(tmp_path, monkeypatch, "daily_events",
                                 dict(event="credits", mode="race", rounds=1, car_priority_overrides={}))
    assert result["ok"] and result["status"] == "skipped", result
    assert result["stop_reason"] == "tickets_exhausted"
    report = result["report"]
    assert report["starts_sent"] == report["rounds_settled"] == report["completed_runs"] == 0
    assert report["ticket_reconciliations"] == [] and not report["fuel_exhausted"]
    bridge.tap.assert_not_called()


@pytest.mark.parametrize("cost", [0, 1])
def test_chaquopy_credits_requires_consistent_proof(monkeypatch, cost):
    monkeypatch.syspath_prepend(str(ROOT / "android/app/src/main/python"))
    import ma9_credits
    row = dict(ticket_cost=cost, zero_ticket_verified=cost == 0, solo_finish=True, coins=100)
    report = dict(event="credits", mode="race", race_in_flight=False, starts_sent=1, rounds_settled=1,
                  ticket_reconciliations=[row])
    result = dict(ok=True, status="completed", report=report)
    monkeypatch.setattr(android_host, "run_chaquopy_task", lambda *_: json.dumps(result))
    args = ("", "", "daily_events", json.dumps(dict(event="credits", mode="race", rounds=1)), None, None)
    assert json.loads(ma9_credits.run_chaquopy_task(*args)) == result
    row["zero_ticket_verified"] = cost != 0
    with pytest.raises(RuntimeError, match="票价"):
        ma9_credits.run_chaquopy_task(*args)


@pytest.mark.parametrize("count", [0, 1])
def test_season_exhaustion_preserves_booked_rounds(count):
    from types import SimpleNamespace
    from ma9_agent.android_season import _format_season
    session = SimpleNamespace(rounds=[{"settlement": {"coins": 100}}] * count,
                              ledger=SimpleNamespace(in_flight=False), ticket_refill=None,
                              no_tickets=True, log=Path("session"))
    result = _format_season(session, "special", "特赛", True, 0, android_host.AndroidTaskResult)
    assert result.ok and result.status == ("completed" if count else "skipped")
    assert result.stop_reason == result.report["stop_reason"] == "tickets_exhausted"
    assert result.report["starts_sent"] == result.report["rounds_settled"] == count
    assert result.report["fuel_exhausted"] is False


def test_garage_panel_does_not_cross_cutout_with_pillarbox(monkeypatch):
    import numpy as np
    from types import SimpleNamespace
    from ma9_agent.viewport import ViewportLayout
    from ma9_agent.engine import garage_scan
    layout = ViewportLayout(1500, 720, 1500, 720, 80, 1420, 120, 120)
    assert layout.safe_content_bounds() == (120, 1380)
    obs = SimpleNamespace(frame=np.zeros((720, 1500, 3), np.uint8), rows=[])
    monkeypatch.setattr(garage_scan, "layout_of_frame", lambda _: layout)
    classify = Mock()
    monkeypatch.setattr(garage_scan.screen, "classify_page", classify)
    assert garage_scan._panel(obs) is None
    classify.assert_not_called()
