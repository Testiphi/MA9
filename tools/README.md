# `tools/` 工程工具分层索引

本目录集中存放 MA9 的构建打包、跨端视觉诊断与离线回放、规则热更与路线分享码工具，以及经全仓零引用核验归档的早期一次性探针脚本。

> **零断链维护约定**：凡被 `.github/workflows/`、`agent/`、`android/`、`docs/` 或其他 `tools/` 脚本引用的工具，一律保留在 `tools/` 顶层原路径；仅将全库 `git grep` 确认零外部引用的一次性历史探针移入 `tools/archive/`。

---

## 一、构建打包（Build & Packaging）

负责 CI 资源准备、Schema 校验、桌面便携基线包构包、Android 资源包预置及本地选车/车单配置器生成。

| 工具路径 | 职责说明 |
| --- | --- |
| `tools/build_baseline_package.py` | 桌面免配置基线包薄入口（`<= 300` 行，re-export 全量公共符号并保持 CLI 100% 兼容） |
| `tools/baseline_packager/` | 基线构包模块化子包（单文件严格 `<= 600` 行）：<br>• `constants.py`：版本、二进制哈希钉死、任务表与 Pipeline 清单<br>• `pe_verifier.py`：AMD64 PE 签名校验、Maa SDK Shadow 隔离与 PyInstaller 冻结<br>• `mp_options.py` / `event_options.py` / `options_tree.py`：多人、每日/赛季赛事、车库与擂台选项树组装<br>• `ui_layout.py`：`interface.json` 顺序拼接、渠道 Overlay 与 `player_layout` 卡片布局<br>• `player_docs.py`：`MA9-我的车单.html`、首次使用说明、脱敏导出脚本与默认 `config/engine_gray.json`<br>• `bundle_assembly.py`：运行时骨架装配、Pipeline 裁剪与整包离线自检 |
| `tools/configure.py` | CI 与本地开发环境初始化（同步 PP-OCRv5 等基础模型资源） |
| `tools/validate_schema.py` | 校验 `assets/resource` 与 `interface.json` 是否符合 MaaFramework JSON Schema |
| `tools/build_agent.py` / `tools/install.py` | CI 标准独立 Agent 构建与 MFA 安装目录组装 |
| `tools/prepare_android_bundle.py` | 生成并校验 Android APK 内置 `assets/ma9_bundle` 视觉规则与数据资产 |
| `tools/package_notices.py` | 桌面便携包与 Android 资源包的开源许可证与合规声明写入/核验 |
| `tools/setup_dev.ps1` / `tools/prepare_release_deps.ps1` / `tools/build_windows_package.ps1` / `tools/build_host_witness.ps1` | Windows 开发环境初始化、运行时依赖预备与 `host_witness.dll` 原生插件构建脚本 |
| `tools/mp_car_planner.py` / `tools/mp_car_planner.html` | 离线「我的车单」可视化编辑器渲染与策略读写工具 |
| `tools/selection_gui.py` / `tools/build_selection_gui.py` / `tools/prepare_portable_preview.py` | 本地选车配置 GUI、独立可执行程序打包与便携预览目录生成 |
| `tools/prepare_*.py` / `tools/import_*.py` / `tools/sync_mea_strategy.py` / `tools/duel_allocator_sync.py` | 导航/循环 Pipeline 生成器、车型目录导入与擂台 MEA 策略事务同步工具 |

---

## 二、离线诊断与模拟器矩阵（Offline Diagnostics & Emulator Matrix）

负责单帧截图诊断、双端 OCR/视觉包一致性核验、多分辨率/比例视口与模拟器矩阵核验、会话审计及脱敏反馈导出。

