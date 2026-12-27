"""Size gates and output-parity tests for tools/build_baseline_package.py and tools/baseline_packager."""
from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = ROOT / "tools"
PACKAGER_DIR = TOOLS_DIR / "baseline_packager"
ENTRYPOINT_PATH = TOOLS_DIR / "build_baseline_package.py"

for _entry in (str(ROOT), str(TOOLS_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from tools import baseline_packager as packager  # noqa: E402
from tools import build_baseline_package as builder  # noqa: E402

EXPECTED_INTERFACE_OPTION_ORDER = [
    "用户车库扫描方式",
    "用户车库扫描账号",
    "通用补划",
    "特赛模式",
    "领取周末奖励",
    "顺位兜底",
    "指定顺位",
    "战利品模式",
    "寻车模式",
    "寻车补票",
    "寻车场数",
    "寻车自定义场数",
    "寻车目标",
    "寻车指定车型",
    "杯赛模式",
    "杯赛补票",
    "杯赛旧奖励",
    "杯赛补试",
    "杯赛场数",
    "杯赛自定义场数",
    "杯赛级别",
    "擂台选车依据",
    "擂台车库账号",
    "顶号处理",
    "本轮购票",
    "金币换对手",
    "下防分钟",
    "下防小时",
    "定时下防",
    "提交资格赛",
    "擂台运行",
    "擂台进组时间",
    "多人上选车方式",
    "多人上分段顺位",
    "多人_高级设置",
    "多人_跑图磁带",
    "多人_磁带上传地址",
    "多人_异常自愈上限",
    "多人_视觉智能兜底",
    "多人_空中防误触",
    "多人_自动TD",
    "多人_仅拥有筛选",
    "多人_低分兜底",
    "多人_低段位兜底",
    "多人_同屏快选",
    "多人_段位锁定",
    "多人_选车方案",
    "多人_换车方式",
    "多人_进阶换车方式",
    "多人_自定义车单",
    "多人_倒序换车方式",
    "多人_运行模式",
    "多人_动态奖励",
    "多人_动态奖励卡位",
    "多人_动态奖励车名",
    "多人_赛道策略",
    "多人_达标停止",
    "多人_目标排名",
    "多人_目标段位",
    "多人_目标里程碑",
    "多人_目标评级分",
    "多人_循环方式",
    "多人_自定义局数",
    "多人中选车方式",
    "多人中分段顺位",
    "试驾挑战_选车",
    "试驾挑战_运行方式",
    "周末自动跳过",
    "周末对决_选车",
    "周末对决_运行方式",
    "游戏渠道",
    "战利品开始条件",
    "战利品重启",
    "特殊赛事模式",
    "特殊赛事目标",
    "特殊赛事指定车型",
    "特殊赛事阶段",
    "特殊赛事指定阶段",
    "周末爆冲模式",
    "周末爆冲目标",
    "周末爆冲指定车型",
    "周末爆冲场数",
    "周末爆冲自定义场数",
    "周末爆冲补票",
    "条件赛事模式",
    "条件赛事目标",
    "条件赛事关键词",
    "条件赛事场数",
    "条件赛事补票",
    "狂飙寻宝模式",
    "免费福利模式",
    "日常收尾内容",
    "挂机推送",
    "推送地址",
    "简报间隔",
    "三项轮转模式",
    "三项轮转顶号",
    "多人_优先图纸",
    "多人_优先图纸_D",
    "多人_优先图纸_C",
    "多人_优先图纸_B",
    "多人_优先图纸_A",
    "多人_优先图纸_S",
    "多人_优先图纸_R",
    "多人_优先车贴",
    "多人_优先车贴_D",
    "多人_优先车贴_C",
    "多人_优先车贴_B",
    "多人_优先车贴_A",
    "多人_优先车贴_S",
    "多人_优先车贴_R",
    "三项轮转范围",
]

EXPECTED_INTERFACE_TASK_ENTRIES = [
    ("开始唤醒", "国服_开始唤醒", ["游戏渠道"]),
    ("免费福利", "通用_免费福利入口", ["免费福利模式", "挂机推送"]),
    ("周末对决", "多人_周末对决入口", ["周末对决_运行方式", "周末对决_选车", "周末自动跳过", "领取周末奖励", "通用补划", "顺位兜底"]),
    ("试驾挑战", "多人_试驾挑战入口", ["试驾挑战_运行方式", "试驾挑战_选车", "通用补划", "多人中选车方式"]),
    ("经典多人模式（全 9 段位自动循环）", "多人_通用循环入口", ["多人_运行模式", "多人_选车方案", "多人_高级设置", "通用补划", "多人上选车方式"]),
    ("擂台：资格赛与进攻", "对决_日常入口", ["擂台运行", "提交资格赛", "定时下防", "下防小时", "下防分钟", "金币换对手", "本轮购票", "顶号处理", "通用补划", "擂台选车依据"]),
    ("每日杯赛蓝币", "每日杯赛_入口", ["杯赛模式", "通用补划"]),
    ("每日条件赛事", "每日条件_入口", ["条件赛事模式", "通用补划"]),
    ("每日寻车", "每日寻车_入口", ["寻车模式", "通用补划"]),
    ("日常收尾", "通用_日常收尾入口", ["日常收尾内容", "挂机推送"]),
    ("每日车辆战利品", "每日车辆战利品_入口", ["战利品模式", "通用补划", "顺位兜底", "战利品开始条件", "战利品重启"]),
    ("里程碑刷满", "多人_全部刷满入口", ["领取周末奖励", "通用补划"]),
    ("N74称霸", "赛季_N74入口", ["特赛模式", "通用补划"]),
    ("车库：自动扫描并识别导出", "用户车库_自动扫描识别并导出", ["用户车库扫描账号", "用户车库扫描方式"]),
    ("特殊赛事", "赛季_特殊赛事入口", ["特殊赛事模式", "特殊赛事目标", "特殊赛事阶段", "通用补划"]),
    ("周末爆冲", "赛季_周末爆冲入口", ["周末爆冲模式", "通用补划"]),
    ("狂飙寻宝", "赛季_狂飙寻宝入口", ["狂飙寻宝模式"]),
    ("推送测试", "通用_推送测试入口", ["挂机推送"]),
    ("三项轮转", "多人_三项轮转入口", ["三项轮转模式", "三项轮转顶号", "三项轮转范围", "通用补划"]),
]


def _make_skeleton_fixture(bundle_dir: Path, work_dir: Path) -> None:
    cohort_dir = bundle_dir / "native-cohort"
    skel_dir = bundle_dir / "mfa-skeleton"
    cohort_dir.mkdir(parents=True)
    skel_dir.mkdir(parents=True)

    for name in builder.TOP_FILES:
        (skel_dir / name).write_bytes(b"stub-top")
    for name, _ in builder.COHORT_PINS.values():
        (cohort_dir / name).write_bytes(b"cohort-pin")
        # Duplicate in skel/libs must be excluded by copy_tree.
        (skel_dir / "libs").mkdir(parents=True, exist_ok=True)
        (skel_dir / "libs" / name).write_bytes(b"stale-skel-dll")
    (skel_dir / "libs/keep.dll").write_bytes(b"keep-lib")
    (cohort_dir / "host_witness_1600.dll").write_bytes(b"witness-dll")

    (skel_dir / "libs/MaaAgentBinary/maatouch/universal").mkdir(parents=True)
    (skel_dir / "libs/MaaAgentBinary/maatouch/universal/maatouch").write_bytes(b"maatouch")
    (skel_dir / "libs/MaaAgentBinary/unlisted.tmp").write_bytes(b"drop-me")

    (skel_dir / "runtimes/win-x64/native").mkdir(parents=True)
    (skel_dir / "runtimes/win-x64/native/extra.dll").write_bytes(b"extra-native")
    (skel_dir / "resource/model/ocr").mkdir(parents=True)
    (skel_dir / "resource/model/ocr/keys.txt").write_text("stub\n", encoding="utf-8")

    (skel_dir / "config").mkdir(parents=True)
    builder.write_json(
        skel_dir / "config/config.json",
        {
            "EnableCheckVersion": True,
            "UI.MainWindow.PositionX": 320,
            "UI.MainWindow.PositionY": 180,
            "UI.DashboardCardGrid.Layout.TaskQueueView": [
                {"Id": "task_list", "Col": 9, "Row": 9},
                {"Id": "settings", "Col": 9, "Row": 9},
                {"Id": "task_desc", "Col": 9, "Row": 9},
                {"Id": "live_view", "Col": 9, "Row": 9},
                {"Id": "log", "Col": 9, "Row": 9},
            ],
        },
    )
    builder.write_json(skel_dir / "config/maa_option.json", {"logging": True})

    dist_agent = work_dir / "dist/ma9-agent"
    dist_agent.mkdir(parents=True)
    (dist_agent / "ma9-agent.exe").write_bytes(b"frozen-agent")
    (dist_agent / "opencv_videoio_ffmpeg4100_64.dll").write_bytes(b"drop-ffmpeg")


class BaselinePackagerTests(unittest.TestCase):
    def test_file_line_limits_and_thin_entrypoint(self):
        self.assertTrue(ENTRYPOINT_PATH.is_file())
        self.assertTrue(PACKAGER_DIR.is_dir())

        entry_source = ENTRYPOINT_PATH.read_text(encoding="utf-8")
        entry_lines = len(entry_source.splitlines())
        ast.parse(entry_source, filename=ENTRYPOINT_PATH.name)
        self.assertLessEqual(
            entry_lines, 300,
            f"tools/build_baseline_package.py must stay <= 300 lines (got {entry_lines})",
        )

        expected_modules = {
            "__init__.py",
            "bundle_assembly.py",
            "constants.py",
            "event_options.py",
            "mp_options.py",
            "options_tree.py",
            "pe_verifier.py",
            "player_docs.py",
            "ui_layout.py",
        }
        py_files = sorted(p for p in PACKAGER_DIR.rglob("*.py") if "__pycache__" not in p.parts)
        self.assertTrue(expected_modules.issubset({p.name for p in py_files}))

        violations = []
        for path in [ENTRYPOINT_PATH, *py_files]:
            src = path.read_text(encoding="utf-8")
            ast.parse(src, filename=path.as_posix())
            count = len(src.splitlines())
            if count > 600:
                violations.append(f"{path.relative_to(ROOT).as_posix()}: {count} lines > 600")
        self.assertEqual(violations, [])

    def test_public_reexports_and_standalone_spec_loading(self):
        required_symbols = (
            "ROOT", "DEFAULT_BUNDLE", "DEFAULT_OUTPUT", "DEFAULT_WORK",
            "AGENT_ENTRY", "MANIFEST", "CATALOG", "MARKER", "REQUIRED_RUNTIME_MARKERS",
            "FRAMEWORK_VERSION", "DEFAULT_VERSION", "COHORT_PINS", "WITNESS_SHA",
            "COHORT_RECEIPT_SHA", "ENGLISH_OCR_PINS", "TOP_FILES", "AGENT_BIN_RE",
            "DEFENSE_OPTION", "ROTATING_SERIES", "MP_UNIVERSAL_OPTIONS",
            "AVAILABLE_TICKETS_MODE", "TASK_DISPLAY", "TASKS", "REMOVED_TEST_TASKS",
            "VERBATIM_PIPELINES", "TRIMMED_PIPELINES", "USER_GARAGE_PIPELINE",
            "SHARED_DATA_FILES", "read_json", "write_json", "sha", "file_hashes",
            "verify_pe", "verify_delivered_cohort", "create_sdk_shadow",
            "select_sdk_shadow", "verify_analysis_sdk_sources", "preflight",
            "copy_tree", "copy_agent_binaries", "build_options", "write_interface",
            "copy_pipelines", "write_coverage_manifest", "write_markers",
            "player_layout", "assemble", "probe_registered_actions",
            "validate_schemas", "validate_package", "main",
        )
        for name in required_symbols:
            self.assertTrue(hasattr(builder, name), f"missing re-export on build_baseline_package: {name}")

        spec = importlib.util.spec_from_file_location("standalone_baseline_builder", ENTRYPOINT_PATH)
        standalone = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(standalone)
        self.assertIs(standalone.build_options, packager.build_options)
        self.assertIs(standalone.write_interface, packager.write_interface)

        args = builder._build_parser().parse_args([
            "--output", "dist/custom",
            "--work", "build/custom",
            "--bundle", "deps/custom",
            "--force",
            "--strategy-trial-1214",
            "--pack",
            "--keep-work",
            "--version", "v0.6.0-rc1",
        ])
        self.assertTrue(args.force and args.strategy_trial_1214 and args.pack and args.keep_work)
        self.assertEqual(args.version, "v0.6.0-rc1")

    def test_interface_option_tree_order_and_schema_validity(self):
        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            raw_options = builder.build_options()
            self.assertEqual(len(raw_options), 134)
            self.assertEqual(raw_options["多人_运行模式"]["cases"][0]["name"], "仅选车预演")

            builder.write_interface(out, raw_options)
            builder.copy_pipelines(out)
            builder.validate_schemas(out)

            ui = builder.read_json(out / "interface.json")
            self.assertEqual(
                [(t["name"], t["entry"], t.get("option", [])) for t in ui["task"]],
                EXPECTED_INTERFACE_TASK_ENTRIES,
            )
            self.assertEqual(list(ui["option"].keys()), EXPECTED_INTERFACE_OPTION_ORDER)
            self.assertEqual(len(ui["preset"]), 14)
            self.assertEqual(len(ui["resource"]), 13)

            nodes = {}
            for p in sorted((out / "resource/pipeline").glob("*.json")):
                nodes.update(builder.read_json(p))
            for task in ui["task"]:
                self.assertIn(task["entry"], nodes)
                for opt_key in task.get("option", []):
                    self.assertIn(opt_key, ui["option"])

    def test_player_layout_and_engine_gray_daily_events_enabled(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            bundle = base / "bundle"
            work = base / "work"
            out = base / "package"
            out.mkdir()
            _make_skeleton_fixture(bundle, work)

            builder.assemble(out, bundle, work)
            builder.write_markers(out)

            engine_gray = builder.read_json(out / "config/engine_gray.json")
            self.assertEqual(
                engine_gray,
                {
                    "enabled": True,
                    "modes": {
                        "multiplayer": True,
                        "daily_loot": True,
                        "daily_events": True,
                    },
                },
            )
            self.assertIs(engine_gray["modes"]["daily_events"], True)

            self.assertEqual(
                builder.read_json(out / "config/status_server.json"),
                {"enabled": False, "port": 18391},
            )
            self.assertEqual(
                builder.read_json(out / "config/remote_config.json"),
                {"enabled": False, "url": ""},
            )

            ui_cfg = builder.read_json(out / "config/config.json")
            self.assertIs(ui_cfg["EnableCheckVersion"], False)
            self.assertNotIn("UI.MainWindow.PositionX", ui_cfg)
            self.assertNotIn("UI.MainWindow.PositionY", ui_cfg)
            cards = {c["Id"]: c for c in ui_cfg["UI.DashboardCardGrid.Layout.TaskQueueView"]}
            expected_slots = {
                "task_list": (0, 0, 3, 8),
                "settings": (3, 0, 5, 8),
                "task_desc": (8, 0, 4, 3),
                "live_view": (8, 3, 4, 3),
                "log": (8, 6, 4, 2),
            }
            for card_id, (col, row, w, h) in expected_slots.items():
                card = cards[card_id]
                self.assertEqual(
                    (card["Col"], card["Row"], card["ColSpan"], card["RowSpan"],
                     card["ExpandedColSpan"], card["ExpandedRowSpan"]),
                    (col, row, w, h, w, h),
                )

            self.assertTrue((out / "MA9-我的车单.html").is_file())
            self.assertTrue((out / "首次使用说明.md").is_file())
            self.assertTrue((out / "一键导出脱敏诊断包.cmd").is_file())
            self.assertTrue((out / builder.MARKER).is_file())
            for marker in builder.REQUIRED_RUNTIME_MARKERS:
                self.assertTrue((out / marker).is_file())
            self.assertTrue((out / "agent/ma9-agent/ma9-agent.exe").is_file())
            self.assertFalse((out / "agent/ma9-agent/opencv_videoio_ffmpeg4100_64.dll").exists())
            self.assertFalse((out / "libs/MaaAgentBinary/unlisted.tmp").exists())
            self.assertEqual((out / "runtimes/win-x64/native/MaaFramework.dll").read_bytes(), b"cohort-pin")
            self.assertFalse((out / "libs/MaaFramework.dll").exists())

    def test_tools_readme_index_and_archive_hygiene(self):
        readme = TOOLS_DIR / "README.md"
        self.assertTrue(readme.is_file())
        text = readme.read_text(encoding="utf-8")
        for heading in ("构建打包", "离线诊断与模拟器矩阵", "热更与分享码", "归档探针"):
            self.assertIn(heading, text)

        archive_dir = TOOLS_DIR / "archive"
        self.assertTrue(archive_dir.is_dir())
        archived = sorted(archive_dir.glob("*.py"))
        self.assertGreaterEqual(len(archived), 1)
        for path in archived:
            ast.parse(path.read_text(encoding="utf-8"), filename=path.as_posix())
            self.assertIn(f"tools/archive/{path.name}", text)


if __name__ == "__main__":
    unittest.main()
