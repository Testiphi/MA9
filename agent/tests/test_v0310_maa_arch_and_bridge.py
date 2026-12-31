"""Offline checks for bounded animation rechecks, scoped probes and host handoff."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest

from engine_kit import VirtualClock
from ma9_agent.engine import bridge
from ma9_agent.engine.chart import Chart, Engine, Finish, Interrupt, Outcome, State
from ma9_agent.engine.chart_spec import State as LegacyState
from ma9_agent.engine.evidence import Control, PageCatalog, PageRead, PageSpec
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Stopped, Verdict
from ma9_agent.engine.ledger import Entry, StartLedger


def menu(values, *, shift=False):
    def read(obs):
        x = 340 if shift and obs.seq == 3 else 200
        return PageRead(controls={"button": Control("X", (x, 100)), "back": Control("<", (150, 100))})

    frames = iter(np.full((360, 640, 3), n, np.uint8) for n in values)
    clock, tap = VirtualClock(), Mock(return_value=True)
    reader = Observer(lambda: next(frames), lambda _: [], PageCatalog([PageSpec("dialog", read)]),
                      clock, lambda: False)
    return Gateway(reader, tap, StartLedger(None, clock.wall)), clock, tap


@pytest.mark.parametrize("effect", [Effect.DISMISS, Effect.OPEN])
@pytest.mark.parametrize("last,shift,expected", [(210, False, Verdict.SENT), (80, False, Verdict.HOLD),
                                                 (210, True, Verdict.HOLD)])
def test_wait_freezes_only_one_recheck(effect, last, shift, expected):
    gateway, clock, tap = menu([80, 210, last], shift=shift)
    gateway.look()
    clock.sleep(.2)
    gateway.look()
    assert gateway.review("button", effect).dispatched
    assert clock.now == .2
    assert gateway.press("button", effect).verdict is expected
    assert gateway.observer.seq == 3 and clock.now == pytest.approx(.35)
    assert tap.call_count == int(expected is Verdict.SENT)


@pytest.mark.parametrize("values,delay,effect", [([100], 0, Effect.OPEN), ([100, 102], .2, Effect.DISMISS),
                                                 ([100, 220], 0, Effect.OPEN), ([100, 220], .2, Effect.BACK)])
def test_no_extra_capture_or_delay(values, delay, effect):
    gateway, clock, tap = menu(values)
    gateway.look()
    if len(values) > 1:
        clock.sleep(delay)
        gateway.look()
    assert gateway.press("back" if effect == Effect.BACK else "button", effect).dispatched
    assert clock.now == delay and gateway.observer.seq == len(values)
    tap.assert_called_once()


def test_stop_during_animation_never_sends():
    gateway, clock, tap = menu([80, 210])
    gateway.look()
    clock.sleep(.2)
    gateway.look()
    clock.on_sleep = lambda: setattr(gateway.observer, "stopping", lambda: True)
    with pytest.raises(Stopped):
        gateway.press("button", Effect.DISMISS)
    tap.assert_not_called()


@pytest.mark.parametrize("page,hits", [("popup", 2), ("target", 2), ("fallback", 0)])
def test_local_probe_order_and_full_fallback(page, hits):
    clock, log = VirtualClock(), Mock()
    calls = []

    def identify(name):
        calls.append(name)
        return PageRead() if name == page else None

    specs = [PageSpec(p, lambda obs, p=p: identify(p), modal=p == "popup")
             for p in ("fallback", "target", "popup")]
    frame = np.full((360, 640, 3), 150, np.uint8)
    obs = Observer(lambda: frame, lambda _: [], PageCatalog(specs), clock, lambda: False,
                   batch_roi=lambda *_: [], roi_provider=Mock(has_page=lambda _: False))
    gateway = Gateway(obs, Mock(), StartLedger(None, clock.wall))
    handler = lambda run, now: Finish(now.page)
    state = State("visit", {"target": handler, "fallback": handler}, probe_pages=("target", "fallback"),
                  priority_pages=("target",), local_interrupts=("popup",))
    chart = Chart("test", "visit", {"visit": state}, interrupts={"popup": Interrupt(handler)})
    engine = Engine(chart, gateway, clock, journal=log)
    with patch("ma9_agent.engine.observer.probe_plan_for", return_value=((), ())) as plan:
        assert engine.run("test").result == page
        assert plan.call_args.args[0] == ("popup", "target", "fallback")
    assert engine.scoped_hits == log.call_args.kwargs["scoped_hits"] == hits
    assert obs._probe_pages == () and obs.full_ocr_calls == 2
    assert calls == ["popup", "target", "fallback"] * 2
    assert tuple(obs.catalog.pages) == ("fallback", "target", "popup")


def test_legacy_state_needs_no_scope():
    gateway, clock, _ = menu([110, 110])
    state = LegacyState("visit", {"dialog": lambda *_: Finish("done")})
    engine = Engine(Chart("test", "visit", {"visit": state}), gateway, clock)
    assert engine.run("test").result == "done" and engine.scoped_hits == 0


def test_priority_roi_hit_skips_full_ocr_but_keeps_modal_check():
    clock = VirtualClock()
    frame = np.full((360, 640, 3), 150, np.uint8)
    target = PageSpec("target", lambda _: PageRead())
    popup = PageSpec("popup", lambda obs: PageRead() if obs.seq == 2 else None, modal=True)
    reader = Observer(lambda: frame, lambda _: [], PageCatalog([target, popup]), clock, lambda: False,
                      batch_roi=lambda *_: [], roi_provider=Mock(has_page=lambda _: False))
    gateway = Gateway(reader, Mock(), StartLedger(None, clock.wall))
    reader.set_probe_pages(("popup", "target"))
    with patch("ma9_agent.engine.observer.probe_plan_for", return_value=(("target",), ((10, 10, 80, 80),))):
        assert gateway.look().page == "target" and reader.full_ocr_calls == 0
        assert gateway.look().page == "popup" and reader.full_ocr_calls == 1
    assert reader.roi_ocr_calls == 2 and reader.seq == 2


@pytest.mark.parametrize("task,event,mode", [
    ("multiplayer", "classic", "classic"), ("multiplayer", "trial", "series.trial"),
    ("daily_loot", "loot", "daily.loot"), ("daily_events", "hunt", "daily.hunt"),
    ("daily_events", "cups", "daily.cups"), ("daily_condition", "condition", "daily.condition"),
])
def test_android_host_options(task, event, mode, tmp_path):
    session = SimpleNamespace(context=SimpleNamespace(), storage=SimpleNamespace(bundle_root=tmp_path,
                              data_root=tmp_path), _emit_log=Mock())
    opts = dict(mode="race", rounds=5, event=event, task_slice_minutes=7, hunt_all_open=True,
                credit_sink_mode=True, preempt_at_epoch=1234.5)
    with patch.object(bridge, "execute_bridged_job", side_effect=StopIteration) as execute, \
            patch("ma9_agent.engine.daily_event_host.skip_closed", return_value=None):
        with pytest.raises(StopIteration):
            bridge.run_android_bridged_task(session, task, opts, 0, Mock())
    kw = execute.call_args.kwargs
    assert kw["mode_key"] == mode
    sent = kw["selection_options" if task == "multiplayer" else "daily_options"]
    assert sent["task_slice_minutes"] == 7
    assert sent.get("hunt_all_open") is (True if event == "hunt" else None)
    assert sent.get("credit_sink_mode") is (True if event == "loot" else None)
    assert sent.get("preempt_at_epoch") == (1234.5 if event == "loot" else None)


def test_host_defaults_and_explicit_car():
    assert bridge._task_options("daily_loot", dict(credit_sink_mode="true", preempt_at_epoch=float("inf"),
                                task_slice_minutes=True)) == dict(credit_sink_mode=False, preempt_at_epoch=0,
                                                                 task_slice_minutes=0)
    opts = bridge._task_options("daily.hunt", dict(car_name="A", hunt_all_open=True))
    assert opts["car"] == "A" and not opts["hunt_all_open"]
    assert bridge._task_options("daily.hunt", {})["hunt_all_open"] is True
    assert bridge._task_options("daily.hunt", {"hunt_all_open": False})["hunt_all_open"] is False
    session = Mock()
    bridge.run_android_bridged_task(session, "gauntlet", {"task_slice_minutes": 8}, 12, Mock())
    session._run_gauntlet.assert_called_once_with({"task_slice_minutes": 8}, 12)


@pytest.mark.parametrize("elapsed,preempt,terminal", [(59, 0, "round"), (60, 0, "task_slice"),
                                                       (30, 101, "round"), (30, 100, "preempt")])
def test_safe_handoff_after_settlement(elapsed, preempt, terminal):
    clock = VirtualClock()
    ledger = StartLedger(None, clock.wall)

    def settle():
        clock.sleep(elapsed)
        ledger.entries[1] = Entry(1, "daily.loot", "booked", 1, 2, {"coins": 20})
        return Outcome("finished", "round", "done")

    with patch.object(bridge, "time", monotonic=clock.monotonic, time=lambda: 100):
        job = bridge._BoundedJob(SimpleNamespace(name="daily.loot", run=settle), ledger,
                                 max_rounds=None, wait_when_parked=False, mirror=Mock(),
                                 task_slice_minutes=1, preempt_at_epoch=preempt)
        result = job.run()
    assert job.terminal_result == terminal and job.played_rounds == 1
    assert result.result == ("round" if terminal == "round" else "goal")
    assert bridge.map_bridge_stop_code(SimpleNamespace(status="finished"), terminal, job.played_rounds,
                                       preview=False, max_rounds=None) == (True, "completed")


@pytest.mark.parametrize("kind,open_race", [("failed", False), ("stopped", False), ("finished", True),
                                            ("finished", False)])
def test_no_handoff_on_failure_or_without_fresh_settlement(kind, open_race):
    ledger = SimpleNamespace(entries={}, in_flight=open_race, income=lambda: {})
    outcome = Outcome(kind, "round", "done")

    def run():
        if open_race or kind != "finished":
            ledger.entries[1] = Entry(1, "daily.loot", "booked", 1, 2)
        return outcome

    job = bridge._BoundedJob(SimpleNamespace(name="daily.loot", run=run), ledger, max_rounds=None,
                             wait_when_parked=False, mirror=Mock(), preempt_at_epoch=1)
    assert job.run() is outcome


@pytest.mark.parametrize("alias,canonical", [("series.classic", "classic"), ("series.trial", "series.trial"),
                                         ("daily_loot", "daily.loot"), ("daily.hunt", "daily.hunt"),
                                         ("daily.cups", "daily.cups"), ("daily.condition", "daily.condition")])
def test_bridge_campaign_yields_after_one_round(tmp_path, alias, canonical):
    clock = VirtualClock()
    ledger = StartLedger(None, clock.wall)
    host = SimpleNamespace(ledger=ledger, clock=clock, folder=tmp_path, local_android=True,
                           stopping=lambda: False, journal=Mock())

    def settle():
        assert not ledger.entries
        clock.sleep(61)
        ledger.entries[1] = Entry(1, canonical, "booked", 1, 2, {"coins": 20})
        return Outcome("finished", "round", "done", facts={"coins": 20})

    raw = SimpleNamespace(name=canonical, run=settle)
    options = {"task_slice_minutes": 1}
    kwargs = {"daily_options" if canonical.startswith("daily.") else "selection_options": options}
    with (patch.object(bridge, "session_roots", return_value=(tmp_path, tmp_path)),
          patch.object(bridge, "Host", return_value=host),
          patch.object(bridge, "time", monotonic=clock.monotonic),
          patch.object(bridge, "_build_mode_job", return_value=(SimpleNamespace(), raw, {})) as build,
          patch.object(bridge, "journal_loot_result"), patch.object(bridge, "local_android", return_value=True),
          patch("ma9_agent.runtime_config.load_resolved_strategies"), patch("ma9_agent.stats_history.record_stats")):
        result = bridge.execute_bridged_job(Mock(), tmp_path, mode_key=alias, module_label="test",
                                            preview=False, max_rounds=None, wait_when_parked=True, **kwargs)
    assert build.call_args.kwargs["mode_key"] == canonical
    assert result.ok and result.status_code == "completed" and result.report.status == "finished"
    assert result.terminal == "task_slice" and result.played_rounds == 1 and not result.race_in_flight
