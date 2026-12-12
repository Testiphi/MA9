# MA9

[English](README.md) · 简体中文

MA9 是基于 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 与 [MFAAvalonia](https://github.com/SweetSmellFox/MFAAvalonia) 构建的《狂野飙车 9》国服自动化工具，面向 Windows + MuMu 模拟器环境设计。

目前 **经典多人全 9 段位长时无人值守循环** 已完成实机 10 局连续压力验证（0 人工介入、0 蓝币消耗），内置 **261 张全量 TouchDrive Strategy v2 赛道策略包**（83 擂台 + 178 多人，覆盖全部 22 城）、智能优先选车与满星倒序兜底、动态奖励无红币自动选卡、达标自动停止、实时战报统计与轻量化 `ma9-race-tape-v2` 匿名跑图磁带，现已进入大范围实机公测阶段；擂台（对决）弱防配置、五图布局识图与日常状态机模块均已内置并完成离线验证，正按阶段推进实机验证。

---

## 核心特性

### 1. 经典多人模式（全 9 段位通用栏目，实机验证）
- **全 9 段位自动适配**：覆盖青铜、白银、黄金、白金、翡翠、钻石、精英、宗师、传奇全 9 段位（兼容段位降级保护及周末 4 卡多人入口布局），亦可在高级设置中手动锁定指定段位。
- **261 张全量 TouchDrive Strategy v2 策略包 + 视觉兜底**：
  - 开赛加载页自动识别 22 城中英文赛道横幅，命中策略时按进度百分比执行漂移、紫喷/完美蓝喷、路线切换等精细控制，并带空中/跳板防误触守卫。
  - 未命中路线策略或进度卡顿时，自动无缝切入小地图弯道与氮气条视觉智能兜底，并将未知中文赛道名记入 `debug/mp_unmatched_tracks.jsonl` 便于持续补全别名。
- **高效智能选车 + 自定义车单**：
  - 内置 9 段位优先车单（`data/sources/mp_car_selection_strategy.json`），支持在图形界面直接输入逗号分隔的自定义优先车型，或放置 `config/mp_car_selection_strategy.json` 持久化覆盖。
  - 支持同屏 0 滑快速复用、无油自动按满星从高到低倒序兜底、自动开启「仅拥有」筛选与 TouchDrive、跨低段位兜底，并严格拦截升星/解锁/图纸页/蓝币补油。
- **达标自动停止**：支持按局数（`1 / 3 / 5 / 10 / 20 / 50 / 999 持续挂机 / 自定义`）以及按 **目标段位、目标评级分、目标系列赛里程碑分、目标排行榜名次（或组合条件）** 达标自动安全停止。
- **动态奖励与全量结算处理**：
  - 内置 23 类常见游戏弹窗枚举与安全关闭器（促销礼包、赛季轮播、玩法提示、断线结算、中文局内暂停菜单、名人堂/狂野之星免费奖励、升/降级提示、错失机会等）。
  - 里程碑「动态奖励 / 从这组奖励中选一个」默认实时避开底下带红币「交易价格」标识的满星图纸，优先选最左无红币卡，也支持按自定义车型名优先或固定卡位选择。
- **全程蓝币零消费硬守卫 & 多轮异常自愈**：
  - 硬拦截所有蓝币/点券/现金消费确认弹窗、付费补油/补票与升星/解锁按钮，绝不自动消耗蓝币。
  - 遇服务器瞬时报错、网络波动或结算过渡异常时自动有界自愈重启（上限可调）；遇异地顶号或无法安全关闭的消费弹窗立即保护性停机。
- **实时战报统计 & 轻量化匿名跑图磁带 (`ma9-race-tape-v2`)**：
  - 每局结束实时在 MFAAvalonia 右侧日志推送单行战报，并持久化至 `debug/mp_session_stats.json`（含总/健康运行时长、局数与效率 `局/小时`、`金币/小时`、段位/评级分/里程碑/排名变化、胜率/前三率/均名次、策略命中率与蓝币 0 消耗审计）。
  - 默认仅在本地 `debug/race_tapes/mp_tapes.jsonl` 记录脱敏的 `ma9-race-tape-v2` 稀疏磁带（含赛道、车型/性能分/星级、跑法 SHA-12 指纹、官方用时/名次、每 2% 进度分段氮气曲线及关键动作跳变事件，不含任何账号/UID/隐私，单局 gzip 约 0.6–1.2 KB）；联网上传默认关闭，仅在用户主动填入自定义 HTTPS 接口时启用。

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
3. 保持横屏 16:9 分辨率（推荐 `1280×720` 或 `1600×900`，控制器自动按短边 720 缩放）。
4. 停在游戏主页或经典系列赛首页即可开始。

### 3. 首次运行建议
1. 双击解压目录中的 `MFAAvalonia.exe`。
2. 顶部确认：资源类型 **`官服`**、控制器类型 **`安卓端`**、设备列表中选中正在运行的 MuMu 模拟器，等待右下角日志显示连接成功。
3. 左侧任务列表默认已勾选 **`经典多人模式（全 9 段位自动循环）`**，右侧「任务设置」中可直接调整常规选项：
   - **首次安全验证**：可将「运行模式」先切为 **`仅选车预演`** 点「开始任务」，脚本会自动进选车页、核验有油车与 TouchDrive 并停在详情页（不开赛）。
   - **正式挂机**：将「运行模式」切回 **`实机自动开赛`**，建议先选 **`3 局（快速试跑）`** 观察完整选车、赛道策略执行与结算返回，确认无误后再切到 **`10 局`** 或 **`持续挂机（999 局）`** 并按需配置「达标自动停止」。
   - 如需微调段位锁定、同屏快选、空中防误触、自愈上限或跑图磁带上传，打开最下方的 **`展开高级设置`** 开关即可。

### 4. 自定义优先车单
- **临时微调**：在「选车方案」选 `自定义优先车`，直接输入逗号分隔的英文车型关键词（如 `E-R9, REVUELTO, SPEIRLING, PANTHER`）。
- **按 9 段位长期定制**：将分发包内 `data/sources/mp_car_selection_strategy.json` 复制到 `config/mp_car_selection_strategy.json` 后按需增删排序；程序会优先读取 `config/` 下的用户配置，升级主包时不会被覆盖。

### 5. 问题反馈与日志说明
若遇到卡页、未识别赛道或异常停止，请保留分发包内的 `debug/` 目录，反馈时附带：
- 模拟器版本、游戏分辨率、触发页面描述；
- `debug/mp_session_stats.json`、`debug/mp_loop_run_live.json`、`debug/mp_unmatched_tracks.jsonl` 以及 `debug/maafw.log` / `debug/on_error` 截图。
- 公开上传日志前请自行检查是否包含本机路径或游戏昵称（`debug/race_tapes/mp_tapes.jsonl` 已做脱敏，不含账号/UID）。

---

## 当前已知边界与公测说明
- **多人模式**：经典系列赛全 9 段位闭环已通过 10 局连续无人值守实机验证；178 张多人图中 53 张已校准国服中文名，其余 125 张新城市赛道暂以官方英文名 + 别名匹配，公测期间未命中的中文赛道名会自动走视觉智能氮气兜底并写入 `debug/mp_unmatched_tracks.jsonl` 持续补全。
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