| 工具路径 | 职责说明 |
| --- | --- |
| `tools/diagnose_screenshot.py` | 离线单张/批量截图页面识别、ROI 投影、风险词与控件命中诊断 |
| `tools/emulator_resolution_matrix.py` / `tools/vision_region_preview.py` | 模拟器多分辨率与长宽比（16:9 / 宽屏 / 平板）视口自适应矩阵核验与 ROI 可视化预览（`emulator_resolution_matrix.py` 为顶层保留入口） |
| `tools/replay_android_ocr.py` | Android 端 PP-OCR 模型离线推理回放与桌面端识别结果对齐 |
| `tools/check_vision_bundle.py` | 桌面便携包与 Android APK 成对视觉规则、数据别名、字节码及双引擎回放一致性核验 |
| `tools/replay_cycle_vision.py` / `tools/replay_vision_nodes.py` / `tools/replay_vision_ocr.py` / `tools/replay_vision_safety.py` | 轮转页面、通用视觉节点、双端 OCR 引擎与消费安全守卫离线回放 |
| `tools/replay_gauntlet_vision.py` / `tools/replay_season_vision.py` / `tools/replay_popup_package.py` / `tools/replay_event_meter.py` / `tools/replay_grade_tiles.py` / `tools/replay_nav_vision.py` / `tools/replay_popup_marks.py` | 擂台铭牌、赛季特殊赛事、弹窗关闭按钮与活动票数计量条专项离线回放 |
| `tools/diagnose_global_garage.py` / `tools/collect_vehicle_scan.py` / `tools/crosscheck_vehicle_scan.py` / `tools/duel_garage_stars_offline.py` | 全车库扫描实时只读采样诊断、离线星级复核与跨源交叉校验 |
| `tools/audit_basic_cycle.py` / `tools/audit_daily_loot.py` / `tools/audit_duel_position.py` / `tools/audit_popup_coverage.py` / `tools/mp_session_audit.py` / `tools/mp_tape_lab.py` | 实机会话账本审计、零消费核验与跑图磁带离线分析 |
| `tools/desktop_device.py` / `tools/run_engine.py` / `tools/run_*.py` | 桌面 ADB 设备无歧义连接绑定与各业务模块命令行运行入口 |
| `tools/export_issue_report.py` / `tools/pull_android_cycle.py` | 自动剥离路径、设备号、UID 与余额的脱敏 Issue 诊断包导出及安卓运行日志拉取 |

---

## 三、热更与分享码（Hot-Update Rule Packs & Route Share Codes）

负责纯数据规则包构建、签名校验、语义差异比对，以及跨端赛道跑法分享码编解码。

| 工具路径 | 职责说明 |
| --- | --- |
| `tools/build_rule_pack.py` | 纯数据规则热更包（`.zip` / `.ma9p`）确定性构建、`latest.json` 清单生成、版本语义 Diff 与禁执行文件（`.py`/`.dll`/`.so`/`.dex`）Fail-Closed 校验 |
| `tools/route_share.py` | `MA9R1:` 离线赛道跑法分享码编码（`encode`）、解码（`decode`）与严格 Schema 校验 CLI，供桌面端与 Android 宿主共用 |

---

## 四、归档探针（Archived Probes — `tools/archive/`）

以下早期一次性探针、人工录制与本地截图批量重命名脚本经全仓 `git grep` 确认**零外部引用**，已统一归档至 `tools/archive/` 降噪保留：

| 归档路径 | 历史用途说明 |
| --- | --- |
| `tools/archive/probe_account_conflict.py` | 早期 16:9 本地截图账号顶号弹窗离线探针（已被 `tools/tests/test_account_conflict.py` 替代） |
| `tools/archive/plan_live_duel_defense.py` | 早期读取 `debug/duel_tracks_live.json` 生成五车弱防草案的一次性脚本 |
| `tools/archive/run_duel_defense_setup.py` | 早期擂台五车防守独立命令行调试入口（已转正合入 `ma9_duel_defense_*` 动作） |
| `tools/archive/verify_duel_defense_setup.py` | 早期擂台五车防守槽位分配后的一次性实机核验探针 |
| `tools/archive/record_loot_manual.py` | 早期战利品人工示范 `getevent` 触控采样脚本 |
| `tools/archive/reprocess_vehicle_survey.py` | 早期车库调研目录未识别卡片离线补匹配脚本 |
| `tools/archive/normalize_champion_captures.py` | 早期冠军赛样本截图本地批量重命名一次性脚本 |
| `tools/archive/normalize_vehicle_captures.py` | 早期英文简称车型截图本地批量重命名一次性脚本 |

> 注：`verify_rp01_20261214.py`、`verify_mp_track_aliases.py`、`probe_vehicle_fields.py`、`probe_duel_tracks.py`、`probe_duel_vehicle_selection.py` 等仍被 `docs/` 或 `tools/tests/` 引用，按零断链原则保留在 `tools/` 顶层。
