# 分发与运行选项

## 双端三项轮转

桌面 MFA 和安卓宿主共用 [BasicCycle](../agent/ma9_agent/basic_cycle.py) 和 [选车、结算与视觉守卫](../agent/ma9_agent/)。先用[普通预演](../android/README.md#基础循环)确认规划和余额，再跑限局实车。MuMu 使用安装目录下的 `nx_main\adb.exe`，将 `MA9_MUMU_ROOT` 设为该安装目录，确认已启用原生截图。安卓覆盖安装后需从宿主首页重新启动录屏并按系统提示授权。

- 构建两个包后，用 [check_vision_bundle.py](../tools/check_vision_bundle.py) 的 `--pair --portable <桌面包> --report <新报告> <APK>` 核验成品与源码。使用 `--cycle-cases <本地清单>` 可同时比较两套 OCR 的识别结果。任一端重新构建后都要重新核验成品。
- 桌面正式轮转的会话保存在包内 `debug/basic_cycle/<会话号>`。要在途收尾，在正在运行的该会话目录中新建空文件 `FINISH`。MFA 停止操作会触发急停。安卓悬浮窗提供对应按钮。
- 用 [桌面源码入口](../tools/run_basic_cycle.py) 的 `--skip-mp` 手动排除项目时，预演和实车均跳过该项。即使跑满两小时也不会生成 `two_hours_ok.json`。正常轮转中经实机确认的满分跳过仍可参与两小时验收。限局测试、在途收尾和急停均不会解锁整夜模式。
- 从安卓宿主只读复制 `files/ma9_data/debug/` 中的轮转、宿主回执和对应业务会话，保留相对目录。用 [audit_basic_cycle.py](../tools/audit_basic_cycle.py) 的 `<会话目录> --reports <回执目录> --debug-root <debug目录> --require-complete` 检查已完成的会话。回执目录在桌面为 `desktop_runs`，安卓为 `android_runs`。急停审计去掉 `--require-complete` 并核对未结算标志。

### 同一批画面在两端回放

[replay_cycle_vision.py](../tools/replay_cycle_vision.py) 在本地读取原图，分别调用桌面和安卓 OCR。只有两次业务判断都等于清单里的预期值才通过。清单使用仓库内相对路径和原图的 `sha256`，截图保留在本地调试目录。

| 清单中的 `kind` | 要验证的内容 | `expected` 示例 |
| --- | --- | --- |
| `classic_miniature` | 用 `vehicle` 和 `rating` 指定选车卡。核对详情页大字、卡片小字及当前分和满改分 | 完整车名或 `false` |
| `promo_loot` | 核对充值活动旁独立的零票卡、背包余票和钱包 | 卡片中心 `[390,634]` 或 `[]` |
| `loot_detail` | 用 `car` 和选车前的 `wallet` 复核两张不同的详情原图，第二张放入 `more`。两帧都必须已开启 TouchDrive，回放不会操作开关 | `["KTM X BOW GTX",1738,8,8]` 或 `[]` |
| `loot_trade` | 逐张核对图纸下的红币金额。翻牌未结束时只可等待，实机仍需连续两帧确认才可继续 | `["20","20"]`、`"wait"` 或 `[]` |
| `account_conflict` | 在两张不同原图上核对异地登录标题、正文和稳定的关闭按钮。只验证一组观测，实机等待前后各需一组 | 关闭点 `[1082,287]` 或 `[]` |
| `match_rejection` | 匹配阶段的“未找到对手”。首图只定位提示，`more` 需另给三张原图复核文案和关闭按钮。用 `add_prompt=true` 验证末帧出现购买确认时会否决 | 关闭点 `[1082,247]` 或 `[]` |
| `classic_currencies` | 赛后同屏的金币与两张蓝币卡，核对三个图标、金额和继续按钮 | `[88888,88,28]` 或 `[]` |
| `classic_parts` | 赛后进口零件的稀有度、数量和属性原文，保留第一张卡的裁切文字 | `["parts:控性x1,氮气推进x1,最大速度x1"]` 或 `[]` |
| `diamond_cards` | 钻石晋级的红币与图纸混排。仅在已确认第一页后设置 `after_first=true` | `[1]`、`[2]` 或 `[]` |

后三种奖励页在首图之外，用 `more` 按采集顺序给出两到三张后续原图。每张都要有独立的路径和哈希。遇到货币符号争议时丢弃首帧，要求另外三帧通过复核。在零票卡和奖励页用 `add_prompt=true` 添加低置信度的“确认购买”反例，预期值为 `[]`。回放不连接设备，不能据此判定真实发车或到账。

### 导出一次安卓轮转

[pull_android_cycle.py](../tools/pull_android_cycle.py) 只读取调试宿主中已结束的轮转。它按业务会话号关联回执，实车时再复制对应的逐局记录。导出目录必须是新目录，内含文件哈希清单。设备上的配置、授权记录、截图和日志均保持原状。

在仓库根目录的 PowerShell 中，把 `$serial` 和 `$session` 换成实际值。首次导出前可用第一条 ADB 命令查询会话号。

```powershell
$adb = 'E:\Software\AndroidBuild\sdk\platform-tools\adb.exe'
$serial = '<设备序列号>'
& $adb -s $serial exec-out run-as com.ma9.host.debug ls files/ma9_data/debug/basic_cycle
if ($LASTEXITCODE -ne 0) { throw '未能读取调试宿主' }
$session = '<会话号>'
$out = "debug\review\android-$session"
.\.venv\Scripts\python.exe -X utf8 -B tools\pull_android_cycle.py --adb $adb --serial $serial --output $out $session
if ($LASTEXITCODE -ne 0) { throw '导出未完成' }
.\.venv\Scripts\python.exe -X utf8 -B tools\audit_basic_cycle.py "$out\basic_cycle\$session" --reports "$out\android_runs" --debug-root $out --require-complete
if ($LASTEXITCODE -ne 0) { throw '请检查审计错误和未结算标志' }
```

只有 `verified=true` 表示已完成的会话通过验收。中止的记录也可能满足 `consistent=true`，这时仍要先核对在途状态及余额，禁止对疑似已发车的局重发。

## 单文件归档

在项目根目录用 `.\.venv\Scripts\python.exe -X utf8 tools/build_baseline_package.py --pack`。保留 MFAAvalonia 需要的目录，并额外输出同名 `.ma9p`。构建器默认不生成该归档。已存在的输出请先备份或使用不同的 `--output`，避免强制重建时丢失个人配置。

MA9P v1 使用小端 32 字节头、每项 40 字节的有序索引和内容区。头包含 MA9P、版本、标志、条目数、表 CRC32 和 16 字节保留区。路径使用 UTF-8 和正斜杠，SHA-256 的前 4 字节按小端转成整数，零值改为 1。哈希 0 的元数据位于首条，包含版本、框架、时间、条目数、DLL 和 OCR 摘要以及依次对应的相对路径。哈希冲突按索引顺序比较完整路径。

条目存放路径哈希、文件类型、内容区相对偏移、存储长度及原始数据 SHA-256 的前 16 字节。标志位 0 开启时每个文件独立 gzip，元数据始终明文。默认不压缩，便于直接随机访问。使用 `agent/ma9_agent/ma9_pack.py` 的 read_meta、list_entries、read_entry 和 verify_pack。CRC 和摘要检查用于发现损坏，不能替代可信来源和签名。当前启动程序仍使用普通目录，归档不能直接作为可执行文件启动。

## 本地日志与状态

- `debug/ma9-events.log` 按文件 2 MiB 轮转，保留 3 个备份。事件码见 ma9_log.py。MPR-001 为会话检查点，MPR-002 为恢复，RCR-001 为局内退出，PUP-001 为弹窗，CGD-001 为消费保护。
- `config/status_server.json` 默认关闭。设置 `{"enabled":true,"port":18391}` 后重启 Agent，在本机打开 http://127.0.0.1:18391/ 。仅 GET，提供 /status 和 /stats。展示最近检查点，不是每帧更新。新会话开始前可能显示上一场快照。拒绝非回环地址，不开放公网或局域网。无外部脚本和 CDN。

## 远端配置

`config/remote_config.json` 默认 `{"enabled": false, "url": ""}`。仅显式开启才在任务开始时请求 HTTPS，拒绝重定向，不发送用户配置。使用 ETag，TTL 默认 3600 秒，缓存独立写入 `config/remote_patch.json`。网络错误、无效 JSON 或超时均回落本地设置。可在 agent 目录运行 `python -X utf8 -m ma9_agent.remote_config --root <包目录> --dry-run`，只打印过滤后的候选值，不写缓存。

允许 race.timeout_sec、race.max_retry、popup.dismiss_attempts 作为缺省值，任务中已有的参数优先。selection.strategy_weight 只保留为配置实验字段，不影响现有选车排序。其他字段丢弃，不允许下发可执行逻辑、自动开赛、付费开关、上传目标或准入门槛。

## 原生车库插件

当前 Windows x64 插件支持原生 1600×900 和 1920×1080，处理帧必须为 1280×720，控制器使用 MuMu EmulatorExtras。新构建输入为 `deps/runtime-bundle/native-cohort/host_witness_1600.dll`，与旧 DLL 并存。构建时按固定 SHA-256 验证，分发目录仍叫 host_witness.dll。原生测试用 tools/build_host_witness.ps1，加 -MaaPluginInclude 指向 deps/share 并指定 -RunTests。MSVC 重编译的二进制哈希可能改变，需在回归和导出检查后同步更新构建器和读取器的摘要。依赖包在 Git 忽略区，单独检出源码不包含本机二进制输入。
