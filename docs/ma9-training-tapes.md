# 多人本地训练磁带 v3

开启原有多人跑图磁带开关后，实跑默认额外保存纯文本训练数据，不上传。三种模式共用 `debug/training_tapes/batches-v3/`。单局日志中的 `local_training` 指向整批 ZIP 或给出跳过原因。用 `meta.tape_id` 关联原有跑图磁带，缺失时使用模式、会话和尝试序号。

## 读取训练集

在 Agent 的 Python 环境中使用以下代码。每局是 ZIP 内独立压缩的 UTF-8 JSON。稳定结构按列存储，动态数组和变长对象原样保留。读取器逐局还原，速度曲线由有效观测重建，不重复存储。

```python
from pathlib import Path
from ma9_agent.training_tape import read_batch

for path in Path("debug/training_tapes/batches-v3").glob("ma9-v3-*.zip"):
    for race in read_batch(path):
        if race["meta"]["complete"]:
            print(race["member"], len(race["ticks"]), race["metrics"]["splits"])
```

| 读取字段或附件 | 内容 |
| --- | --- |
| meta | 版本、模式、车型 ID、性能分、可确认星级及油量、赛道、策略摘要、赛前赛后评级及系列赛分、结算与质量标记。缺失字段保留 null。经典多人缺少 ID 时只接受目录唯一精确匹配。 |
| strategy | 当局送入驾驶器的策略快照。纯兜底时为 null。 |
| ticks | 每次正常驾驶决策一行，包含无操作帧。原始进度及置信度、融合进度、氮气、完美蓝喷区间、路线图标、小地图、动作来源及原因、漂移前后状态和累计触控计数。 |
| 开发者 .bin | 定长小块，来自原有 1280×720 画面，名次区域取红通道，其他取绿通道。只在 HUD 存在且读到进度数字时采样，最短间隔 250 毫秒。每 8 个采样保留一组图像供复核，sample 索引所有观测，能被 8 整除时对应图像序号 sample // 8。 |
| metrics | points 保留每次采样的 tick、ms、progress、kmh、position、game_ms。speed_curve 为 [游戏毫秒, km/h] 序列，splits 为 [起点百分比, 终点百分比, 耗时毫秒]。 |

用 `tick` 对齐原始循环序号，跳号可能表示加载或 HUD 缺失。`ms` 是以首个驾驶帧为零点的循环起始单调时间。采集、识别与决策、执行各自使用 `capture_us`、`decision_us`、`apply_us`，单位微秒。它们不等同于游戏内计时。动作是控制器意图，touches 是执行器累计计数，不能证明游戏已接受。图标及小地图取决于原驾驶设置，不为训练额外启用识别。

训练时优先过滤 `complete=true`，做成绩回归另需有效 `result.race_time`。按赛事、赛道、车型和策略版本分组，以整场为单位划分训练与验证集。当前帧的输入只使用动作前已经存在的观测。禁止把赛后成绩、本帧执行耗时、执行后计数或后续帧放进当前决策输入。数字通过赛后字形匹配估计，识别可能有误，缺失为 null。v1 未截取计时器，不能补算游戏时间。碰撞、腾空和其他车辆干扰没有可靠标签。

## 从完赛磁带导出路线码（v0.2.1）

在仓库根目录使用 Python 3.10 或以上版本。把 `batch.zip` 换成本地一份 v3 磁带路径，先查看可用局次，再指定同一批中的序号。序号按录制顺序从 1 开始，被跳过的局仍占用原序号。

```powershell
python tools/route_share.py extract --tape batch.zip --list
python tools/route_share.py extract --tape batch.zip --race 2 --out route.txt
python tools/route_share.py verify --code-file route.txt
```

选择列表中 `ok` 为真的记录。工具核对完赛状态、记录的动作与输入、赛道和策略指纹。中途接管、漏动作或记录不完整会给出跳过原因。导出使用本局保存的路线，不能从纯录像或缺少策略的手动操作反推跑法。战利品需要唯一匹配当前规则中的基础路线或车型变体，无法区分时请保留原磁带。

