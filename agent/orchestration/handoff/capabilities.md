# MA9 能力与验证范围

**截至 2026-12-09：主仓库已收拢至 `main`，精简基线包与擂台识图/配车策略核心模块已整理到位。**

下表汇总主线 `agent/ma9_agent/` 中的核心可复用能力边界：

| 模块能力 | 入口与调用方式 | 当前范围与边界 |
|---|---|---|
| 精简基线入口与构包 | `agent/ma9_baseline_main.py`、`tools/build_baseline_package.py` | 11 项任务 / 24 选项 / 22 动作 / 18 Pipeline，输出 `dist/MA9-baseline`，无个人账号与本机路径绑定 |
| 个人车库扫描与读取 | `user_garage_mfa.py`、`user_garage_processing.py`、`garage_profile.py load_user_garage_scan(path)` | 全库滑动采样、帧识别、去重导出与读取；不含详情星级/油量认证 |
| 擂台五图与对手布局解析 | `mea_map_layout.py parse_ma9_gauntlet_screen` / `extract_attack_snapshot` | 无状态 OCR 布局解析：支持资格赛/挑战页五图、对手成绩与槽位胜负状态 |
| 擂台排阵与 BO5 对阵策略 | `mea_strategy.py MEAStrategyPlanner`（`plan_lineup`、`plan_bo5_matchup`、`plan_td_auto_first`） | 354 车目录 + 83 赛道 × 2 赛区 × 4 档；支持星级折算、帕累托/排序互斥排阵、BO5 Maximin 求解（提前胜/残局/跳台弃图）及 TouchDrive 自动优先门限；离线单测完备，待接实机执行 |
| 当前赛区与五图只读 | `duel_home_zone.py read_stable_home_zone`、`duel_lineup_maps.py read_stable_lineup_maps` | 双帧稳定读取赛区与资格赛五图/展开槽 |
| 擂台单槽进入与车辆扫描 | `duel_slot_entry.py`、`duel_slot_selection.py`、`duel_vehicle_runtime.py` | 资格赛防守弱防配置已验证；进攻/按策略五槽自动选车与同槽返回闭环开发中 |
| 多人循环运行时 | `runtime_action.py`、`selection_runtime.py`、`selection_strategy.py` | 白银/黄金/白金动态段位识别、仅拥有筛选、防误点图纸页与倒序兜底；维护状态 |
| 顶号恢复 | `account_conflict.py` | 识别异地登录提示并重进擂台 |
