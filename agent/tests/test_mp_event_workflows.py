"""Generated player task contracts and long-running MP batch boundaries."""
from __future__ import annotations

from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import patch

from test_mp_runtime import IsolatedMPTest, ROOT, _FakeContext, _FakeController
from ma9_agent.mp_event_screen import Event, LIMITS, CLASSIC_LIMIT
from ma9_agent.mp_workflows import BATCH_SIZE, RUN_LENGTHS, complete_batch, resolve_series, run_batches
from runtime_action import MPEventRunAction, resolve_mp_loop_params


def successful():
    row = dict(status="completed", start_sent=True, entered=True, race_finished=True,
               result_confirmed=True, result_evidence=["settlement_ocr"], settled=True, returned=True)
    return dict(status="completed", max_rounds=BATCH_SIZE, completed_rounds=BATCH_SIZE,
                stats=dict(matches_completed=BATCH_SIZE, start_operations=BATCH_SIZE),
                rounds=[dict(row, round=i + 1) for i in range(BATCH_SIZE)])


class WorkflowTests(IsolatedMPTest):
    def setUp(self):
        super().setUp()
        import importlib.util
        spec = importlib.util.spec_from_file_location("workflow_builder", ROOT / "tools/build_baseline_package.py")
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        root = self.outputs["stats_path"].parent
        builder.write_interface(root, builder.build_options())
        builder.copy_pipelines(root)
        self.ui = json.loads((root / "interface.json").read_bytes())
        self.nodes = {}
        for path in (root / "resource/pipeline").glob("*.json"):
            self.nodes.update(json.loads(path.read_bytes()))
        self.ctx = _FakeContext(_FakeController())
        self.ctx.get_node_data = self.nodes.get

    def set_option(self, name, case):
        value = next(c for c in self.ui["option"][name]["cases"] if c["name"] == case)
        self.nodes.update(value["pipeline_override"])

    def argv(self, event):
        entry = f"多人_{event.value}入口"
        node = self.nodes[entry]
        self.assertEqual(node["custom_action"], "ma9_mp_event_run")
        return SimpleNamespace(node_name=entry, custom_action_param=json.dumps(node["custom_action_param"]))

    def test_new_presets_only_start_selected_event(self):
        self.assertEqual([t["label"] for t in self.ui["task"][:3]], ["经典多人", "试驾挑战", "周末对决"])
        for t in self.ui["task"]:
            self.assertIn(t["entry"], self.nodes)
            for key in t.get("option", []):
                self.assertIn(key, self.ui["option"])
        for name, option in self.ui["option"].items():
            for obj in [option, *option.get("cases", [])]:
                self.assertFalse(set(obj.get("pipeline_override", {})) - self.nodes.keys(), name)
        for event in Event:
            self.assertEqual(resolve_series(self.ctx, self.argv(event)).mode, "preview")
            task = next(t for t in self.ui["task"] if t["name"] == event.value)
            self.assertFalse(task["default_check"])
        self.nodes["多人_配置_段位锁定"] = {"attach": {"player_league": "传奇"}}
        for name, cap in [("经典多人", CLASSIC_LIMIT), *((e.value, LIMITS[e]) for e in Event)]:
            preset = next(p for p in self.ui["preset"] if p["name"] == f"{name} · 刷到 {cap} 分")
            items = [t for t in preset["task"] if t["enabled"]]
            self.assertEqual(len(items), 1)
            selected = items[0]
            t = next(t for t in self.ui["task"] if t["name"] == selected["name"])
            self.assertEqual(t["label"], name)
            for key, val in selected["option"].items():
                self.set_option(key, val)
            if name == "经典多人":
                p = self.classic()
                self.assertEqual((p["stop_rule"], p["max_rounds"], p["repeat_batches"]),
                                 ("series_full", BATCH_SIZE, True))
                self.assertNotIn("player_league", p)
            else:
                cfg = resolve_series(self.ctx, self.argv(Event(name)))
                self.assertTrue(cfg.limit and cfg.repeat and cfg.live and not cfg.allow_weak)
        self.set_option("试驾挑战_运行方式", "持续运行")
        self.set_option("试驾挑战_选车", "改选可用车中性能最高的")
        trial = resolve_series(self.ctx, self.argv(Event.TRIAL))
        weekend = resolve_series(self.ctx, self.argv(Event.WEEKEND))
        self.assertTrue(trial.repeat and trial.live and not trial.limit and trial.allow_weak)
        self.assertTrue(weekend.limit and not weekend.allow_weak)
        self.assertEqual(set(RUN_LENGTHS), {c["pipeline_override"]["周末对决_配置_运行"]["attach"]["mode"]
                                          for c in self.ui["option"]["周末对决_运行方式"]["cases"]})

    def classic(self):
        return resolve_mp_loop_params(self.ctx, json.dumps(self.nodes["多人_通用循环入口"]["custom_action_param"]))

    def test_classic_legend_or_continuous_and_preview_reset(self):
        self.set_option("多人_运行模式", "实机自动开赛")
        self.set_option("多人_运行局数", "持续运行")
        self.set_option("多人_达标停止", "刷满或上传奇即停")
        self.assertEqual(self.classic()["stop_rule"], "series_full_or_legend")
        self.set_option("多人_达标停止", "仅按局数")
        self.assertEqual(self.classic()["stop_rule"], "none")
        self.assertTrue(self.classic()["repeat_batches"])
        self.set_option("多人_运行模式", "仅选车预演")
        self.assertFalse(self.classic().get("repeat_batches"))
        self.set_option("多人_运行模式", "实机自动开赛")
        self.set_option("多人_运行局数", "持续挂机（999 局）")
        self.assertFalse(self.classic().get("repeat_batches"))
        self.assertEqual(self.classic()["max_rounds"], 999)

    def test_reject_wrong_entry_unknown_and_untyped_choices_without_input(self):
        argv = self.argv(Event.TRIAL)
        with self.assertRaises(ValueError):
            resolve_series(self.ctx, SimpleNamespace(node_name="多人_周末对决入口",
                                                     custom_action_param=argv.custom_action_param))
        for suffix, bad in (("运行", {"mode": "race"}), ("运行", {"mode": True}),
                            ("选车", {"allow_weak": 1}), ("运行", {"allow_start_race": True}),
                            ("选车", {"upload_race_tape_enabled": True})):
            name = f"试驾挑战_配置_{suffix}"
            with patch.dict(self.nodes, {name: {"attach": bad}}), patch("ma9_agent.mp_workflows.run_series") as run:
                with patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                    self.assertFalse(MPEventRunAction().run(self.ctx, argv))
                run.assert_not_called()
        self.assertEqual(self.ctx.tasker.controller.actions, [])

    def test_partial_or_conflicting_report_cannot_authorize_more_races(self):
        report = successful()
        for change in ({"completed_rounds": "20"}, {"stats": None}, {"stats": {}},
                       {"rounds": None}, {"rounds": [{}] * BATCH_SIZE},
                       {"diagnostics": ["round:write_failed"]}, {"stop_reason": "done"}):
            self.assertFalse(complete_batch(dict(report, **change), BATCH_SIZE))
        for change in ({"round": 1}, {"result_evidence": []}, {"result_evidence": ["hud"]},
                       {"result_evidence": "result_screen"}, {"stop_reason": "goal"}):
            broken = deepcopy(report)
            broken["rounds"][3].update(change)
            self.assertFalse(complete_batch(broken, BATCH_SIZE))

    def test_only_repeat_fully_confirmed_batches(self):
        def run():
            return run_batches(self.ctx, ROOT, None, repeat=True, max_rounds=BATCH_SIZE, allow_start_race=True)
        first = successful()
        reached = dict(status="stopped_target_reached", completed_rounds=2)
        with patch("ma9_agent.mp_runtime.run_mp_repeatable_loop", side_effect=[first, reached]) as loop, \
                patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
            self.assertEqual(run()["workflow_completed"], BATCH_SIZE + 2)
            self.assertEqual(loop.call_count, 2)
        for key in ("entered", "start_sent", "settled", "result_confirmed", "returned", "race_finished"):
            broken = deepcopy(first)
            broken["rounds"][1][key] = False
            with patch("ma9_agent.mp_runtime.run_mp_repeatable_loop", return_value=broken) as loop, \
                    patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                self.assertEqual(run()["status"], "batch_unverified")
                self.assertEqual(loop.call_count, 1)
        def interrupt(*args, **kw):
            self.ctx.tasker.stopping = True
            return first
        with patch("ma9_agent.mp_runtime.run_mp_repeatable_loop", side_effect=interrupt) as loop:
            run()
            self.assertIsNone(run())
            self.assertEqual(loop.call_count, 1)