路线码只含赛道和跑法数据。工具不读取图片，不导出玩家资料、余额、设备路径或备注。已知岔路的动作编号会保留，本地自定义编号会重命名。提取的普通策略标为 `scouted`，单局完赛不计作实机认证。命令不会改动源文件、覆盖已有输出、安装路线或上传内容。分享时只复制 `route.txt` 里的路线码。

## 容量与性能

- 每局结束、原有进度保存后才识别数字和压缩。每次先写临时副本，再整批原子发布。不会等待攒满一批。每包最多 64 局，已有包达到 2 MiB 后下一局另开一包。进程抢占写锁失败时跳过本局。
- 新版图像和文本 ZIP 共用 128 MiB，按修改时间优先淘汰最早的整批。只清理专用目录中命名、归档标识和成员格式符合要求的新版包。旧版 ZIP、原有 JSONL、其他日志、临时副本和文件系统开销不计入。可用空间不足 2 GiB 时跳过写入和轮换。
- 默认不保存像素。开发者启动 Agent 前可在该进程环境设置 `MA9_TRAINING_IMAGES=1`，单独生成 images 批次。用同名 .bin 成员及 meta.hud_format 读取稀疏裁剪。关闭后不会继续向图像批次添加数据。
- 驾驶阶段只复用已有截图，最多 5000 行和 512 次像素采样，像素缓存上限约 17.3 MiB。Stop 放弃未发布记录。采样用完后继续记录驾驶行，行数截断计入 dropped。
- 每 10% 一段，游戏零时刻为起点。相邻有效进度间隔不超过 1500 毫秒且跨度不超过 5 个百分点时线性估计过线时刻，边界不全的段留空。重复、倒退或相对本机时间跳变过大的时钟读数置空。

## 离线体积验收

一局周末对决的 148 行真实数据重复回放 65 次，用模拟时钟和名次补足旧截图缺失的信息。生成 64 局和 1 局两包，共 865396 字节，平均 13.0 KiB。每局驾驶记录和策略逐项还原一致。此为单一场景的容量估算，长局或高频采样可超过 15 KiB，不为达标丢弃驾驶行。

## v3 revision 1 补充字段

保留 version=3 和旧的 tick、ms、progress 字段。新旧局可处于同一批，按单局 meta.revision 判断（缺失表示 0）。read_batch 为旧局补空 inputs，旧局缺失的可信度不可当作 0 或满分。

- meta.program.version 取安装目录 interface.json 或源码 assets/interface.json 的版本。driver_sha256_16 是模块加载时六个驾驶、采集、识别相关源码的组合摘要前 16 位，不是 Git 提交号。recognizer 为数字识别器版本。文件不可用时版本或摘要可能为空。
- meta.input_config 包含实际使用的触控路径（post、direct 或 touch_move）、漂移/氮气/选路接触点编号、720p 坐标、滑动时长（毫秒）、双击与断喷配置（微秒）。这里只标识 Agent 调用路径，未推断模拟器底层驱动。
- metrics.points 的 kmh_q、game_ms_q、position_q 为 0～100 的字形匹配质量分。单字取匹配误差和次优差距给出的较低分，多位取最弱字。识别失败、越界或计时被过滤时相应分数为空。它们尚未按实测正确率校准，不能当作概率。
- inputs 每条为 [tick, op, contact, submit_us, double_gap_us]。submit_us 由 perf_counter_ns 相对第一张判定进入驾驶的截图请求起点换算。直接滑动记一次 swipe，分步滑动记 down、move、up。双击同 tick 同 contact 第二次 click 给出两次提交的微秒差。中断释放可能没有同号驾驶行。计时只表示调用提交 API 前的时间，不证明设备收到、游戏生效或动作成功。时序最多 20000 条，溢出计入 inputs_dropped 并标记不完整。
- 触控事件和识别质量不增加截图或 OCR。148 行历史驾驶数据、模拟时钟和名次、模拟控制器每局 64 次提交，重复 4 次压缩共 56427 字节，约 13.8 KiB/局。非实机验收，仍需分后端验证体积和开销。
