# MA9 能力与验证范围

> [!NOTE]
> **历史基线快照说明（截至 2026-12-12）**：本表为 G26/G30 收拢期的阶段能力快照。后续双端三项轮转、安卓独立宿主、261 赛道策略认证（49 条 `verified_live`）、12-17 擂台 22/22 实机验收及新事务型状态机引擎进展，请参见 [README.zh-CN.md](../../../README.zh-CN.md)、[docs/ma9-packaging.md](../../../docs/ma9-packaging.md)、[docs/ma9-gauntlet-live-20261217.md](../../../docs/ma9-gauntlet-live-20261217.md) 与 [docs/ma9-state-machine.md](../../../docs/ma9-state-machine.md)。


当前擂台源码的验证范围见[五槽选车](../../../docs/ma9-gauntlet-lineup-20261213.md)和[日常保护与 BO5](../../../docs/ma9-gauntlet-daily-guards-20261213.md)。日常循环在异地登录、断线、未完赛或消费不明时停止。该流程只完成离线验收。

车库实测、G26 十局记录和 G30 分发清单见[后续复验](../../../docs/ma9-garage-and-orders-20261212.md)。以下为 G26 之前的历史基线。

**截至 2026-12-12：主仓库已收拢至 `main`，精简基线包与擂台识图/配车策略核心模块已整理到位。**

下表汇总主线 `agent/ma9_agent/` 中的核心可复用能力边界：

| 模块能力 | 入口与调用方式 | 当前范围与边界 |
|---|---|---|
| 精简基线入口与构包 | `agent/ma9_baseline_main.py`、`tools/build_baseline_package.py` | 12 项任务 / 51 选项 / 31 注册动作 / 20 Pipeline，输出 `dist/MA9-baseline`，无个人账号与本机路径绑定 |
| 个人车库扫描与读取 | `user_garage_mfa.py`、`user_garage_processing.py`、`garage_profile.py load_user_garage_scan(path)` | 全库滑动采样、帧识别、去重导出与读取；不含详情星级/油量认证 |
| 擂台五图与对手布局解析 | `mea_map_layout.py parse_ma9_gauntlet_screen` / `extract_attack_snapshot` | 无状态 OCR 布局解析：支持资格赛/挑战页五图、对手成绩与槽位胜负状态 |
| 擂台排阵与 BO5 对阵策略 | `mea_strategy.py MEAStrategyPlanner`（`plan_lineup`、`plan_bo5_matchup`、`plan_td_auto_first`） | 354 车目录 + 83 赛道 × 2 赛区 × 4 档；支持星级折算、帕累托/排序互斥排阵、BO5 Maximin 求解（提前胜/残局/跳台弃图）及 TouchDrive 自动优先门限；离线单测完备，待接实机执行 |
| 当前赛区与五图只读 | `duel_home_zone.py read_stable_home_zone`、`duel_lineup_maps.py read_stable_lineup_maps` | 双帧稳定读取赛区与资格赛五图/展开槽 |
| 擂台单槽进入与车辆扫描 | `duel_slot_entry.py`、`duel_slot_selection.py`、`duel_vehicle_runtime.py` | 资格赛防守弱防配置已验证；进攻/按策略五槽自动选车与同槽返回闭环开发中 |
| 多人循环运行时 | `runtime_action.py`、`mp_runtime.py`、`mp_control.py`、`common_popups.py` | 九段位和跨页选车、最多缺 1 星、满改分至少 90%、段位复核、受限恢复、停止与消费保护。第三轮实测 5/5 闭环，含升段与延迟奖励。混合通行证页单独预演只点关闭。历史完整任务最长 5 局，逐段位与十局验收未完成。 |
| 多人观测与策略 | `mp_stats.py`、`track_recognizer.py`、`td_race_adapter.py` | 分会话闭环、蓝币余额快照、动作事件与 v2 磁带。详见[验收记录](../../../docs/mp-reliability-20261212.md)。 |
| 顶号恢复 | `account_conflict.py` | 识别异地登录提示并重进擂台 |
