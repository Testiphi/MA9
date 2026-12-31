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
    _, obs, clock, _ = setup_gate(picture(15, 6), picture(130), picture(0), picture(15, 6), dark, dark,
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
def test_isolated_highlight_requires_readable_control_without_blocking_ocr(width):
    frame = picture(60, 7).copy()
    frame[100:120, 100:100+width] = 190
    gate, obs, _, _ = setup_gate(picture(130), frame, frame, picture(140), frame, frame)
    obs._recognize = lambda _: [dict(text="返回", confidence=.99, box=[100, 100, 20, 20])]
    obs.glance()
    assert gate.look().complete and not obs.dim_hold
    assert gate.look().complete and gate.tracker.streak == 2
    obs.glance()
    assert gate.look().complete and not obs.dim_hold
    obs.reset_session()
    assert obs.peak_p98 == obs.dim_count == 0
    obs._recognize = lambda _: [dict(text="返回", confidence=.4, box=[100, 100, 20, 20])]
    assert not gate.look().complete and not gate.press("back", Effect.BACK).dispatched
    assert not obs.dim_hold and not obs.ocr_skips


@pytest.mark.parametrize("p995,p999", [(197, 249), (78, 94), (77, 95)])
def test_post_race_logo_keeps_ocr_and_breaks_dim_streak_after_cliff(p995, p999):
    # Reproduce race26 on the observer's 128 x 72 sampling grid.
    frame = np.full((72, 128, 3), 30, np.uint8)
    frame[:8], frame[-8:-2], frame[-2:] = 27, 36, 41
    frame[31:41, 59:69] = p995
    frame[35:37, 59:69] = p999
    assert np.percentile(frame[..., 0], (5, 50, 95, 98, 99.5, 99.9)).tolist() == [27, 30, 36, 41, p995, p999]
    gate, obs, clock, _ = setup_gate(picture(255), frame, picture(42), *([frame]*11), picture(42))
    gate.look()
    assert gate.look().complete and obs.peak_p98 == 255 and not obs.dim_hold
    assert not gate.look().complete and obs.dim_count == 1
    for _ in range(11):
        clock.sleep(.7)
        assert gate.look().complete
        assert not obs.dim_hold and not obs.dim_fused and obs.dim_count == 0
    assert obs.ocr_calls == 13 and obs.ocr_skips == 1
    assert not gate.look().complete and obs.dim_count == 1


@pytest.mark.parametrize("times", [range(10), [i*.5 for i in range(11)] + [6.49, 6.5]])
def test_both_frame_and_duration_thresholds_required_then_recover(times):
    gate, obs, clock, taps = setup_gate(*([picture(46)]*len(times)), picture(80), picture(140))
    for at in times[:-1]:
        clock.now = at
        prior = gate.look()
        assert obs.dim_hold and not obs.dim_fused
    clock.now = times[-1]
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
    gate, obs, clock, taps = setup_gate(*([picture(54)]*14), diagnostics=True)
    state = State("watch", on={"sample": lambda *_: Wait()}, poll=.5)
    events = []
    engine = Engine(Chart("test", "watch", {"watch": state}), gate, clock,
                    journal=lambda event, **kw: events.append((event, kw)))
    result = engine.run("test")
    prompt = "检测到屏幕亮度过低（可能触发系统省电自动压暗），为防止误触已安全暂停，请关闭省电调光后点击继续"
    assert result.fault is Fault.INPUT and result.result == DIM_SCREEN_PAUSE_PROMPT == prompt
    assert ("input_suspended", dict(reason="dim_screen", message=prompt)) in events
    assert obs.dim_fused and obs.dim_count == 14 and not taps and not obs.ocr_calls


def test_armed_start_fuses_at_pre_send_recheck(tmp_path):
    gate, obs, clock, taps = setup_gate(picture(180), *([picture(36)]*10))
    gate.ledger = StartLedger(tmp_path / "starts.jsonl", clock.wall)
    gate.look()
    permit = gate.ledger.reserve("test")
    # Nine dim captures while queued. The armed recheck sees the tenth after 6.5s.
    def during_queue(event, **_):
        if event == "press":
            for i in range(9):
                clock.now = i * .8
                obs.glance()

    gate._journal = during_queue
    with pytest.raises(DimScreenPause):
        gate.press("go", Effect.START_RACE, permit)
    assert obs.dim_fused and not taps and permit.used
    assert gate.ledger.entries[permit.entry.id].phase == CANCELLED
    with pytest.raises(StartBlocked):
        gate.ledger.arm(permit)


def test_reset_and_recovery_invalidate_cached_proof():
    gate, obs, _, taps = setup_gate(picture(150), picture(24), picture(77), picture(78), picture(170))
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
