# 游戏状态机：架构、验证与融合方案

基线 `52e04018`（`codex/r31-verified`），分支 `refactor/game-state-machine`。

这个分支新增了一套独立的状态机内核 `agent/ma9_agent/engine/`，用它跑通了经典多人和三类每日赛事（寻车、杯赛、狩猎）。现有生产入口（`main.py`、pipeline、`interface.json`）没有改动，内核通过单独的 Agent 启动。唯一改到的生产文件是 `global_garage_screen.py`，改动不影响输出。

**还没有在真实设备上跑过。** 下面的结论都来自离线验证，上机步骤见“融合方案”。

## 1. 现有架构的问题

多人主循环 `run_mp_repeatable_loop` 有 2193 行、423 个 `if`、32 个嵌套函数和 10 个 `nonlocal` 变量，状态分散在局部变量和一个 95 个键的 `row` 字典里。由此带来四个问题：

| 问题 | 表现 |
|---|---|
| 没有“发车事务” | 是否已经发车由多个局部标志推断。进程崩溃后这些标志丢失，只能靠画面猜。 |
| 守卫没有归属 | 每个流程各自检查消费词、稳态和弹窗，各有例外。改一处修一处，误拦截反复出现。 |
| 异常没有类型 | 95 种返回字符串，由调用方逐个解释。偶发故障和真正危险的情况常常走同一条“停止”路径。 |
| 图不可检查 | 能否绕回发车页、某个状态是否有出口，只有运行时才知道。 |

### 上一次状态机为什么停下来

`gauntlet_daily_fsm.py` 在 2026-12-12（`7c11aa4`）加入，九天后的变化如下：

| | 12-12 | 12-21 |
|---|---|---|
| 文件总行数 | 1697 | 3099 |
| 识别 `observe` | 409 | 480 |
| 决策 `decide` | 473 | 607 |
| 外层循环 | 172 行，26 个 `if` | 912 行，174 个 `if`，9 个闭包 |

识别和决策基本稳定，增长几乎都在外层循环。原因是它的“状态”只等于当前画面，没有为下面这些事情留位置：多帧确认、点击后的预期结果、发车回执、随时出现的弹窗、超时预算和失败类型。这些需求只能写进循环，于是又长成了一个命令式主循环。它的枚举和动作只属于巅峰赛，多人流程没法复用，所以一直没有迁移。

新内核先解决这些横向问题，流程只写自己特有的部分。

## 2. 参考项目

