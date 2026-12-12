# MA9 阶段冻结与续跑

> 后续验收已推进至 G30。先读[车库、车单和实机复验](ma9-garage-and-orders-20261212.md)。下文保留原交接时点的运行状态与历史包信息。

2026-12-12 JST。实机暂停于经典多人介绍页，最后一次任务 vision_21 结束。源码基线为 acfab6fb1040c7f765d14b5b5e5cc459dae83ba3，之后的冻结提交只更新交接和说明。先检查 git status、HEAD、origin/main 与设备前台，不把旧截图当成当前状态。

## 可直接复制给新模型

你接手 Windows 的 MA9 国服自动化助手。主仓库 使用当前 MA9 工作区，main，origin 为 https://github.com/Testiphi/MA9.git 。PowerShell 5.1，不使用 &&。Python 用 .\.venv\Scripts\python.exe -X utf8。先阅读 docs/ma9-stage-handoff-20261212.md、docs/mp-reliability-20261212.md、docs/mp-data-and-garage-20261212.md、docs/ma9-packaging.md。产品形态可参考 同级工作区下的 脚本研究\MA9-借鉴\00-补充提示词.md。只借鉴通用模式，不复制闭源代码。

用户已明确授权交接，允许继续开发、打包、开赛、选车、车库扫描实机测试，暂不设次数上限。以具体验收批次为单位，不做无限挂机。禁止使用蓝币、点券或任何内购。保留补油、补票、升星、解锁、购买和顶号保护，疑似消费要停，不能为通过验收绕过。不得覆盖个人账号、车库、配置、原始日志、失败记录、磁带和未提交修改。外部上传与远端配置默认关闭，别自动启用。当前用户要求在本阶段暂停，由新模型接手后再推进。

MuMu ADB 为 MuMu 安装目录下的 nx_main/adb.exe，目标 127.0.0.1:16384，原生 1600×900，内部 1280×720。截图用 Python 字节流。不要修改模拟器分辨率；车库用原生 EmulatorExtras，校验插件已支持该尺寸。不要自动重启模拟器或复用重启前的控制器句柄。长循环响应 context.tasker.stopping，每个输入前复核，停止后仅释放触点。assets/interface.json 冻结 58 项，GUI 在 tools/build_baseline_package.py。保留 vehicle_screen.match_vehicle、DEFAULT_BLUE_FALLBACK_MS=480 和 RuntimeConfig.load_race_strategies()。

优先做分发可用性和刷取效率，特别是异常、识别与操作耗时。暂不改蓝喷、氮气或漂移策略。先核对现场，再选择以下一项完成可量化验收，保留每次独立会话。

1. 车库中断恢复。原生 1600×900 已能采集。上次模拟器异常重启，滑动超时后停于 143 个位置、286 帧，前缀导出 161 辆、915 条未决观察，未验证完整到尾。用户已重进游戏。先用现有保存图查性能和可靠性，再从全局车库列表进入，明确本机临时账号标签与隔离输出。先做少量分段、超时和停止验证，再测完整采集。断开后不要补点或串接旧会话。核查接缝、两次独立来源、已拥有过滤、自动尾部证据及导出后编辑器。不能以处理成功代替全库完整。
2. 多人效率与质量。最新视觉兜底 2/2，19 次滑动，3 秒内反向为零。验证连续不同岔路会不会因方向锁漏选。最新版本还未跑标准模式连续五局或十局。区分匹配加载、选车、局内、结算耗时，按相同车型和地图比较。标准模式之前的三局均选满改 Evija，平均选车 9.35 秒，名次 4、4、5；重点检查耗时和收益的权衡。多段位和下滑后恢复待测。
3. 选车硬门槛。最多缺一星且当前性能分达到国服满星满改性能分 90%，用整数比较。主数据 data/sources/国服_a9mmgj_top.csv 与 同级工作区下的 MutualExclusionAllocator\数据源\国服_a9mmgj_top.csv 已对齐，更新前重新核验。不能以当前星级性能分上限代替。重点核查 OCR 残缺、同名变体、跨页重新定位、低星或无油跳过。个人车库只提供正向证据。
4. 数据与产品化。继续查未命中横幅，路线图和氮气布局冲突的 13 项禁止靠翻译绑定。离线训练只做影子评估，数据不足，不直接替换实机策略。审查按需资源包、滚动日志、默认关闭的标量配置和本机只读看板。selection.strategy_weight 暂未影响实机。

## 本机证据与发布边界

- build/mp-audit-1212/ 下的 A20_drag、A20_preview、eff20_live、vision_21、vision-metrics.json、vision21-finish.png、garage18b、saved18、index_live16、index_live19、tape-lab-02。旧运行脚本绑定了当时的批次和目录；不要直接重复调用或删除。新建测试目录，核验清单和操作上限。
- 旧版 eca6031 连续五局通过；新版 c1fb928 标准三局通过；最新 acfab6f 纯视觉两局通过。不要合并或跨版宣称验证。完整成功要有确认参赛、完赛、独立成绩证据、结算稳定返回，结果未知或用户停止都不能计成功。
- 最新包 12 项任务、51 选项、31 注册动作、20 份 Pipeline。1,230 项 Python 测试中 1,177 项通过、53 项跳过。原生测试 51 用例、929 检查通过。pnpm check 需在本机为 Node 设置足够堆，已用 NODE_OPTIONS=--max-old-space-size=16384 验证。该命令会向当前目录 maafw.log 追加日志，请保护已有文件。
- 构建前确认 MFAAvalonia 与 ma9-agent 未占用。使用 tools/build_baseline_package.py --pack --output <新目录> --work <新工作目录>。不要直接 --force 清理用户正在使用的包。依赖目录被 Git 忽略。新版插件输入 deps/runtime-bundle/native-cohort/host_witness_1600.dll，SHA-256 为 8f114c29585d4966ead4e3f74cb155779dc77007d0f52c64bf8e76c00e103b90。可从本机已验证的包 runtimes/win-x64/native/plugins/host_witness.dll 核验；旧插件不覆盖。
- dist/MA9-baseline-20261212-mp.zip 是可运行目录的压缩包，SHA-256 eed3bbca998f558a7ee5a21c39ceb48a5aacc5547cfc97a693ac4429a74f5cef。Agent 为 736df07e0705546ff24ac866e3f45c576690e38d0b878fb8e26cafe4e2f23b1f。构建清单为 64c98ae3d850dd3ae7ed8aa17fb5c042dc0e08d72f55ce82dc4afcecc69d54d8。
- MA9-baseline.ma9p 为额外资源归档，不能替代 GUI 启动目录。70 份构建源码、667 份产物及额外清单均核验。归档 621,740,738 字节，21 次元数据读取中位约 0.46 毫秒，668 个文件回读一致。
