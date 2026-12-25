# MA9 纯数据规则包（`.ma9p`）发版与热更新速查手册

> 当赛季更换活动文案/轮换表、新增每日战利品手操路线或将更多 `scouted` 赛道升级为 `verified_live` 时，无需重新编译 APK 或桌面程序，**1 条命令即可打包纯数据规则包 `.ma9p` 与索引清单 `latest.json` 下发**。

---

## 一、安全白名单与契约红线（Fail-Closed）

所有规则包构建、离线校验与客户端加载均共用 `agent/ma9_agent/engine/resource_pack.py` 与 `resource_updater.py` 同一套严格白名单：

- **允许路径前缀**：仅限 `data/generated/`、`data/sources/`、`resource/image/`。
- **允许文件类型**：仅限 `.json`、`.png`、`.txt`（由 `test_architecture_guard.py` 静态锁定）。
- **绝对禁止打入**：任何 `.py` / `.pyc` / `.so` / `.onnx` / `.npz` / `.dll` / `.exe` / `.dex` / `.apk` / `.csv` / `.xlsx` / `.docx`、符号链接、路径穿越（`..`）、以及个人配置/车库/账本（`config/*`、`data/multiplayer_profile.json`、`data/generated/user_garage_catalog_overlay.json`、`debug/*`）。
- **防篡改与故障隔离**：整包 SHA-256 + 逐文件 SHA-256 + 领域 JSON Schema / PNG IHDR+IEND 校验 + 原子目录替换；**任一字节被篡改或夹带非法文件均 100% 拒绝安装**，既有规则或内置默认规则保持完好。

---

## 二、开发者 1 条命令打包并发布 GitHub Release

在仓库根目录（PowerShell 5.1）执行：

### 1. 一键构建 `.ma9p` + `latest.json`（含自动沙盒自检）

```powershell
# 全量默认纯数据规则包（含 261/83/178 策略库、7天战利品规则、多人选车策略、车辆目录与别名表）
.\.venv\Scripts\python.exe -X utf8 -B tools\build_rule_pack.py build `
  --version 2026.12.26-r1 `
  --out-dir dist\rule-pack `
  --notes "更新周六高原峡谷路线与赛季文案"
if ($LASTEXITCODE -ne 0) { throw "规则包构建失败" }
```

- **按需裁剪或追加 PNG 模板**：
  - 仅打热修小包：`--files data/sources/daily_loot_rules.json data/generated/all_261_strategies_v2.json`
  - 赛季换图追加模板：`--include assets/resource/image/daily_loot/hub_zero.png`（包内自动规范为 `resource/image/...`）
  - 更改镜像下载前缀：`--base-url https://你的国内镜像域名/ma9/rules`（必须 `https://`，禁止重定向与内网 IP）
- **生成产物**（位于 `dist\rule-pack\`）：
  - `ma9-rules-<version>.ma9p`：确定性 ZIP 归档（内置 `manifest.json` + 纯数据文件，约 530 KB）。
  - `latest.json`：远端索引清单，包含 `schema_version`、`pack_version`、`pack_filename`、`pack_url`、`pack_sha256`、`pack_size`、`min_app_version`、`min_engine_version`、`created_at`、`file_count` 与逐文件 `files`（SHA-256 与字节数）。

### 2. 发版前差异核对与独立验包

```powershell
# 查看相对上一版规则包的文件增删与赛道升级/战利品路线语义变化
.\.venv\Scripts\python.exe -X utf8 -B tools\build_rule_pack.py diff `
  dist\rule-pack-prev\ma9-rules-2026.12.25-r1.ma9p `
  dist\rule-pack\ma9-rules-2026.12.26-r1.ma9p

# 独立核验 .ma9p + latest.json 一致性、min_app_version 兼容性与临时沙盒落盘
.\.venv\Scripts\python.exe -X utf8 -B tools\build_rule_pack.py verify `
  dist\rule-pack\ma9-rules-2026.12.26-r1.ma9p `
  --manifest dist\rule-pack\latest.json `
  --app-version 0.5.76 `
  --sandbox-test
if ($LASTEXITCODE -ne 0) { throw "规则包校验未通过" }
```

### 3. 推送到 GitHub Release

将 `dist\rule-pack\ma9-rules-<version>.ma9p` 与 `dist\rule-pack\latest.json` 两个文件同时上传至最新 Release（保证 `latest` 标签指向该版本）：

```powershell
gh release create "rules-2026.12.26-r1" `
  dist\rule-pack\ma9-rules-2026.12.26-r1.ma9p `
  dist\rule-pack\latest.json `
  --title "MA9 规则包 2026.12.26-r1" `
  --notes "纯数据规则更新（零可执行代码），客户端内直接点击「在线更新」即可生效。"
```

发布后，客户端默认拉取地址 `https://github.com/Testiphi/MA9/releases/latest/download/latest.json` 即可自动发现新版本。若国内网络直连 GitHub 不稳定，可将上述两个文件同步至自建 HTTPS 静态托管/CDN，并把 `--base-url` 指向该 HTTPS 目录后发布给用户。

---

## 三、用户在 App 内更新或离线导入

打开安卓端主界面，找到 **「赛道规则热更新」** 卡片：

### 方式 A：在线一键更新（推荐）

1. 若使用国内镜像源，先在输入框粘贴 `https://.../latest.json`（或 `.ma9p` 直链），点击 **「保存源」**；使用官方默认源可留空跳过。
2. 点击 **「在线更新」**，App 会通过 HTTPS 无重定向拉取 `latest.json`（已安装同版本或命中 `ETag 304` 时零下载跳过），自动校验整包与逐文件 SHA-256 及 `min_app_version`，通过后即时原子切换。
3. 卡片状态变为 `当前规则：规则包 <版本号>` 即刻生效，无需重启 App。

### 方式 B：离线导入 `.ma9p`（无网络 / 群文件 / 网盘分发）

1. 将获取到的 `ma9-rules-<version>.ma9p`（或标准 `.zip` 规则包）保存到手机本地目录。
2. 在 **「赛道规则热更新」** 卡片点击 **「导入本地包」**，通过系统文件选择器选中该 `.ma9p` 文件。
3. App 会自动执行完整白名单、哈希与 Schema 校验并原子安装到 `<data_root>/overrides/`；若文件损坏或被篡改，会提示校验失败并保持原有规则不变。

### 随时回滚到内置规则

- 点击卡片右侧 **「恢复默认」** 即可原子清空外部覆盖层，立即切回安装包自带的 `内置默认规则`。
- 若磁盘上的覆盖文件发生意外损坏，运行时 `ResourceResolver` 会记录 `PKG-003 override_fallback` 并自动回退至内置规则，不中断日常任务。

---

## 四、相关工具与文档索引

- 构建与校验源码：[tools/build_rule_pack.py](../tools/build_rule_pack.py)
- 覆盖层与双通道更新引擎：[agent/ma9_agent/engine/resource_pack.py](../agent/ma9_agent/engine/resource_pack.py)、[agent/ma9_agent/engine/resource_updater.py](../agent/ma9_agent/engine/resource_updater.py)
- 赛道策略盘点与升级优先级：[docs/track-strategy-audit.md](track-strategy-audit.md)
