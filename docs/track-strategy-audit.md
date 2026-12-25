# MA9 高优赛道策略实况盘点与真机升级路线图

> **盘点口径**：基于基线提交 `1ec6840` 纯离线只读扫描 `data/generated/all_261_strategies_v2.json`、`gauntlet_strategies_v2.json`、`multiplayer_strategies_v2.json`、`data/sources/daily_loot_rules.json`、`data/sources/mp_track_alias_evidence.json`、`data/validation/apk_map_info_alignment_v1.json` 及仓库离线回放测试（`agent/tests/test_daily_loot.py`、`test_td_himalaya.py`、`test_race_strategy_v2.py`）。本文不修改任何策略状态，严禁无实机证据离线升态。

---

## 一、全库状态对账（历史 `234 / 27` → 现状 `212 / 49`）

| 策略池 | 总赛道数 | `verified_live` | `scouted` | 说明 |
| --- | ---: | ---: | ---: | --- |
| **总库**（`all_261_strategies_v2.json`） | **261** | **49**（18.8%） | **212**（81.2%） | 与分库 `83 + 178` 逐项 0 差异 |
| 擂台分库（`gauntlet_strategies_v2.json`） | 83 | 49（59.0%） | 34（41.0%） | 49 条中 28 条含实机 `benchmarks`，21 条由胜场回执固化 |
| 多人分库（`multiplayer_strategies_v2.json`） | 178 | 0（0.0%） | 178（100.0%） | 全部具备闭环动作表与中文名/中文别名（0 缺失） |

- **为何不是旧口径 `234 scouted / 27 verified_live`**：提交 `b831710`（2026-12-25，`feat(strategy): 固化 22 条实机获胜认证路线并补充旧译名选路离线校验`）已将 22 条经过擂台实机对抗获胜的路线由 `scouted` 正式升级为 `verified_live`，使全库由 `234 / 27` 推进至 **`212 scouted / 49 verified_live`**（新固化 22 条涵盖：破冰船、漂移回响、疾速冲锋、岩石地带、碎石山路、公园竞速、富豪之旅、睦邻友好、飞向未来、城市绿洲、集装箱风暴、飞越城市、胜地冲刺、弯道终点、极速前进、山崩、地铁冲刺、河畔漂移、铁塔飞跃、前往码头、水上狂飙、幽灵船）。
- **数据卫生顺带发现**：261 条中仅 `海港博物馆 / SAN DIEGO HARBOR RUN`（多人库 `scouted`）缺少 `event_id` 字段（其余 260 条均完整），后续可结合加载页 OCR 补齐。

---

## 二、每日车辆战利品 7 天赛道实况与缺口（P0 最高优先）

每日车辆战利品直接决定零票日常金币产出，运行门禁要求策略为 `verified_live` 才会执行专属动作；否则将退化为通用驾驶。

