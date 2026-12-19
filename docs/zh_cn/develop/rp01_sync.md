# RP-01 国服车型与擂台参考同步

## 边界与消费者

只有 `tools/sync_mea_strategy.py` 负责整套内置数据。默认预检，标准输出为 JSON，失败返回非零。开发时指定 RacePick 工作区（含 repo、数据源两个子目录）。打包后仍由 MA9 读取包内数据。同步不更新已部署的包，不会连接账号或设备。

| 工具或文件 | 用途 |
|---|---|
| tools/duel_allocator_sync.py | 接受 repo 目录，维护网页分配器独立离线快照。它的激活、回滚和 crosswalk 不发布 MA9 的内置数据。 |
| tools/import_duel_selection_data.py | 接受 repo 目录，保留 build 接口。命令行只复算 v1 自动顺序并与全量转换交叉核对，不单独写入。 |
| tools/sync_mea_strategy.py | 读取国服 CSV、cars.json、gauntlet_data.json、现有四个输出和本地段位覆盖。只接受国服单车成绩。 |
| data/sources/国服_a9mmgj_top.csv、vehicle_catalog.json | 车库、多人性能上限、擂台强度和选车依赖的名称、稳定 ID、段位、星级及分数。vehicle_league_overrides.json 是只读输入。 |
| duel_mea_strategy.json v2 | runtime_action、MEAStrategyPlanner、擂台排阵及 BO5 推算。保留分区、四档、星级、OC、特殊跑法和地图说明。 |
| duel_auto_candidates.json v1 | duel_selection、duel_defense_setup、地图识别和离线预览按原顺序取自动候选。不能用此表单独预测胜负。 |

## 审核流程

在 MA9 根目录用 PowerShell 执行。以下第一段只在内存保存报告，未指定操作也默认预检。工作区不含 CSV 时默认报错。只有明确决定沿用 MA9 本地 CSV 才可指定 `--skip-csv-sync`，预检和应用两步需一致。

```powershell
$py = '.\.venv\Scripts\python.exe'
$src = 'E:\hzz\work\MutualExclusionAllocator'
$tool = 'tools/sync_mea_strategy.py'
$raw = & $py -X utf8 -B $tool --source-dir $src --dry-run
if ($LASTEXITCODE -ne 0) { throw ($raw -join [Environment]::NewLine) }
$report = ($raw -join [Environment]::NewLine) | ConvertFrom-Json -AsHashtable
$report.sources | ConvertTo-Json -Depth 8
$report.catalog | ConvertTo-Json -Depth 8
$report.strategy.excluded | Format-Table title,references,reason
$report.comparison | ConvertTo-Json -Depth 16
$reviewed = $report.approval_sha256
```

- inputs、before、after 分别为实际输入、本地原件、候选输出（含只读覆盖表）逐文件 SHA-256。tool 固定本次转换工具版本。approval_sha256 绑定以上摘要、服别和 CSV 选择。不要在应用前自动用新摘要替换已审核值。
- sources 最多回查各源文件最近 80 次提交，用文件内容核对 LF 与 CRLF 两种工作树字节。历史不可用时提交号为空，不能以仓库 HEAD 替代来源。CSV 按实际字节核对。未经上游确认，不能据此声称网站已发布。
- catalog 列出上游与本地目录两个层次的变化。strategy.references 按车型统计全档引用次数。只有 CSV 外、未配置分区且零引用的扩展车型可列入 excluded。禁止用其他服属性补齐。已配置分区、未知成绩引用、别名歧义、非规范引用、删除国服车型、稳定 ID 不一致、关键字段缺失、多车行、重复 JSON 键等均中止。失败报告给出首个阻断原因，修复后需重跑。
- 遇到 `catalog.upstream_removed`，工具用安装时的摘要定位旧版车型和成绩文件，重建两份策略并与现有内容核对。仅当撤回项原在排除表中、无分区、引用、别名、显式 ID 或星级规则，且与保留车型名称和 ID 无冲突，才记入 `catalog.withdrawn_exclusions`。发现撤回却缺少回放证据时中止。审核时逐项对照上游清单。
- comparison.details 按大地图、小地图、分区和档位匹配。相同 ID 先配对完全一致的记录，再按星级、OC 和跑法相近程度、时间及位置匹配剩余行。保留重复条目和 1 起算的原位置。同车有多个变体时逐项核实配对。reordered 只计算保留候选的相对顺序改变。条目计数与排序组数可重叠。raw_only_groups 是原始结构变化但转换语义一致的组，未取到原始历史时为 null。format_only 代表 JSON 内容一致但字节不同。自动档另由旧算法直接从原始输入复算，再逐组校验 v2 按 ID 保留首次出现后与 v1 完全相等。
- 输出保留原有换行风格，结构相同的 JSON 复用原字节。无论是否重写，段位覆盖文件都不属于输出。正式应用前应核实上游权威版本和本地预检结果，并避免同时构包或让其他程序读取、改写这四个文件。

## 正式应用与回退

**以下为收到上游回执、审核摘要且允许正式回写后的操作。已完成的批次勿重复应用旧摘要。** 预检与应用使用同一 PowerShell 会话。

```powershell
$applied = & $py -X utf8 -B $tool --source-dir $src --apply $reviewed
if ($LASTEXITCODE -ne 0) { throw ($applied -join [Environment]::NewLine) }
$receipt = ($applied -join [Environment]::NewLine) | ConvertFrom-Json
$receipt.id
```

应用会重新预检，在 `build/rp01-backups/<id>/` 保存并校验四份旧文件和只读覆盖表，manifest.json 保存输入、输出摘要、工具版本与差异。用排他创建的 pending 标记串行化写入，再复算摘要，在目标文件同目录暂存并逐个原子替换，最后核对整套 SHA-256。保留备份直到确定不再需要回退。不要把此目录当作旧构包清理。

正常回退必须核实当前整套摘要与当次应用结果一致。后续人工改动不会被覆盖。已关闭原会话时可从备份目录名取回 32 位 id，无需上游仓库。

```powershell
& $py -X utf8 -B $tool --rollback $receipt.id
```

普通写入失败会自动还原。四个独立文件不具备跨文件同时可见的原子性。断电、强杀或自动恢复再次失败时，先确认没有写入进程，检查 pending 对应的备份和 manifest，再执行下列恢复。仅接受各文件分别等于该次旧值或新值的状态，未知摘要、备份损坏时停止并保留现场。不要手动清空 pending。

```powershell
$pending = (Get-Content -LiteralPath build/rp01-backups/pending -Raw).Trim()
& $py -X utf8 -B $tool --recover $pending
```

## 离线验收

```powershell
$env:PYTHONPATH = 'agent;.;agent/tests;tools'
& $py -X utf8 -B -m unittest test_rp01_sync tools.test_duel_selection test_mea_strategy test_duel_selection test_duel_attack_lineup test_duel_attack_session test_duel_position test_duel_defense_setup test_duel_map_candidates
```

测试使用隔离样例执行实际写入和失败恢复。可将 MA9_STRATEGY_REF_REPO 指向已核对的本地 RacePick 参考副本，启用 Node 对照。各批次的差异与验收见 [2026-12-14 回执](rp01_20261214.md) 和 [2026-12-17 回执](rp01_20261217.md)。
