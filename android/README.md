# MA9 安卓独立宿主（MVP 第一阶段 · 手机一键收菜）

本目录为独立于 Windows/MFA 桌面端的原生安卓宿主工程，采用 **Kotlin + Chaquopy + ONNX Runtime (PP-OCRv5) + MediaProjection + AccessibilityService** 架构，零重写复用 [agent/ma9_agent](../agent/ma9_agent) 核心业务模块（44 个核心模块已通过零 `maa` 依赖校验）。

---

## 一、分阶段范围

### 第一阶段（当前已实现 · 低风险非竞速版）
无需 Root、无需 Shizuku、无需多点触控，开放 4 项安全入口：
1. **页面自检（`screen_probe`）**：只读截屏 + 端侧 PP-OCRv5 识别 + `ViewportLayout` 宽高比/挖孔安全区与 `nav_index` 页面节点诊断，零点击。
2. **免费福利（`free_rewards`）**：复用 `FreeRewardsSession`（`claim` / `inspect`），自动巡检并领取商店白名单免费包（严格排除车手联会）、每日目标、俱乐部里程碑与传奇通行证免费档。
3. **狂飙寻宝（`treasure_hunt`）**：复用 `TreasureHuntSession`（`run` / `inspect`），每日顺带领取免费随机币与任务币、投满 3 枚普通随机币并回领进度奖励。
4. **推送配置与测试（`webhook_test`）**：应用沙盒内读写 `config/webhook.json`，原生直连企业微信 / 飞书 / 钉钉 / Bark / Server酱 / ntfy / Discord / Slack / 通用 JSON 九类通道。

安全底线：
- **硬件级紧急停止**：无障碍服务监听实体 **音量下键（`KEYCODE_VOLUME_DOWN`）**，联合悬浮窗红色 `■ 停止` 按钮与通知栏停止按钮写入原子标志 `EmergencyStopBus`，Python `CallableDevicePort.stopping()` 实时感知并安全收尾。
- **避让计分板悬浮窗**：默认停靠横屏顶栏中偏左空隙，避开左上角返回/进度计分板与右上角双币/主页图标，任务启动后自动收起快捷栏，并支持拖拽避让异形挖孔。
- **沙盒双根隔离**：只读资源（`data/`、`assets/resource/image/`、`ocr/`）解包至 `noBackupFilesDir/ma9_bundle`；配置、断点与运行日志统一写入 `filesDir/ma9_data/{config,debug,output,logs}`。

### 第二阶段（架构已预留 · 实时驾驶版）
- 已预留 [ShizukuInputBackend.kt](app/src/main/java/com/ma9/host/input/ShizukuInputBackend.kt) 三槽多指触控接口（`contact 1/2/3`）及 `MaaTDTouchActuator` 无障碍单手势「漂移瞬放重按」兜底；
- 待完成真机 Shizuku 通道联调与端侧截屏帧延迟校准后，逐步开放 `车辆战利品`、`每日/赛季赛事`、`多人` 与 `擂台`。

---

## 二、端侧构建与打包说明（含 HBuilderX 环境说明）

1. **资源同步（纯离线，不含任何个人数据）**：
   ```powershell
   .\.venv\Scripts\python.exe -X utf8 -B tools\prepare_android_bundle.py
   ```
   将自动把干净的 `ma9_agent/*.py`、`data/generated/vehicle_catalog.json`、`assets/resource/image/` 与仓内 PP-OCRv5 模型（`det.onnx` / `rec.onnx` / `keys.txt`）同步至 `android/app/src/main/python/` 与 `android/app/src/main/assets/ma9_bundle/`（已在 `android/.gitignore` 忽略，不污染 Git）。

2. **关于本机 HBuilderX 与 Gradle/Chaquopy**：
   - 本工程使用 **Chaquopy Gradle 插件** 内嵌 CPython 3.10（匹配 Chaquopy 官方 `arm64-v8a` `opencv-python-headless==4.5.1.48` + `numpy==1.26.2` 预编译轮子），需通过 **Android Gradle** 编译 APK（HBuilderX 的 uni-app 云/本地打包通道不支持 Chaquopy Gradle 插件）。
   - `android/build_apk.ps1` 会自动探测并复用本机 HBuilderX 内置的 **Amazon Corretto OpenJDK 17**、便携目录 `Software\AndroidBuild\{sdk,gradle,gradle-home,python310}`（或 `local.properties` / `ANDROID_HOME`），一键编译：
   ```powershell
   .\android\build_apk.ps1 -BuildType debug
   # 若直连 Google Maven / SDK 受限，可显式透传系统代理（默认不走代理）：
   .\android\build_apk.ps1 -BuildType debug -UseSystemProxy
   ```
   或直接用 Android Studio 打开 `android/` 目录点击 **Build APK**。
