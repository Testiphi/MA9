# 参与 MA9 协作与数据贡献指南

欢迎参与 **MA9（《狂野飙车 9》国服开源自动化助手）** 的开发、测试与数据共建！无论是提交代码修复、校对赛道跑法、补充车型/赛道别名，还是通过脱敏工具反馈卡点与统计数据，都能直接提升日常循环的稳定性。

---

## 一、不可妥协的安全与隐私红线

所有 PR、Issue 与数据提交必须遵守以下硬性原则：

1. **默认零消费**：任何自动化流程不得默认触发蓝币补油、购票、金币刷新、点券兑换或充值/广告确认点击。
2. **严禁削弱安全门禁**：不得放宽 `screen_risk.py` / `currency_guard.py` 价格与暗底弹窗拦截、新状态机 `Effect.START_RACE` 的三帧一致性证明（`Policy(3, 0.40, Risk.CLEAR)` 与 `Gateway.AGED = 0.25s`）、发车账本 `starts.jsonl`「最多发一次」锁以及 30 分钟异地顶号冷却。
3. **隐私零入库**：严禁向仓库或公开 Issue 上传个人车库（`config/garage.json`）、通知密钥、原始未脱敏日志、跑图磁带压缩包（`debug/training_tapes/`）或包含玩家昵称/UID/俱乐部名的未打码截图。

---

## 二、普通玩家如何零门槛上报问题与贡献数据

如果你在使用分发包或源码挂机时遇到**卡页面、不认识弹窗、赛道未匹配策略或选车异常**，无需手动翻找复杂日志，可在项目根目录一键导出**自动脱敏摘要**：

```powershell
# 导出脱敏停机诊断摘要（自动剔除本机路径、UID、余额数值与车库信息）
python -X utf8 tools/export_issue_report.py --output issue_report.md

# 若愿意顺带贡献「未匹配赛道 OCR 名称」与「匿名策略完赛/夺冠用时统计」：
python -X utf8 tools/export_issue_report.py --include-track-telemetry --output issue_report.md
```

生成后先浏览确认 `issue_report.md` 内容无误，再直接粘贴到 GitHub Issue（选择 **Bug 反馈** 或 **赛道与识别数据贡献** 模板）：

- **遇到新弹窗 / 渠道启动广告 / 界面改版**：请用模拟器自带截图保存 **16:9 原生横屏 PNG**（不要用微信/QQ 二次压缩裁剪），**涂抹遮盖左上/个人栏的昵称与 UID 后**附在 Issue 中，注明游戏渠道（官服 / 华为 / Vivo / 九游等）与所在流程。
- **发现某条赛道跑法选路不理想或缺少别名**：记录「城市名 + 赛道显示名 + 进度百分比（0%–100%）+ 建议操作（左滑/右滑/漂移/氮气）」，通过数据贡献 Issue 提交。

---

## 三、仓库核心模块地图

| 目录 / 模块 | 职责说明 |
| --- | --- |
| `agent/ma9_agent/` | 桌面 MFA 与安卓 Chaquopy 宿主**双端共用**的识别、选车、驾驶控制器（`race_controller.py`、`td_race_adapter.py`）、三项轮转（`basic_cycle.py`）、每日/特赛/擂台与消费守卫（`screen_risk.py`、`currency_guard.py`） |
| `agent/ma9_agent/engine/` | 事务型状态机旁路引擎（持久化发车账本 `ledger.py`、三层发车像素哨兵与局部复核 `gateway.py` / `closeup.py`、滑动时间窗自愈 `recovery.py`），桌面入口为 `tools/run_engine.py` |
| `android/` | 安卓独立宿主（Kotlin 前台录屏服务、Shizuku 多指注入与无障碍单指降级、悬浮控制台、Chaquopy Python 3.10 + ONNX Runtime 端侧 OCR） |
| `data/generated/` | 车辆目录、261 赛道 Strategy v2 路线库（`all_261_strategies_v2.json`，严格区分 `scouted` 与经实机对抗获胜认证的 `verified_live`） |
| `data/sources/` & `data/validation/` | 满改分目录、车型/赛道别名证据表及离线选路交叉校验报告 |
| `tools/` | 离线视觉回放（`replay_cycle_vision.py`）、双端成对包一致性核验（`check_vision_bundle.py`）、桌面基线打包（`build_baseline_package.py`）与脱敏反馈导出（`export_issue_report.py`） |

---

## 四、本地开发环境与无设备离线验证

无需连接模拟器或真机即可在本地运行全套单元测试、Pipeline Schema 校验与真实 OCR 回放：

```powershell
# 1. 初始化子模块、Python 虚拟环境与 PP-OCRv5 模型资源
powershell -ExecutionPolicy Bypass -File .\tools\setup_dev.ps1

# 2. 运行 Agent 与工具链全量离线单测
$env:PYTHONPATH = 'agent;.;agent/tests;tools'
.\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s agent/tests
.\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tools/tests

# 3. 运行 MaaFramework 资源与 JSON Schema 检查（与 GitHub Actions check.yml 一致）
$env:NODE_OPTIONS = '--max-old-space-size=6144'
npm run check
.\.venv\Scripts\python.exe -X utf8 -B tools/validate_schema.py --schema-dir deps/tools --resource-dirs assets/resource --exclude-dirs assets/resource/announcement --interface-files assets/interface.json
```

> **MuMu 真机联调提示**：在 Windows 上连接 MuMu 12 调试时，请先设置 `$env:MA9_MUMU_ROOT = '<MuMuPlayer安装根目录>'` 以启用 `EmulatorExtras` 原生高速截屏（单帧截屏延迟约 10–15ms）；用 ADB 抓取样本图时请通过 Python `subprocess` 以二进制保存 `exec-out screencap -p`，避免使用 PowerShell `>` 重定向损坏 PNG 字节。

---

## 五、提交与 Pull Request 规范

本项目采用约定式提交（对齐 `.github/cliff.toml` 自动生成更新日志），提交标题建议使用中文：

- `feat(<scope>): ...` — 新增功能或自动化流程（如 `feat(engine): ...`、`feat(cycle): ...`、`feat(android): ...`）
- `fix(<scope>): ...` — 修复识别边界、卡点或消费误判回归（必须附带正/反离线单测！）
- `data(strategy): ...` — 赛道策略、车型目录或别名数据更新（区分 `scouted` 与有实机获胜回执的 `verified_live`）
- `build(tools): ...` / `docs: ...` / `test: ...` — 打包校验工具、文档或纯测试更新

提交 PR 前请确认：
1. 新增或修改视觉/弹窗规则均附带**正例（不误卡）与反例（出现价格/确认词 100% 拦停）**回归测试；
2. 若改动涉及双端共用模块或 `data/`，桌面包与安卓包可通过 `tools/check_vision_bundle.py` 校验；
3. `git status` 中不包含任何个人配置、截图原片或调试产物。
