# MA9

[English](README.md) · 简体中文

MA9 是基于 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 与 [MFAAvalonia](https://github.com/SweetSmellFox/MFAAvalonia) 构建的《狂野飙车 9》国服自动化工具，面向 Windows + MuMu 模拟器环境设计。

经典多人支持青铜到传奇 9 个段位，内置 83 张擂台和 178 张多人 TouchDrive v2 策略。功能包括优先选车、动态奖励、达标停止和本地战报。九段位逐一实测、连续十局与长期稳定性仍待验收。详见[多人可靠性记录](docs/mp-reliability-20261212.md)。

**12 月 12 日进度**　此前版本通过 5 局连续复验。提高选车门槛后实测 3/3。当前版本进一步限制视觉兜底反复切换路线。[分阶段实测记录](docs/mp-reliability-20261212.md) · [车单与数据实验](docs/mp-data-and-garage-20261212.md) · [分发与看板](docs/ma9-packaging.md)

---

## 核心特性

### 1. 经典多人模式（支持 9 个段位）
- **全 9 段位自动适配**：覆盖青铜、白银、黄金、白金、翡翠、钻石、精英、宗师、传奇全 9 段位（兼容段位降级保护及周末 4 卡多人入口布局），亦可在高级设置中手动锁定指定段位。
- **261 张全量 TouchDrive Strategy v2 策略包 + 视觉兜底**：
  - 开赛加载页自动识别 22 城中英文赛道横幅，命中策略时按进度百分比执行漂移、紫喷/完美蓝喷、路线切换等精细控制，并带空中/跳板防误触守卫。
  - 未命中路线策略或进度卡顿时，自动无缝切入小地图弯道与氮气条视觉智能兜底，并将未知中文赛道名记入 `debug/mp_unmatched_tracks.jsonl` 便于持续补全别名。
- **高效智能选车 + 自定义车单**：
  - 内置 9 段位优先车单（`data/sources/mp_car_selection_strategy.json`），支持在图形界面直接输入逗号分隔的自定义优先车型，或放置 `config/mp_car_selection_strategy.json` 持久化覆盖。
  - 支持同屏 0 滑快速复用、无油自动按满星从高到低倒序兜底、自动开启「仅拥有」筛选与 TouchDrive、跨低段位兜底，并严格拦截升星/解锁/图纸页/蓝币补油。
  - 所有候选车最多差 1 星，且当前性能分必须达到国服满星满改性能分的 90%。可进一步限制最低星级和缺星数。列表只用于提前排除，详情和开赛前仍需复核。选“跨页按车单查找”可在每段最多 8 页中定位优先车，找不到合格候选则按跨段设置处理。
- **达标自动停止**：支持按局数（`1 / 3 / 5 / 10 / 20 / 50 / 999 持续挂机 / 自定义`）以及按 **目标段位、目标评级分、目标系列赛里程碑分、目标排行榜名次（或组合条件）** 达标自动安全停止。
- **动态奖励与全量结算处理**：
  - 内置 23 类常见游戏弹窗枚举与安全关闭器（促销礼包、赛季轮播、玩法提示、断线结算、中文局内暂停菜单、名人堂/狂野之星免费奖励、升/降级提示、错失机会等）。
  - 里程碑「动态奖励 / 从这组奖励中选一个」默认实时避开底下带红币「交易价格」标识的满星图纸，优先选最左无红币卡，也支持按自定义车型名优先或固定卡位选择。
- **全程蓝币零消费硬守卫 & 多轮异常自愈**：
  - 硬拦截所有蓝币/点券/现金消费确认弹窗、付费补油/补票与升星/解锁按钮，绝不自动消耗蓝币。
  - 瞬时网络故障和开赛前导航异常按重试上限恢复。顶号、消费提示、结果未知或结算超时会停止。开赛操作次数最多等于目标局数。
- **实时战报统计 & 轻量化匿名跑图磁带 (`ma9-race-tape-v2`)**：
  - 战报分别显示开赛操作、确认参赛、局内结束、确认结果与完整闭环。只有取得结果证据并结算返回后才累计目标局数。蓝币按多帧余额快照分别累计观测到的增加和减少，读数缺失显示未知。快照无法排除两次采样间的交易。
  - 每次运行单独保存到 `debug/sessions/<session_id>/`，保留摘要、逐局记录、事件和可选 v2 磁带。兼容最近战报和 `debug/race_tapes/mp_tapes.jsonl`。磁带记录性能分、已识别赛道、策略指纹、进度和控制事件，缺失字段保持未知。后台上传默认关闭，启用后使用有界队列，进程提前退出可能留下未发送记录。

### 2. 擂台（对决）与车库辅助工具
- **擂台五车弱防配置**：支持预演方案与自动配置五辆当前性能分最低的已拥有车辆（D/C/B/A/S/R，自动向下补足且不重复），停在五车页不自动开赛。
- **擂台离线识图与排阵引擎**：内置 354 辆国服车辆目录（`data/generated/vehicle_catalog.json`）、83 赛道 × 2 赛区 × 4 档策略快照（`data/generated/duel_mea_strategy.json`）、五图 OCR 解析（`mea_map_layout.py`）、BO5 Maximin 排阵求解（`mea_strategy.py`）与日常状态机框架（`gauntlet_daily_fsm.py`）。
- **个人车库自动扫描与累计导出**：支持全车库自动滚动采样、离线 OCR 导出及多次扫描可靠累计合并。
- **通用工具**：一键简体中文切换、通用弹窗清理、异地顶号立即顶回重进、多人只读状态诊断、多人赛道横幅只读识别测试。

---

## 下载与快速上手（普通用户）

### 1. 下载解压
从 [GitHub Releases](https://github.com/Testiphi/MA9/releases) 下载 Windows x64 分发包（如 `MA9-baseline`）并**完整解压到本地英文/普通目录**。请勿在压缩包内直接运行，也不要下载仓库 Source code 代替分发包。分发包自带 MFAAvalonia 图形界面、MaaFramework 与独立运行时，**无需安装 Python 或 VS Code**。

### 2. 环境准备
1. 安装 **MuMu 模拟器**（推荐 MuMu 12 / v5+），在模拟器设置中开启 **ADB 调试**。
2. 安装并登录《狂野飙车 9》国服，将游戏语言设为 **简体中文**，关闭会遮挡游戏画面的第三方悬浮窗。
3. 保持横屏 16:9 分辨率（推荐 `1280×720` 或 `1600×900`，控制器自动按短边 720 缩放）。 车库扫描另要求 MuMu 原生 1600×900 或 1920×1080，使用 EmulatorExtras。
4. 停在游戏主页或经典系列赛首页即可开始。

### 3. 首次运行建议
1. 双击解压目录中的 `MFAAvalonia.exe`。
2. 顶部确认：资源类型 **`官服`**、控制器类型 **`安卓端`**、设备列表中选中正在运行的 MuMu 模拟器，等待右下角日志显示连接成功。
3. 在 **常用任务** 中查看任务队列。左侧选择任务，中间调整设置，右侧查看实时画面和日志。默认只勾选 **经典多人**，模式为 **仅选车预演**。点击 **开始任务** 后停在车辆详情页，核对油量、星级和 TouchDrive。
4. **车辆星级** 可以跟随车单、只用满星、最多差 1 星、至少 4 星、至少 5 星或自定义。自定义允许分别输入最低星级和最多缺星数。例如最低 4 星、最多缺 1 星，会跳过 4/6 星车，允许 4/5 和 5/6 星车。
5. 切换至 **实机自动开赛** 才会显示运行局数、达标停止、赛道策略和动态奖励。默认单局，实际开赛会消耗燃油并改变评级。**展开高级设置** 可调整段位锁定、快选、跨段兜底、驾驶辅助、重试和磁带。
6. 顶部另有 **满星车预演** 和 **多人自检**。用加号创建自己的配置，可分别保存不同任务队列与参数。切换配置或迁移旧设置后请核对勾选任务、运行模式和局数。本地包关闭了缺少更新源时的自动版本检查。

### 4. 自定义优先车单
- **临时微调**：在「选车方案」选 `自定义优先车`，直接输入逗号分隔的英文车型关键词（如 `E-R9, REVUELTO, SPEIRLING, PANTHER`）。
- **按 9 段位长期定制**：将分发包内 `data/sources/mp_car_selection_strategy.json` 复制到 `config/mp_car_selection_strategy.json` 后按需增删排序；程序会优先读取 `config/` 下的用户配置，升级时请保留旧包，按需迁移自己的车单。

### 5. 问题反馈与日志说明
异常时请在本机保留分发包的 `debug/` 目录。分享前遮盖账号、截图中的个人信息及自定义上传地址。建议优先提供以下材料。
- 模拟器版本、游戏分辨率、触发页面描述；
- `debug/mp_session_stats.json`、`debug/mp_loop_run_live.json`、`debug/mp_unmatched_tracks.jsonl` 以及 `debug/maafw.log` / `debug/on_error` 截图。
- 公开上传日志前请自行检查是否包含本机路径或游戏昵称（`debug/race_tapes/mp_tapes.jsonl` 已做脱敏，不含账号/UID）。

---

## 当前已知边界与公测说明
- 多人历史记录中，完整成功任务最长为连续 5 局。有一次 10 局任务在第 10 局结算时停止。曾记录青铜、白金和翡翠。178 张多人策略中 53 张有中文主名，含别名共 167 张有中文名。策略文件中多人 `verified_live` 为 0，擂台为 28。
- **特殊多人 / 周末对决**：主页 4 卡周末布局已兼容；当前闭环默认针对左侧「经典系列赛」，特殊多人与周末对决轮换模式将在后续版本补充。
- **擂台（对决）**：五车弱防配置已可实机使用；日常进攻状态机与 83 图擂台策略包已完成离线验证，因擂台门票每日受限，将在多人大范围公测稳定后分阶段放开实机测试。

---

## 开发者指南与本地打包

Windows 开发环境初始化见 `.\tools\setup_dev.ps1`，依赖见 `agent/requirements*.txt`。

### 运行全量离线单元测试
```powershell
./.venv/Scripts/python.exe -X utf8 -m unittest discover -s agent/tests
```

### 一键构建干净的 Windows x64 分发包
```powershell
./.venv/Scripts/python.exe -X utf8 tools/build_baseline_package.py --force
```
构建脚本会自动执行 PyInstaller 打包、原生 MaaFramework DLL 队列 SHA-256 校验、`interface.schema.json` / `pipeline.schema.json` 架构校验、自定义动作注册探针与个人数据/绝对路径防泄漏检查，输出干净的可移植目录至 `dist/MA9-baseline/`。

| 目录 | 说明 |
| --- | --- |
| `agent/ma9_agent/` | 核心运行时模块（多人全段位闭环、23 类弹窗治理、蓝币硬守卫、TD Strategy v2 控制器与 HUD、22 城赛道识别、统计与 Race Tape v2、擂台识图/排阵/FSM） |
| `assets/resource/pipeline/` | MaaFramework Pipeline 定义（含 `mp_universal.json` 通用多人节点、导航、擂台弱防与通用恢复） |
| `data/generated/` | 354 车目录、83 擂台策略、178 多人策略、261 全量合并策略包与数字进度模板 |
| `data/sources/` | 可自定义 9 段位优先车单（`mp_car_selection_strategy.json`）、赛道别名表与车型源数据 |
| `tools/` | 基线分发包构建脚本（`build_baseline_package.py`）、选车排序工具与离线校验脚本 |

---

## 鸣谢与许可

MA9 基于 [MaaPracticeBoilerplate](https://github.com/MaaXYZ/MaaPracticeBoilerplate)，由 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 与 [MFAAvalonia](https://github.com/SweetSmellFox/MFAAvalonia) 驱动，并参考了 [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights) 的任务交互、状态管理与动作调度理念。

项目按 [GNU AGPL-3.0-or-later](LICENSE) 开源发布。源自 MaaPracticeBoilerplate 的部分保留原 MIT 版权与许可声明，见 [NOTICE](NOTICE) 与 [LICENSES/MIT-MaaPracticeBoilerplate.txt](LICENSES/MIT-MaaPracticeBoilerplate.txt)。
