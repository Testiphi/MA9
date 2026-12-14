<div align="center">

# 🏁 MA9

**《狂野飙车 9》国服自动化助手 · 你的日常副驾**

想跑的赛道，自己上。重复的那几局，交给 MA9。

[**下载 Windows 版**](https://github.com/Testiphi/MA9/releases)　·　[自定义车单](README.zh-CN.md#自定义车单)　·　[常见问题](README.zh-CN.md#常见问题)　·　[English](README.en.md)

</div>

## 第一次上车

1. **下载并解压**　到 [Releases](https://github.com/Testiphi/MA9/releases) 下载 `MA9-win-x86_64-v1.0.0-beta.2.zip` 完整包，解压到新目录。无需安装 Python。
2. **准备游戏**　在 MuMu 开启 ADB 调试，登录国服，游戏设为简体中文、16∶9 横屏，停在游戏主页。
3. **连接模拟器**　双击 `MFAAvalonia.exe`，资源选「官服」，控制器选「安卓端」，再选中正在运行的 MuMu。

> [!IMPORTANT]
> **第一次先别发车。** 如果你下载的是 [v1.0.0-beta.2](https://github.com/Testiphi/MA9/releases/tag/v1.0.0-beta.2)，只选「多人运行时数据自检（Agent）」。这个版本没有「预演」，3 局和 20 局的「多人循环试跑」都会**真实发车**。

**新版界面里有「预演」？** 只勾选它，点击「开始任务」。不用先扫车库，MA9 会试选一辆车，停在详情页等你核对车型、性能分、余油和 TouchDrive。想看它跑完第一局，再选「多人上」→「实机」，把局数设为 1。

## 今天想怎么跑？

以下入口对应当前源码版，公开下载的 beta.2 只提供部分功能。

| 你想做的事 | 选这个 | MA9 会怎么做 |
| --- | --- | --- |
| 跑几局日常 | **日常** | 跑经典多人，最多发车 10 次 |
| 接着跑日常 | **续跑** | 核对上次的记录，确认没有结果待定的比赛后继续剩余局数 |
| 专跑一项 | **多人上** · **多人中** · **多人右** | 分别对应经典系列赛、试驾挑战、周末对决 |
| 多项一起刷 | **全满** | 周末开放时先跑周末，再跑试驾、经典。缺油先换项，[查看轮转与等待规则](docs/ma9-all-milestones.md) |
| 让爱车先上场 | **扫描并导出** | 用浏览器打开 `MA9-我的车单.html`，按段位拖动排序，导出并应用[出车顺序](README.zh-CN.md#自定义车单) |
| 看看哪五辆守擂 | **防守预览** | 先看阵容，再决定要不要[配置五车防守](docs/ma9-player-gauntlet-guide-20261213.md) |

**为什么高分车也会被跳过？** 经典多人还会看余油和改装进度。当前性能分要超过国服满改分的 90%。比如满改 4000 分，3600 分还差一点，3601 分就过了这道门槛。

**跑到一半停了？** 遇到支付提示、账号冲突，或上一局结果还没确认时，别急着再点开始。请先核对[续跑条件](README.zh-CN.md#中断后能否继续)。

> [!NOTE]
> 实战会消耗燃油并影响评级，擂台挑战可能扣票。使用自动化工具有账号风险，请自行评估。

反馈问题时，请附上版本、任务名和停在哪一步。请勿公开原始日志、截图、车库绑定或账本。

[使用指南](README.zh-CN.md) · [擂台指南](docs/ma9-player-gauntlet-guide-20261213.md) · [构建与本地诊断](docs/ma9-packaging.md)

---

## 鸣谢与许可

基于 [MaaPracticeBoilerplate](https://github.com/MaaXYZ/MaaPracticeBoilerplate)，由 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 和 [MFAAvalonia](https://github.com/SweetSmellFox/MFAAvalonia) 驱动。任务交互参考 [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights)。

项目采用 [GNU AGPL-3.0-or-later](LICENSE)。源自 MaaPracticeBoilerplate 的部分保留原 MIT 声明，见 [NOTICE](NOTICE) 和 [MIT 许可](LICENSES/MIT-MaaPracticeBoilerplate.txt)。