| 项目 | 采用的做法 | 没有采用的部分 |
|---|---|---|
| [MAA](https://github.com/MaaAssistantArknights/MaaAssistantArknights/blob/dev-v2/docs/zh-cn/protocol/task-schema.md) | 一张截图对一组有序候选；次数上限和超限去向写成数据 | 开始按钮没反应就再点一次 |
| [MaaFramework](https://github.com/MaaXYZ/MaaFramework/blob/main/docs/en_us/3.1-PipelineProtocol.md) / [M9A](https://github.com/MaaXYZ/M9A) | 中断处理完回到原节点，不重复原动作 | 用 pipeline JSON 表达事务状态 |
| [AzurLaneAutoScript](https://github.com/LmeSzinc/AzurLaneAutoScript) / [StarRailCopilot](https://github.com/LmeSzinc/StarRailCopilot) | 页面图加全局弹窗表；按异常类型决定恢复方式；等待过久或反复点同一个按钮就判定卡死 | 出击按钮循环点击直到画面变化 |

这些项目都允许重复点击“开始”，因为在它们的场景里多点一次通常没有代价。MA9 的约束是疑似发车绝不重发，所以“最多发一次车”必须自己设计，而且要能经受崩溃和重启。

## 3. 新架构

```
campaign   选任务、停放、跨天、重启客户端；进度落盘
   │
recovery   故障类型 → 恢复阶梯（滑动时间窗内的次数上限）
   │
chart      声明式状态图 + 唯一的循环 + 图检查
   │
gateway    唯一能点击的地方：动作类型 → 证据要求
   ├─ ledger     发车账本，先写盘后点击
   └─ evidence   一帧 → 一个页面 + 可用控件 + 风险等级
   │
host       接到桌面或安卓的 context，复用现有选车、驾驶和每日会话
```

依赖只向下。`ledger.py` 和 `recovery.py` 只用标准库；除 `host.py` 外，没有模块知道 MaaFramework 或安卓。整个目录兼容 Python 3.10，两端共用。

### 安全约束由谁保证

| 约束 | 保证方式 |
|---|---|
| 不消费 | 动作类型里没有“购买”，写不出这种动作。控件文字含数字、价格、票、油、广告等一律否决；购买页只接受关闭按钮。 |
| 疑似发车绝不重发 | 账本先落盘再点击，每个许可只能用一次。只要有一条记录没结清，就拿不到第二个许可，也没有“退回”接口。 |
| 多帧稳态 | 发车要求连续 3 帧一致、跨度 0.4 秒以上、风险为零，点击前再取一帧确认按钮没移动。其他动作至少 2 帧。图检查拒绝单帧状态。 |
| 弹窗后不重复输入 | 中断处理完回到原状态，由原状态重新看画面再决定。 |
| 蓝币只增不减 | 连续三次读数确认下降就停机，等人处理。 |

发车记录的阶段：

```
reserved → armed → pressed → accepted → entered → finished → settled
              └──────┴──────────┴→ rejected    读到服务器明确拒绝，不计次数
              └──────┴──────────┴──────────┴→ unresolved  结果不明，按已发车计
```

`accepted` 表示游戏已经进入匹配或加载页。到了这一步，即使之后崩溃，这次发车也是确定的。

### 状态图

```
经典多人  approach → lobby → choose → launch → matching → drive → settle
                                                  │         └────────┴→ reconcile
                                                  └→ refused / reconcile
每日赛事  ready → play → reconcile ⇄ collect
```

`reconcile`（对账）是新进程发现有未结清记录时的唯一入口。它只观察，不发出自己的点击。

`Chart.problems()` 在启动时检查整张图：未知出口、到不了的状态、没有上限的预算、单帧状态、发车之后能再次回到发车状态的路径、能发车的中断。有任何一项就拒绝运行。

### 故障怎么恢复

| 类型 | 顺序 |
|---|---|
| 识别不稳、走错页、卡住 | 重试 → 重启客户端 → 停放半小时以上 → 停到第二天 |
| 网络或匹配被拒 | 5 秒到 5 分钟递增重试 → 重启 → 停放 |
| 客户端崩溃 | 重启，6 小时最多 6 次 → 停放 → 停机 |
| 账号在别处登录 | 先等 1 小时 → 重启 → 每次等 3 小时 → 停到第二天 → 停机 |
| 出现消费对话框 | 不点击，重启客户端 → 停到第二天 → 停机 |
| 发车结果不明 | 该赛事停到第二天，其他任务继续 |
| 程序异常 | 重试 → 重启 → 停到第二天 → 停机 |
| 蓝币减少、账本写不进去 | 立即停机 |

次数按滑动时间窗计算，不按整次会话累计。所以运行一周里零星出现的故障不会耗尽额度，短时间内的连续故障仍会很快升级。

## 4. 车库识别

`global_garage_screen.py` 从 336 KB 减到 220 KB：

- 19 张参考图和来源信息移到 `garage_label_data.py`。放在 Python 模块里，是因为安卓包只带 `ma9_agent/*.py`，导入时也还不知道图片目录在哪，这样两端打包都不用改。
- 整标签匹配原来按等级写死规则，现在每辆车的规则（开头文字、允许误读几个字母、小字处理）都是数据行。新增一辆车用 `tools/garage_labels.py add`，不写代码。
- 两个品牌徽标的重复识别合并成一个函数。

Saleen、Praga、AMG、Halloween、DS、Arash、Countach、RTR、MKII 仍各有判定函数，因为它们的放行条件确实不同，而证明等价需要的真实截图不在仓库里。`tools/garage_labels.py compare` 可以在存有截图的机器上逐帧对比两个版本，之后可以逐辆改成数据行。

## 5. 验证结果

| 内容 | 结果 |
|---|---|
| 全量测试 | 3307 个。有 3 个失败，改动前同样失败，见下 |
| 新增测试 | 104 个，Python 3.12 下全部通过。安卓对应的 3.10（numpy 1.26.2）下跑了内核和车库的 102 个，也都通过 |
| 一周模拟 | 8 个随机种子 × 8 天，每次 842～1219 场，全部跑到结束，没有违反约束 |
| 真实截图回放 | 仓库里 30 张截图组成一整场：主页 → 发车 → 结算 → 通行证购买页（只按 X）→ 降段 → 大厅，每个按钮只按一次 |
| 安卓桥接 | 同一整场回放经 `AndroidContextBridge` 跑通：1920×1080 物理像素点击，账本写入私有数据目录 |
| 真实 MaaFramework + OCR 模型 | 用自定义控制器播放截图跑通一场，点击都落在正确按钮上 |
| 车库新旧对比 | 12000 张带随机损坏的合成卡片，每个输出字段都相同 |

模拟器同时注入 16 种故障，包括丢点击、弹窗、发车丢失、结果页丢失、客户端崩溃和卡死、账号冲突、误读、假消费词和进程被杀。它单独记录“服务器”上真实发生的比赛，再与账本对比，检查是否有重复发车、漏记或消费。去掉账本的历史加载后，检查能立刻报错，说明它确实有效。

改动前就失败的三个测试：

- `test_basic_cycle` 的回放用例缺少未提交的私有素材。
- `test_player_copy` 要求 `README.zh-CN.md` 里有一句文案，目前没有。
- `test_mode_options` 的门票用例在 Windows 上会因同一时刻创建同名目录而偶发失败（`ticket_workflows.py:63`）。

## 6. 融合方案

每一步都能单独停下或退回。前三步不影响现有用户。

| 步骤 | 做什么 | 通过标准 |
|---|---|---|
| 1 | 合入本分支。生产入口不变 | 现有测试通过；在存有截图的机器上运行 `garage_labels.py compare`，差异为 0 |
| 2 | 真机预演：`python tools/run_engine.py --address 127.0.0.1:16384 --daily loot cups hunt` | 每个任务停在发车前；`debug/engine/journal.jsonl` 里没有 `veto` 和 `relocated` |
| 3 | 真机短跑，加 `--live --hours 2` | 账本里的发车次数与游戏记录一致，没有 `unresolved` |
| 4 | 连续跑 24 小时，再跑一周 | 没有 `halted`；每个 `unresolved` 都能在日志里找到原因 |
| 5 | 在 `runtime_action.py` 的 `ma9_mp_loop_run` 里加开关，选择时调用 `host.run_campaign`。安卓传入自己的 context | 两端行为一致。桌面打包清单要包含 `engine` 子目录 |
| 6 | 默认启用后，删除 `run_mp_repeatable_loop` 和它专用的守卫 | 选车、策略和驾驶模块继续保留，内核仍在调用 |

内核和旧循环用同一把运行锁，不会同时操作一台设备。

### 不想整体合入时，可以单独取用

| 模块 | 依赖 | 对现有代码的用处 |
|---|---|---|
| `ledger.py` | 仅标准库 | 在旧循环点击“开始”前后各加一次调用，就能获得跨崩溃的“最多发一次” |
| `recovery.py` | 仅标准库 | 用滑动时间窗代替整次会话累计的失败次数 |
| `evidence.assess_risk` | `screen_risk`、`currency_guard` | 按页面自己的固定文字给风险分级，减少误拦截。例如降段页上误读出的 `€` 不再等同于购买 |
| `garage_labels.py` | 无 | 已在生产路径里使用 |

### 与主线并行修改的冲突点

- `global_garage_screen.py`：如果主线新增了内嵌图片，合并时用 `tools/garage_labels.py` 转成数据。
- `tools/check_vision_bundle.py`：现在会检查子目录里的模块。
- 其余都是新文件。内核会调用 `select_mp_car_smart`、`run_td_strategy_race`、`recognize_mp_track_before_race`、`Loot` 和 `DailyEvents`，主线修改它们的签名时会被 `test_engine_host.py` 发现。

## 7. 遗留风险

- 没有真机数据，两端都是。点击后的等待时间、动画长度和页面覆盖率都要在步骤 2、3 校准。
- 里程碑的“免费三选一”奖励页没有识别，会被当成卡住，处理方式是重启客户端。
- 试驾和周末赛的 `EventSession` 还没有接入。
- 每日赛事自己的页面不在页面目录里，仍由原会话识别。内核只接管发车、弹窗、结算和对账。
- 对决防守页会被识别为车辆详情页。内核只会给自己选好的车发车，所以不会在那里发车，但会多走一次返回。
- 发车结果不明时，这一次按已用计算，该赛事当天停止。这是有意偏保守，代价是该赛事当天剩余的时间不再运行。
- 本机 3.10 环境用的是 OpenCV 4.5.5，安卓用 4.5.1，后者没有 Python 3.10 的 Windows 安装包。
- 每日会话的失败原因是一句话，由 `host.classify` 按关键词归类。改这些文案时要一起检查。

## 8. 常用命令

```powershell
python -X utf8 -m unittest discover -s agent/tests -p "test_engine_*.py"
python agent/tests/engine_sim.py 101 8
python tools/garage_labels.py check
python tools/garage_labels.py compare --base 52e04018 --frames 截图目录 --ocr rows.json
python tools/run_engine.py --address 127.0.0.1:16384
```

状态文件都在 `debug/engine/`：`starts.jsonl` 是发车账本，不要手工删除；`board.json` 是任务进度；`journal.jsonl` 是日志，不含画面和账号信息。
