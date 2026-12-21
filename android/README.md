# MA9 安卓独立宿主

在安卓设备上完成截屏、识别、选车、驾驶和结算，运行期间无需连接电脑。Kotlin 管理录屏、触控、前台服务和悬浮窗。Chaquopy 加载[两端共用的 Python 业务代码](../agent/ma9_agent/)，端侧通过 ONNX Runtime 运行 OCR。

## 首次使用

1. 在 MA9 首页开启悬浮窗与无障碍。竞速前启动 Shizuku 并授权 MA9，确认首页显示多指服务就绪。
2. 启动录屏并选择共享整个屏幕，切到游戏。可在悬浮窗的「工具」中做页面自检、延迟与多指校准。平板分辨率、画幅或系统显示设置变化后，先重新预演。
3. 在「任务」中选择预演，核对车型、性能分、剩余油量和票价。预演只检查到发车前。实车仅使用现有资源。车辆战利品只允许 0 票入口。
4. 运行时可从「战绩」和「日志」核对进展。需要立即停止时，可用音量下键、悬浮窗或通知栏停止按钮。停止后先核对当前游戏画面，避免重复发车。

## 基础循环

在多人任务的实车参数区选择「常规一轮」或「常规 2 小时」。每轮按多人上 1 局、多人中 1 局、车辆战利品 2 局执行。多人项目达到里程碑上限后跳过。降段、掉分或无法确认赛后评级时停掉对应项目。结算和余额核对失败时停止循环，保留现场。

- 多人上按经典系列赛识别，多人中按试驾挑战的分栏和试驾标签识别。车名横滚时等待重新核验。残缺车名不能授权发车。
- 战利品逐局读取加载页。周表只用于交叉检查。确认目标车缺油时按可用车或冷却策略处理，不购买补给。达到时间预算后停止发新局，已开始的比赛照常结算。
- 「常规 8 小时」需要已有完整的两小时验收记录。调试版的一次性满分测试只用于经过授权的设备验收，不能通过普通方案导入、重启或者重复点击续用。
- 顶号后是否重连由「设置」决定。可选不顶、立即、等待 30 或 60 分钟。免费福利、狂飙寻宝、每日赛事和赛季特赛也有单项入口，各自遵守独立的资源和领奖限制。

## 开发与构建

在仓库根目录初始化子模块并准备 Python 虚拟环境。首次运行 `tools/configure.py` 导入中文 OCR 模型。没有桌面运行包时，会从同一子模块提取并校验英文识别模型。安卓工程使用 JDK 17、Gradle 8.7、Android SDK 34、Chaquopy Python 3.10，目标 ABI 为 arm64-v8a。构建脚本可读取环境变量和本机 `local.properties`。HBuilderX 自带的 JDK 也可使用。

```powershell
git submodule update --init --recursive
if ($LASTEXITCODE -ne 0) { throw "初始化子模块失败" }
.\.venv\Scripts\python.exe -X utf8 -B tools\configure.py
if ($LASTEXITCODE -ne 0) { throw "配置 OCR 模型失败" }
powershell -ExecutionPolicy Bypass -File .\android\build_apk.ps1 -BuildType debug -FullData -Offline
$buildExit = $LASTEXITCODE
gradle --stop
gradle --status
if ($buildExit -ne 0) { throw "APK 构建失败" }
```

上面的命令要求 Gradle 已加入 PATH 并使用相同的 JDK 和 Gradle 用户目录。首次构建若尚无缓存，先准备 Gradle 与 Python 依赖。仅同步资源可使用 `-StageOnly`。完整竞速构建须带 `-FullData`。

[资源准备脚本](../tools/prepare_android_bundle.py)同步业务代码、车辆与赛道数据、识别规则、模板和 OCR 模型。生成目录已忽略。只读资源解包至 `noBackupFilesDir/ma9_bundle`。配置、断点、日志和驾驶磁带写入 `filesDir/ma9_data`。本机配置、密钥、日志、个人截图与 APK 不入库。

## 两端共用的验证入口

- 修改识别或业务规则时，先改[共用层](../agent/ma9_agent/)，将原图反例转换为离线回归。画布坐标使用 [ViewportLayout](../agent/ma9_agent/viewport.py) 的水平和垂直锚点。高屏模板检查原始尺度、画布高度比例的平方根和高度比例。
- [构建核对工具](../tools/check_vision_bundle.py)的 `--pair` 比较实际 APK 与桌面包，`--cycle-cases` 可再读本地标注清单。原图和清单不随安装包发布。[节点回放](../tools/replay_vision_nodes.py)支持真实截图、跨比例合成画布与缺失控件反例。
- [桌面基础循环](../tools/run_basic_cycle.py)和[端侧调度](../agent/ma9_agent/android_host.py)共用[轮转规则](../agent/ma9_agent/basic_cycle.py)。[循环核对](../tools/audit_basic_cycle.py)可对照会话、宿主回执与业务日志。[战利品核对](../tools/audit_daily_loot.py)逐局检查选车、发车、地图、驾驶、结算和收益。
- 推送由用户在本机配置。开发回归通过模拟请求检查负载和脱敏，默认不向外部发送通知。