| 星期 | 城市 / 赛道 | `event_id` | 长度 / 分段 | Strategy v2 状态与动作 | S/A 实测基准 | 战利品专用 KTM 路线（`daily_loot_rules.json`） | 当前实车默认行为 | 优先等级 |
| --- | --- | ---: | --- | --- | --- | --- | --- | --- |
| 周一 | 大桥海湾 / 喧闹铁路 | 2 | 1171.8m / 30s | `verified_live`（6 步） | 9x8 20.533s、Nevera 21.316s | **已固化** `daily_ktm_rail_v1`（14 步） | 专用 KTM 复跑（实测 23.0s 档） | 已闭环 |
| 周二 | 神山垭口 / 信仰之跃 | 45 | 1283.9m / 30s | `verified_live`（9 步，特殊） | 肥龙 20.433s、FP1 20.581s | **已固化** `daily_ktm_leap_v1`（13 步）+ `ktm_1738` 变体 | 专用 KTM/D 车复跑（实测 23.1s 档） | 已闭环 |
| 周三 | 明珠港口 / 东方巴黎 | 50 | 1824.6m / 30s | `verified_live`（8 步） | Nevera 29.700s、21C 31.101s | **已固化** `daily_ktm_paris_v1`（34 步，独立漂移） | 专用 KTM 复跑（实测 33.8s 档） | 已闭环 |
| 周四 | 古老斗技场 / 跌宕之路 | 58 | 1231.1m / 30s | `verified_live`（7 步） | Nevera 21.000s、9x8 22.850s | 未录入（`None`） | 走正式 Strategy v2（不退化） | **P0.5**（可选补 KTM 手操） |
| 周五 | 沙漠迷雾 / 国王的复兴 | 61 | 1770.5m / 30s | `verified_live`（10 步） | Nevera 26.193s | 未录入（`None`） | 走正式 Strategy v2（不退化） | **P0.5**（可选补 KTM 手操） |
| **周六** | **高地穿梭 / 高原峡谷** | **23** | **1509.1m / 30s** | **`scouted`（13 步）** | **无（0 条）** | **未录入（`None`）** | **退化为通用驾驶（唯一断档！）** | **P0（首位必升）** |
| 周日 | 西部牧场 / 铁道迷 | 8 | 1650.3m / 30s | `verified_live`（10 步，特殊） | 肥龙 25.050s、速尾 25.094s | 未录入（`None`） | 走正式 Strategy v2（不退化） | **P0.5**（可选补 KTM 手操） |

### P0 关键缺口拆解：周六 `高地穿梭 / 高原峡谷`（`event_id=23`）

- **现状**：7 天轮换中**唯一仍为 `scouted`** 的赛道（`agent/tests/test_daily_loot.py` 亦将其锁定为当前未认证样例）。
- **已有动作基础**：已由 `ma9_reference:rockyvalley` 翻译升级为 **13 步 Strategy v2 闭环动作**（起步橙喷 + 5 次选路滑动 `p2/p21/p25/p37/p48` + 3 次控漂 `p13..18/p44..46/p72..74` + 4 次氮气，已剥离地面 360°）。
- **离线对照情况**：在 `data/validation/apk_map_info_alignment_v1.json` 中映射至旧译名「苏格兰岩石山谷」，外部 LR 检验 `LR=5/1, agree=1, opp=0`（0 反向冲突）。
- **真机升级动作**：
  1. 在周六战利品或擂台实机验证这 13 步动作（重点核对 `p21` 左滑接 `p25` 右滑的双连切路窗口以及 `p44` 控漂后 `p48` 左滑衔接）；
  2. 录得 `v3` 完整磁带（`complete=true`、0 漏动作、0 接管）且成绩达标后升级 `status="verified_live"` 并写入 `benchmarks`；
  3. 若同时录制满星 KTM 1738 手操示范，可将 `routes["23"]` 直接加入 `data/sources/daily_loot_rules.json`，通过 `.ma9p` 规则包热更新下发（无需重编 APK）。

---

## 三、擂台剩余 34 条 `scouted` 赛道分层升级清单

擂台库剩余 34 条 `scouted` 赛道可分为 **23 条 B 站自动操作视频逐帧精勘**（全部带 `BV1` 视频溯源与 `ref_sheets` 帧图，动作质量显著高于翻译路线）和 **11 条 `ma9_reference` 翻译升级**。按「实机验证成本低、动作/回放基础强、外部 LR 无分歧」排定 3 档升级顺序：

### T1 级：最高投资回报（18 条，视频逐帧精勘 + 无特殊跳图 + 0 LR 反向冲突）

建议真机优先按以下顺序逐条认证（前 10 条均为 **30s 短图**，单局试错耗时最短）：

