"""Virtual-time capture-to-dispatch checks for the runtime dim guard."""
import numpy as np
import pytest

from engine_kit import VirtualClock
from ma9_agent.engine.chart import Chart, Engine, State, Wait
from ma9_agent.engine.evidence import Control, PageCatalog, PageRead, PageSpec
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Verdict
from ma9_agent.engine.ledger import CANCELLED, StartBlocked, StartLedger
from ma9_agent.engine.observer import DIM_SCREEN_PAUSE_PROMPT, DimScreenPause
from ma9_agent.engine.recovery import Fault


def picture(high, low=0, shape=(360, 640)):
    h, w = shape
    y, x = np.ogrid[:h, :w]
    shade = np.clip(1.8*x/w + .35*y/h + .12*np.sin(y/9) - .35, 0, 1)
    frame = np.repeat((low + (high-low)*shade).astype(np.uint8)[..., None], 3, axis=2)
    frame.flags.writeable = False
    return frame


def setup_gate(*frames, diagnostics=False):
    clock, taps, captures = VirtualClock(), [], iter(frames)
    controls = {"back": Control("返回", (110, 110)), "go": Control("开始", (210, 210))}
    spec = PageSpec("sample", lambda _: PageRead(controls=controls))
    catalog = PageCatalog([spec], visual=lambda _: False)
    obs = Observer(lambda: next(captures), lambda _: [], catalog, clock, lambda: False)
    gate = Gateway(obs, lambda *xy: taps.append(xy) or True, StartLedger(None, clock.wall),
                   diagnostics=diagnostics)
    return gate, obs, clock, taps


@pytest.mark.parametrize("shape", [(720, 1280), (802, 1280), (720, 1600), (1080, 2400)])
def test_bright_screen(shape):
    frame = picture(190, 35, shape)
    gate, obs, _, taps = setup_gate(frame)
    assert gate.look().obs.frame is frame
    assert (obs.p5, obs.p98, obs.span) == (35, 190, 155) and obs.p5 < obs.p50 < obs.p98
    assert not obs.dim_hold and not obs.dim_fused
    assert gate.press("back", Effect.BACK).dispatched and len(taps) == 1


@pytest.mark.parametrize("high", [16, 42, 64])
def test_single_dim_frame_cannot_reuse_bright_proof(high):
    frame = picture(high, 8)
    gate, obs, _, taps = setup_gate(picture(180), frame, frame, diagnostics=True)
    gate.look()
    assert obs.glance().frame is frame and obs.dim_hold and not obs.dim_fused
    assert gate.review("back", Effect.BACK).verdict is Verdict.HOLD
    assert gate.press("go", Effect.START_RACE).verdict is Verdict.HOLD
    assert gate.look(force_full=True).page is None
    assert gate.press("back", Effect.BACK).verdict is Verdict.HOLD
    assert obs.ocr_calls == 1 and not taps


def test_fades_and_interrupted_streaks():
    dark = picture(32)
    _, obs, clock, _ = setup_gate(picture(130), picture(0), picture(15, 6), dark, dark, dark,
                                  picture(0), dark, picture(65), dark, None, dark)
    for i, expected in enumerate((0, 0, 0, 1, 2, 3, 0, 1, 0, 1, 0, 1)):
        obs.glance()
        assert obs.dim_count == expected and not obs.dim_fused
        if i < 3:
            assert not obs.dim_hold
        clock.sleep(.8)


def test_flat_canvas_with_glint():
    frame = np.full((720, 1280, 3), 24, np.uint8)
    frame[20:24, 30:470] = 250
    gate, obs, _, _ = setup_gate(frame)
    assert gate.look().complete and obs.p98 == 24 and not obs.dim_hold
    assert gate.press("back", Effect.BACK).dispatched


