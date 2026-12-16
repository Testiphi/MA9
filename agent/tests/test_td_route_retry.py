"""Pure and in-memory integration tests for the default-on binary route correction."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ma9_agent import race_controller as rc
from ma9_agent.td_hud_reader import TDHudReader, TDRouteIconDetector
from ma9_agent.td_race_adapter import MaaTDTouchActuator, run_td_strategy_race
from ma9_agent.td_route_retry import (
    CONFIG_NODE, Frame, Menu, RetryGuard, SWIPES, frame_for, read_pair, route_retry_enabled, same_menu, with_retry,
)
from ma9_agent.training_tape import TrainingTape
from test_race_strategy_v2 import sample_track_v2
from test_td_hud_reader import _paint_nitro_bar, _paint_td_icons, _render_progress_frame
from test_td_race_adapter import FakeClock, FakeContext, FakeController, FakeJob


A=dict(id='turn',action='swipe_left',progress_gte=25,not_after=29)
U=Menu(1,((20,22,.79,.51,192),(34,40,-.77,.74,580)))
V=Menu(0,((34,40,.77,.74,580),(20,22,-.79,.51,192)))

def obs(t,pair=None,route='none',p=25,**extra):
    return Frame(tick=0,now=t,p=p,fresh=True,idle=True,count=2 if pair else 0,
                 pair=pair,route=route,aid='turn' if route!='none' else None,**extra)

def series(late=False,direction=0):
    pair=U if not direction else V
    return ([obs(t,None if late else pair) for t in range(-400,0,50)]+
            [obs(0,None if late else pair,SWIPES[direction])]+
            [obs(t,None if t < (700 if late else 450) else pair) for t in range(150,1201,50)])

def simulate(seq,actions=(A,),ack=True,**kw):
    g=RetryGuard(actions,**kw)
    out=[]
    for i,x in enumerate(seq):
        d=g.before_apply(replace(x,tick=i))
        if x.route in SWIPES and ack is not None:
            g.applied(i,ack)
        if d:
            out.append(d)
    return out

def change(seq,t,**kw):
    return [replace(x,**kw) if x.now==t else x for x in seq]

class Behavior(unittest.TestCase):
    def test_one_only_and_mirror(self):
        for late in (False,True):
            for k in (0,1):
                route=SWIPES[k]
                found=simulate(series(late,k),[dict(A,action=route)])
                self.assertEqual(len(found),1)
                self.assertEqual(found[0].direction,route)
                self.assertEqual(found[0].frames,3)
                self.assertEqual(found[0].age_ms,800 if late else 550)

    def test_hud_gap_different_from_missing_icons(self):
        for kind in ('fresh','idle'):
            self.assertFalse(simulate(change(series(),300,**{kind:False})))
        self.assertFalse(simulate(change(series(),500,pair=None,count=0)))
        self.assertFalse(simulate(change(series(),500,count=3)))
        self.assertFalse(simulate(change(series(),500,pair=None,count=2)))
        self.assertFalse(simulate(change(series(),500,pair=V)))
        self.assertFalse(simulate(change(series(True),400,pair=V,count=2)))

    def test_no_deferred_second_menu(self):
        self.assertFalse(simulate(change(series(True),-200,count=2,pair=V)))
        self.assertFalse(simulate(change(series(),450,pair=Menu(1,(U.features[0],(20,23,0,.7,228))))))
        self.assertFalse(simulate(change(series(),0,pair=V)))
        self.assertFalse(simulate(change(series(),450,count=2,pair=None)))
        self.assertFalse(simulate(change(series(),300,route='tap')))

    def test_timing(self):
        for dt,expected in ((820,True),(870,True),(925,False)):
            q=[x for x in series(True) if x.now<650]
            # Keep the preceding blank on the same 50 ms cadence as onset.
            q.extend(obs(t) for t in reversed(range(dt-50,600,-50)))
            q.extend(obs(t,U) for t in range(dt,1101,50))
            self.assertEqual(bool(simulate(q)),expected)
            if dt==870:
                self.assertFalse(simulate([x for x in q if x.now<800 or x.now>=870]))
        self.assertFalse(simulate(change(series(),500,now=700)))
        self.assertFalse(simulate([x for x in series() if x.now!=300 and x.now!=350]))
        self.assertFalse(simulate(change(series(),550,p=27)))
        self.assertFalse(simulate(change(series(),500,p=24)))
        self.assertFalse(simulate(change(series(),500,p=None)))

    def test_processing_time_does_not_create_evidence(self):
        # A new capture start 450 ms after the first command cannot reach
        # the 480 ms minimum just because 52 ms of processing elapsed.
        q=[x for x in series() if x.now<=300]
        q.extend([replace(obs(t,U),captured=t-52) for t in [402,452,502]])
        self.assertFalse(simulate(q))
        q.append(replace(obs(552,U),captured=500))
        self.assertEqual(len(simulate(q)),1)
        self.assertFalse(simulate(change(q,502,captured=399)))
        self.assertFalse(simulate(change(q,502,captured=374)))

    def test_no_available_slot(self):
        for ack in (False,None):
            self.assertFalse(simulate(series(),ack=ack))
        for special in (dict(A,id='target_left_fork'),dict(A,id='industrial_second_ramp'),
                        dict(A,once=False)):
            self.assertFalse(simulate(series(),[special]))
        for op in ('swipe_left','swipe_right','tap','hold_drift','nitro_orange'):
            self.assertFalse(simulate(series(),[A,dict(id='soon',action=op,progress_gte=26)]))
        self.assertFalse(simulate(series(),[A,A]))
        self.assertFalse(simulate(series(),reserved=(0,)))
        self.assertFalse(simulate(series(),wait_for_icons=True))
        self.assertFalse(simulate(change(series(),500,idle=False)))
        self.assertFalse(simulate(change(series(True),700,route='swipe_right')))

    def test_observation_geometry(self):
        icons=[dict(slot_idx=i,cx=cx,cy=127,selected=i==1,blue_score=.72 if i else .02,
                    ring_score=.3 if i else .91,glyph_stats=dict(w=20,h=21,diag_corr=.75,center_fill=.51,n_px=180))
               for i,cx in enumerate((601,678))]
        a=read_pair(icons,1)
        self.assertTrue(a)
        self.assertTrue(same_menu(a,read_pair([SimpleNamespace(**z)for z in icons],1)))
        self.assertFalse(read_pair([dict(ic,cx=c)for ic,c in zip(icons,(640,717))],1))
        for patch in (dict(selected=True),dict(blue_score=.3),dict(ring_score=.51),
                      dict(glyph_stats={}),dict(glyph_stats=dict(icons[0]['glyph_stats'],w=float('nan')))):
            self.assertFalse(read_pair([dict(icons[0],**patch),icons[1]],1))
        self.assertFalse(read_pair(icons,False))

    def test_with_retry_is_non_mutating(self):
        cmd=rc.TDControlCommand()
        suggestion=simulate(series())[0]
        z=with_retry(cmd,suggestion)
        self.assertEqual(cmd.reasons,[])
        self.assertEqual(cmd.route_cmd,'none')
        self.assertEqual(z.route_cmd,'swipe_left')
        for kw in (dict(nitro_cmd='tap_1'),dict(drift_cmd='hold'),dict(route_cmd='tap')):
            with self.assertRaises(ValueError):
                with_retry(replace(cmd,**kw),suggestion)

    def test_controller_exclusions(self):
        c=SimpleNamespace(_verify_route=None,_left_fork=None,wait_for_icons=False,_industrial_ramp=None,
                          smart_drive_takeover_active=False,drift_active=False,_pending_nitro=[],
                          _serial_drift=None,_exit_only=None,_blue_expire_t=-1)
        def read_frame(**kw):
            args=dict(tick=50,now=650,age_ms=20,progress=25,fresh=True,hud=rc.TDHudSnapshot(hud_alive=True),
                      icons=[],held=False,blocked=False)
            return frame_for(c,rc.TDControlCommand(),**dict(args,**kw))
        self.assertTrue(read_frame().fresh)
        for kw in (dict(age_ms=220),dict(blocked=True),dict(fresh=False),dict(hud=rc.TDHudSnapshot(hud_alive=False))):
            self.assertFalse(read_frame(**kw).fresh)
        for item,value in (('smart_drive_takeover_active',True),('_verify_route',True),('wait_for_icons',True),
                           ('_left_fork',SimpleNamespace(start=23,end=26))):
            orig=getattr(c,item)
            setattr(c,item,value)
            self.assertFalse(read_frame().fresh)
            setattr(c,item,orig)
        c._industrial_ramp=True
        self.assertFalse(read_frame(progress=65).fresh)
        self.assertFalse(read_frame(held=True).idle)
        c._serial_drift=object()
        self.assertFalse(read_frame().idle)

    def test_new_race_clears_pending(self):
        g=RetryGuard([A])
        for i,x in enumerate(series()):
            if x.now==450:g.reset()
            self.assertIsNone(g.before_apply(replace(x,tick=i)))
            if x.route in SWIPES:g.applied(i,True)



class AdapterTests(unittest.TestCase):
    """Use the production icon reader, command loop, tape and actuator with mock I/O."""

    def drive(self, *, option=True, override=None, direction=0, late=False, success=False,
              outer=(), fail=False, wait=False, gap=False, with_tape=True, reader=None, full=False):
        direction_cmd = SWIPES[direction]
        doc = sample_track_v2(actions=[dict(A, action=direction_cmd, progress_gte=3, not_after=5)])
        before = _render_progress_frame(2)
        after = _render_progress_frame(3)
        if full:
            after = _paint_nitro_bar(after, fill_ratio=1.0, fill_rgb=(245, 210, 40), pink_border=True)
        xs = tuple(sorted((601, 678, *outer)))

        def menu(frame, goal=False):
            return _paint_td_icons(frame, xs, xs.index((601, 678)[direction if goal else 1 - direction]))

        frames = [before if late else menu(before)] * 10
        frames += [after if late else menu(after)] * (14 if late else 1)
        frames += [menu(after, goal=success)] * 24
        if gap:
            frames[14] = _render_progress_frame(None)
        ctrl = FakeController(frames)
        if fail:
            original = ctrl.post_swipe

            def failed(*args, **kwargs):
                original(*args, **kwargs)
                return FakeJob(succeeded=False)

            ctrl.post_swipe = failed
        context = FakeContext(ctrl)
        node = None if option is None else {"attach": {"enable_route_retry": option}}
        context.get_node_data = Mock(return_value=node)
        clock = FakeClock(step_s=0)
        tape = TrainingTape(doc, keep_images=False) if with_tape else None
        reader = reader or TDHudReader(detect_icons=wait)
        summary = run_td_strategy_race(
            context, doc, hud_reader=reader, enable_route_retry=override, training_tape=tape,
            wait_for_icons=wait, interrupt_check_interval_s=9.0, max_duration_s=1.85,
            monotonic=clock.monotonic, sleep=clock.sleep,
        )
        if override is None:
            context.get_node_data.assert_called_once_with(CONFIG_NODE)
        else:
            context.get_node_data.assert_not_called()
        if tape is not None:
            self.assertIsNone(tape.error)
            self.assertEqual(tape.dropped, 0)
        self.assertEqual((summary.planned_actions, summary.fired_actions, summary.missed_actions), (1, 1, 0))
        return ctrl.events, tape, summary

    def test_switch_keeps_first_command_and_adds_one_identical_swipe(self):
        for direction in (0, 1):
            for late in (False, True):
                with self.subTest(direction=direction, late=late):
                    args = dict(direction=direction, late=late)
                    off, old, first = self.drive(option=False, **args)
                    on, tape, second = self.drive(**args)
                    self.assertEqual(len(off), 1)
                    self.assertEqual(on, off * 2)
                    self.assertEqual(first.strategy_sha256_12, second.strategy_sha256_12)
                    self.assertEqual(len(tape.rows), len(old.rows))
                    changes = [(a, b) for a, b in zip(old.rows, tape.rows, strict=True)
                               if a["command"] != b["command"]]
                    self.assertEqual(len(changes), 1)
                    a, b = changes[0]
                    self.assertEqual(a["command"].route_cmd, "none")
                    self.assertEqual(b["command"].route_cmd, SWIPES[direction])
                    cause = "late_menu" if late else "unchanged"
                    self.assertIn("route_retry:" + cause + ":turn", b["command"].reasons)
                    self.assertEqual(tape.settings["route_retry_count"], 1)
                    self.assertTrue(tape.settings["route_retry_active"])
                    self.assertNotIn("route_retry_count", old.settings)
                    self.assertEqual([e[2] for e in tape.events], [3, 3])

    def test_charged_bar_waits_for_both_swipes_before_double_tap(self):
        _, tape, _ = self.drive(full=True)
        commands = [r["command"] for r in tape.rows]
        routes = [i for i, cmd in enumerate(commands) if cmd.route_cmd == "swipe_left"]
        sprays = [i for i, cmd in enumerate(commands) if cmd.nitro_cmd == "double_tap"]
        self.assertEqual(len(routes), 2)
        self.assertGreater(min(sprays), routes[-1])
        self.assertEqual(tape.settings["route_retry_count"], 1)

    def test_success_gap_unconfirmed_or_outer_slot_prevents_correction(self):
        for kwargs in (dict(success=True), dict(gap=True), dict(fail=True),
                       dict(outer=(524,)), dict(outer=(755,)), dict(outer=(524, 755))):
            with self.subTest(**kwargs):
                actions, tape, _ = self.drive(**kwargs)
                self.assertEqual(len(actions), 1)
                self.assertEqual(tape.settings["route_retry_count"], 0)

    def test_explicit_override_is_local_and_tape_is_optional(self):
        reader = TDHudReader(detect_icons=False)
        on, _, _ = self.drive(option=False, override=True, reader=reader, with_tape=False)
        self.assertFalse(reader.detect_icons)
        self.assertIsNone(reader.icon_detector)
        off, _, _ = self.drive(override=False, reader=reader, with_tape=False)
        self.assertEqual((len(on), len(off)), (2, 1))

    def test_wait_for_icons_is_exclusive(self):
        off, _, _ = self.drive(option=False, wait=True)
        on, tape, _ = self.drive(wait=True)
        self.assertEqual(on, off)
        self.assertFalse(tape.settings["route_retry_active"])
        self.assertFalse(any("route_retry:" in r for row in tape.rows for r in row["command"].reasons))

    def test_missing_option_defaults_on_and_explicit_off_is_recorded(self):
        for node in (None, {}, {"attach": {}}):
            ctx = SimpleNamespace(get_node_data=Mock(return_value=node))
            self.assertTrue(route_retry_enabled(ctx))
            self.assertFalse(route_retry_enabled(ctx, False))
        self.assertTrue(route_retry_enabled(object()))
        on, tape, _ = self.drive(option=None)
        off, disabled, _ = self.drive(option=False)
        self.assertEqual((len(on), len(off)), (2, 1))
        self.assertEqual(on, off * 2)
        for key in ("enable_route_retry", "route_retry_active"):
            self.assertIs(tape.settings[key], True)
            self.assertIs(disabled.settings[key], False)
        self.assertEqual(tape.settings["route_retry_count"], 1)
        self.assertNotIn("route_retry_count", disabled.settings)

    def test_bad_config_or_failed_lookup_stays_off(self):
        for value in (None, {}, 1, "true", "Yes", "False", [], False):
            ctx = SimpleNamespace(get_node_data=lambda _: {"attach": {"enable_route_retry": value}})
            self.assertFalse(route_retry_enabled(ctx))
            self.assertFalse(route_retry_enabled(ctx, value))
        self.assertFalse(route_retry_enabled(SimpleNamespace(get_node_data=Mock(side_effect=RuntimeError))))
        self.assertTrue(route_retry_enabled(None, True))

    def test_reserved_and_replay_modes(self):
        self.assertIsNone(RetryGuard.for_controller(rc.StrategyV2Controller(None)))
        doc = sample_track_v2(actions=[dict(A)])
        ctrl = rc.StrategyV2Controller(doc)
        self.assertIsNotNone(RetryGuard.for_controller(ctrl))
        self.assertIsNone(RetryGuard.for_controller(ctrl, manual_replay=object()))
        for event, aid in ((33, "center_left"), (608, "barrel2_lane_left_tight"),
                           (1856, "x2b_right"), (2232, "industrial_second_ramp"), (1, "target_left_fork")):
            action = dict(A, id=aid, action=SWIPES[int(event in (1856, 2232))])
            track = dict(doc, event_id=event, actions=[action])
            self.assertIsNone(RetryGuard.for_controller(rc.StrategyV2Controller(track)))

    def test_direct_backend_requires_explicit_submission_success(self):
        ctrl = FakeController()
        ctx = FakeContext(ctrl)
        ctx.run_action_direct = Mock(side_effect=[
            SimpleNamespace(success=True), SimpleNamespace(success=False), None,
        ])
        actuator = MaaTDTouchActuator(ctrl, context=ctx, sleep=lambda _: None)
        for acknowledged in (True, False, False):
            actuator.apply(rc.TDControlCommand(route_cmd="swipe_right"))
            self.assertIs(actuator.last_swipe_ok, acknowledged)
        self.assertEqual(ctx.run_action_direct.call_count, 3)
        self.assertFalse(ctrl.events)

    def test_a_stopped_swipe_or_failed_move_cannot_arm_retry(self):
        ctrl = FakeController()
        ctrl.post_touch_move = Mock(return_value=FakeJob(succeeded=False))
        context = FakeContext(ctrl)
        actuator = MaaTDTouchActuator(ctrl, context=context, sleep=lambda _: None)
        with self.assertRaisesRegex(RuntimeError, "route_swipe_failed"):
            actuator.apply(rc.TDControlCommand(route_cmd="swipe_left"))
        self.assertFalse(actuator.last_swipe_ok)
        self.assertEqual(ctrl.events[-1], ("touch_up", 3))

    def test_move_backend_and_cancellation_do_not_reuse_old_ack(self):
        ctrl = FakeController()
        ctrl.post_touch_move = Mock(return_value=FakeJob())
        context = FakeContext(ctrl)
        act = MaaTDTouchActuator(ctrl, context=context, sleep=lambda _: None)
        cmd = rc.TDControlCommand(route_cmd="swipe_left")
        act.apply(cmd)
        self.assertTrue(act.last_swipe_ok)
        self.assertEqual(ctrl.events[-1], ("touch_up", 3))
        self.assertEqual(ctrl.post_touch_move.call_count, 8)
        context.tasker.stopping = True
        act.apply(cmd)
        self.assertFalse(act.last_swipe_ok)
        self.assertEqual(act.touch_counts["route_swipe_left"], 1)

    def test_outer_veto_is_independent_of_original_slot_numbering(self):
        detector = TDRouteIconDetector(four_slots=True)
        base = TDRouteIconDetector()
        for xs in ((601, 678), (524, 601, 678), (601, 678, 755), (524, 601, 678, 755)):
            frame = _paint_td_icons(_render_progress_frame(3), xs, xs.index(678))
            self.assertEqual(len(base.detect(frame)[0]), 2)
            self.assertEqual(detector.has_outer_slot(frame), len(xs) > 2)