| 建议序 | 城市 / 赛道（英文名） | `event_id` | 分段 / 长度 | 动作构成 | 外部 LR 对照与专项基础 |
| ---: | --- | ---: | --- | --- | --- |
| 1 | **旷野飙车 / 山野小路**（VERSATILE TRAIL） | 660 | 60s / 2218m | 9 步（2 滑 / 2 漂） | **入选 `v3_tape_p1_clean_candidates`**；REA1XD FP1 32.3s 视频精勘，`opp=0` |
| 2 | **极昼之地 / 未来融合**（FUTURE FUSION） | 744 | 30s / 1253m | 7 步（**0 滑** / 2 漂） | 单通道隧道图无分岔图标，结构最简，极易 1 局通过验证 |
| 3 | **花都疾驰 / 艺术之旅**（NOTRE DAME） | 608 | 30s / 1443m | 8 步（3 滑 / 2 漂） | **已有专项离线测试**（`docs/ma9-route-review-20261213.md` 4 槽外圈检测 `barrel2_lane_left_tight`） |
| 4 | **凌空之巅 / 钢铁坠落**（IRONCLAD DESCENT） | 1855 | 30s / 1105m | 7 步（3 滑 / 0 漂） | 全库最短 30s 图之一，REA1XD 9x8 17.896s 精勘，无复杂漂移 |
| 5 | **樱花港 / 明治冲击**（MEIJI RUSH） | 297 | 30s / 1545m | 8 步（4 滑 / 3 漂） | REA1XD 9x8 24.5s 精勘，`LR=4/2, agree=1, opp=0` |
| 6 | **旷野飙车 / 河岸狂飙**（RIVERINE LAUNCH） | 662 | 30s / 1709m | 9 步（3 滑 / 2 漂） | dlf Devel 24.676s 精勘，`LR=3/1, agree=1, opp=0` |
| 7 | **旷野飙车 / 世外萄园**（VINEYARD VOYAGE） | 663 | 30s / 1506m | 9 步（3 滑 / 1 漂） | REA1XD FP1 22.736s 精勘，`LR=3/1, opp=0` |
| 8 | **狂野赛车场 / 直道冲刺**（STRAIGHT SPRINT） | 431 | 30s / 1803m | 12 步（4 滑 / 3 漂） | Neophyte 9x8 26.597s 精勘，动作与氮气节奏完整 |
| 9 | **狮城 / 天旋地转**（WATERSLIDE WHIRL） | 1785 | 30s / 1442m | 8 步（4 滑 / 2 漂） | dlf Devel 21.8s 精勘，动作紧凑 |
| 10 | **狮城 / 狮城竞速**（URBAN RUSH） | 1784 | 30s / 1779m | 13 步（5 滑 / 4 漂） | REA1XD FP1 26.785s 精勘（附中文字幕逐段提示） |
| 11 | **雄鹰之城 / 拉博卡**（LA BOCA） | 450 | 30s / 1834m | 8 步（2 滑 / 4 漂） | REA1XD 9x8 27.9s 精勘；注意：p3-4 中路氮气瓶未脚本化，需实机核对默认走线 |
| 12 | **樱花港 / 急速之争**（RAT RACE） | 295 | 60s / 2572m | 16 步（6 滑 / 3 漂） | `LR=6/4, agree=4, opp=0`；注意：视频源为 D 车 Mach-E 1400，S 车实机需复核触发提前量 |
| 13 | **热带天堂 / 酒店大道**（HOTEL ROAD） | 237 | 60s / 2115m | 13 步（5 滑 / 2 漂） | `LR=5/2, agree=2, opp=0`；多份高分视频（REA/dlf/Neophyte）交叉印证 |
| 14 | **雄鹰之城 / 穿越城市**（CROSSTOWN） | 449 | 60s / 2443m | 15 步（5 滑 / 5 漂） | `LR=5/2, agree=1, opp=0`；REA1XD FFZERO1 34.458s 0.25s 精勘 |
| 15 | **冰火岛 / 地心之外**（OUT OF THE CENTER） | 530 | 60s / 2595m | 13 步（4 滑 / 0 漂） | `LR=4/1, agree=1, opp=0`；REA1XD Tuatara 35.1s 精勘，无复杂漂移 |
| 16 | **狮城 / 海岸飞驰**（BEACHSIDE BLITZ） | 1783 | 60s / 3004m | 15 步（6 滑 / 5 漂） | `LR=6/1, agree=1, opp=0`；REA1XD F5 39.609s 精勘，高稳定性推荐 |
| 17 | **狮城 / 乐园追逐**（FUNFAIR FRENZY） | 1782 | 长图 / 2425m | 10 步（5 滑 / 3 漂） | `LR=5/1, agree=1, opp=0`；REA1XD F5 34.593s 精勘 |
| 18 | **海港博物馆 / 赛博幻影**（NEON MIRAGE） | 1952 | 60s / 4227m | 10 步（4 滑 / 1 漂） | REA1XD F5 33.145s 精勘（含 p42-50 传送门区间） |