@pytest.mark.parametrize("width", [25, 100])
def test_highlight_needs_readable_control_and_no_cliff(width):
    frame = picture(60, 7).copy()
    frame[100:120, 100:100+width] = 190
    gate, obs, _, _ = setup_gate(picture(130), frame, frame, picture(140), frame, frame)
    obs._recognize = lambda _: [dict(text="返回", confidence=.99, box=[100, 100, 20, 20])]
    obs.glance()
    assert gate.look().complete and not obs.dim_hold
    assert gate.look().complete and gate.tracker.streak == 2
    obs.glance()
    assert not gate.look().complete and obs.dim_hold
    obs.reset_session()
    assert obs.peak_p98 == obs.dim_count == 0
    obs._recognize = lambda _: [dict(text="返回", confidence=.4, box=[100, 100, 20, 20])]
    assert not gate.look().complete and not gate.press("back", Effect.BACK).dispatched


def test_fast_frames_then_fuse_and_recover():
    gate, obs, clock, taps = setup_gate(*([picture(46)]*5), picture(80), picture(140))
    for at in (0, .1, .3, 1.49):
        clock.now = at
        prior = gate.look()
        assert obs.dim_hold and not obs.dim_fused
    clock.now = 1.5
    with pytest.raises(DimScreenPause) as paused:
        gate.look()
    assert str(paused.value) == DIM_SCREEN_PAUSE_PROMPT and obs.dim_fused
    assert gate.tracker.last is None and not taps
    obs._roi_hint = "sample"
    obs.glance()
    assert not obs.dim_hold and not obs.dim_fused and obs.dim_count == 0
    assert obs._roi_hint is None and not obs.read(prior.obs).complete
    assert gate.press("back", Effect.BACK).verdict is Verdict.HOLD
    assert gate.look().complete and gate.tracker.streak == 1


def test_engine_suspends_without_click_or_restart():
    gate, obs, clock, taps = setup_gate(*([picture(54)]*4), diagnostics=True)
    state = State("watch", on={"sample": lambda *_: Wait()}, poll=.5)
    events = []
    engine = Engine(Chart("test", "watch", {"watch": state}), gate, clock,
                    journal=lambda event, **kw: events.append((event, kw)))
    result = engine.run("test")
    prompt = "检测到屏幕亮度过低（可能触发系统省电自动压暗），为防止误触已安全暂停，请关闭省电调光后点击继续"
    assert result.fault is Fault.INPUT and result.result == DIM_SCREEN_PAUSE_PROMPT == prompt
    assert ("input_suspended", dict(reason="dim_screen", message=prompt)) in events
    assert obs.dim_fused and obs.dim_count == 4 and not taps and not obs.ocr_calls


def test_armed_start_fuses_at_pre_send_recheck(tmp_path):
    gate, obs, clock, taps = setup_gate(picture(180), *([picture(36)]*5))
    gate.ledger = StartLedger(tmp_path / "starts.jsonl", clock.wall)
    gate.look()
    permit = gate.ledger.reserve("test")
    # A delayed delivery must revalidate even though the first proof was bright.
    gate._journal = lambda event, **_: clock.sleep(.5) if event == "press" else None
    clock.on_sleep = lambda: setattr(clock, "now", clock.now + .35)
    with pytest.raises(DimScreenPause):
        gate.press("go", Effect.START_RACE, permit)
    assert obs.dim_fused and not taps and permit.used
    assert gate.ledger.entries[permit.entry.id].phase == CANCELLED
    with pytest.raises(StartBlocked):
        gate.ledger.arm(permit)


def test_reset_and_recovery_invalidate_cached_proof():
    gate, obs, _, taps = setup_gate(picture(150), picture(24), picture(79), picture(80), picture(170))
    old = gate.look()
    obs.glance()
    obs.glance()
    assert obs.dim_hold
    obs.glance()
    assert not obs.dim_hold and gate.review("back", Effect.BACK).verdict is Verdict.HOLD
    assert not obs.read(old.obs).complete
    gate.look()
    obs.reset_session()
    assert gate.press("back", Effect.BACK).verdict is Verdict.HOLD and not taps


def test_queued_input_cannot_outlive_dim_interval():
    gate, obs, _, taps = setup_gate(picture(140), picture(24), picture(160))
    gate.look()

    def during_queue(event, **_):
        if event == "press":
            gate.look()
            assert obs.dim_hold
            gate.look()
            assert not obs.dim_hold

    gate._journal = during_queue
    assert gate.press("back", Effect.BACK).verdict is Verdict.HOLD and not taps


from pytest_adapter import pytest_suite

load_tests = pytest_suite(__file__)
