# 分发与运行选项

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