### T2 级：视频精勘但存在 LR 分歧或特殊路线机制（5 条）

需要实机回放并重点核验滚筒/挂桥/跳图稳定性：

| 城市 / 赛道 | `event_id` | 分段 / 动作 | 风险点 / 核验重点 |
| --- | ---: | --- | --- |
| **旷野飙车 / 河滨城堡** | 661 | 60s / 11 步 | **入选 `v3_tape_p1_clean_candidates`**，但外部对照 `opp=1`，需实机录像裁决分歧滑向 |
| **摩登城市 / 飞艇竞速** | 341 | 60s / 8 步 | 外部对照 `LR=3/3, agree=1, opp=1`，需复核单处反向选路 |
| **樱花港 / 樱花城堡** | 296 | 60s / 12 步 | `has_special_route=true`（**挂桥**），但外部 LR 高度一致（`agree=6, opp=0`），优先度高于普通跳图 |
| **狂野赛车场 / 侧面视角** | 428 | 60s / 15 步 | `has_special_route=true`（**跳图**），`agree=3, opp=0` |
| **海港博物馆 / 海洋爆冲** | 1953 | 60s / 8 步 | `has_special_route=true`（**跳图跑法**），无外部 LR 对照 |

### T3 级：`ma9_reference` 翻译升级的其余 10 条擂台图（不含已提级 P0 的 `#23 高原峡谷`）

- **较易验证（零反向冲突，推荐按 LR 一致度先试前 3 条）**：
  - `古老斗技场 / 旧时风情`（`#56`，60s，10 步，`LR=3/4, agree=4, opp=0`）
  - `大桥海湾 / 水滨`（`#67`，60s，14 步，`LR=5/3, agree=3, opp=0`）
  - `大桥海湾 / 隧道`（`#20`，30s，14 步，`LR=5/1, opp=0`）
  - `极昼之地 / 凌云狂飙`（`#742`，60s，16 步）、`极昼之地 / 变幻之风`（`#743`，60s，15 步）、`凌空之巅 / 速度螺旋`（`#1854`，60s，21 步）
- **特殊跳图或超长分歧图（靠后处理）**：
  - `冰火岛 / 穿越地心`（`#528`，60s，18 步，跳图，`agree=3, opp=0`）、`冰火岛 / 地心探险`（`#527`，60s，17 步，跳图）
  - `季风秘境 / 瀑布飞驰`（`#2047`，4153m，34 步，`opp=2`）、`季风秘境 / 疾风原野`（`#2051`，5513m，28 步，`opp=1`）

---

## 四、多人 178 条 `scouted` 赛道实况与首批升级候选

### 1. 整体基础盘点

- **动作与命名完整度**：178/178 均已具备 Strategy v2 闭环动作表（19–55 步）与中文识别映射（0 条缺失）：
  - **53 条已核验中文主名**（`40 cn_jbabel_verified + 13 cn_620l_verified`）；
  - **125 条英文主名但 100% 挂载中文别名**（`data/sources/mp_track_alias_evidence.json` 已提供 108 条同 `event_id` 路线证据 + 13 条人工覆写）。
- **外部 LR 离线一致性分布**（`apk_map_info_alignment_v1.json`）：
  - **97 条零反向冲突（`opp=0`）**（其中 34 条为中文主名 + `opp=0`）；
  - **66 条存在 LR 反向分歧（`opp>=1`）**，需实机录像逐项裁决；
  - **15 条暂无外部对照记录**。

### 2. 多人库最值得优先升级的 3 批候选

1. **第一批：`apk_map_info_alignment_v1.json` 筛选出的 6 条零冲突 `v3_tape_p1_clean_candidates`**（已有历史 v3 磁带干净样本，直接优先验证）：
   - `樱花港 / NANIWA TOUR`（别名：工业之旅，`#2232`，23 步，`LR=10/9, agree=8, opp=0`）
   - `明珠港口 / 申城`（`#2033`，23 步，`LR=9/4, agree=4, opp=0`）
   - `狂野赛车场 / AUCKLAND TRACK`（别名：狂野赛道，`#420`，24 步，`LR=6/2, agree=2, opp=0`）
   - `神山垭口 / 山巅`（`#54`，24 步，`LR=7/2, agree=2, opp=0`）
   - `极昼之地 / SPARKLING RUSH`（别名：闪耀冲刺，`#791`，24 步，`opp=0`）
   - `极昼之地 / PATHWAY TO PROGRESS`（别名：进化之路，`#737`，26 步，`opp=0`）
   - *(注：同清单中另 4 条 MP 候选 `TEA RUSH #2045`、`FOOTBALL & POLITICS #2174`、`CARRIER BREAK #2030`、`NEW CITY #443` 存在 1–2 处 LR 反向分歧，实机验证时需先核验对应分岔。)*

2. **第二批：已有专项代码护栏与离线单测覆盖的神山垭口 4 条长图**：
   - `神山垭口 / 悬崖峭壁`（`#372`，33 步）、`冰雪大地`（`#117`，32 步）、`洞穴热浪`（`#228`，20 步，`opp=0`）：已在 `agent/tests/test_td_himalaya.py` 与 [ma9-himalaya-fork-20261213.md](ma9-himalaya-fork-20261213.md) 完成目标左岔闭环回归；
   - `神山垭口 / 坠落`（`#1887`，29 步）：已在 `data/sources/multiplayer_tracks.json` 固化加载图模板与进度 ROI。

3. **第三批：高频中文主名 + 外部 LR 高一致（`opp=0`）典型赛道**：
   - `古老斗技场 / 世界大都会`（`#31`，`agree=11/12`）、`神山垭口 / 冰封路径`（`#26`，`agree=8/8`）、`沙漠迷雾 / 古老奇观`（`#35`，`agree=8/8`）、`大桥海湾 / 旧金山街道`（`#4`，`agree=7/7`）、`西部牧场 / 峡谷飞驰`（`#12`，`agree=7/8`）、`沙漠迷雾 / 法老游戏`（`#53`，`agree=14/14`）、`明珠港口 / 购物狂欢`（`#70`，`agree=10/10`）、`热带天堂 / 桥墩压力`（`#232`，`agree=7/7`）。

---

## 五、真机升级验收门槛与热更新发版衔接

每条 `scouted` 赛道升级为 `verified_live` 前，必须满足以下硬性标准（严禁跳过实机直接改状态）：

1. **实机闭环证据**：保留本机 `v3` 训练磁带（`meta.complete == true`、`fired_actions > 0`、`missed_actions == 0`、`fallback_takeover_triggered == false`）或擂台单场获胜回执（`config/gauntlet-route-wins/<sha256>.json`）。
2. **双库同步校验**：若赛道属于擂台 83 图，需同时更新 `data/generated/gauntlet_strategies_v2.json` 与 `data/generated/all_261_strategies_v2.json`，刷新 `status_counts`，并运行 `agent/tests/test_race_strategy_v2.py` 确保零偏差。
3. **一键打包热更**：策略升级合入后，按 [rule-pack-release.md](rule-pack-release.md) 执行 `tools/build_rule_pack.py build` + `diff` + `verify` 生成 `.ma9p` 与 `latest.json` 发布到 GitHub Release，老版本安卓/桌面用户无需重装安装包即可生效。
