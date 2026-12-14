# RP-02 国服车库导出 · MA9 离线验收

2026-12-14，源码和隔离页通过，未打正式包。已核对官网本地归档 RP-02-20261214 的 RP-02.md 和 cases.json。

## 玩家流程

打开扫描生成的车单页，或在包内「我的车单」中手动补录、读取 MA9 车单。点击右下「导出到 RacePick」，核对车辆、来源和星级，可排除手动补录车辆或勾选「只导车型，不带星级」。点击「复制分享码」，到 RacePick 国服「导入/导出」粘贴，点「导入应用」。默认替换车辆，保留原车库请勾选「合并到当前车库」。剪贴板权限不足时文本会自动选中。取消或按 Esc 不改变编辑状态。

包内通用页没有扫描凭证，读取车单只能恢复明确补录拥有的车辆。仅有 garage_history_ids、星级记录、优先级、待核对卡片均不会当作拥有。要带扫描车请打开扫描或累计车库生成的页面。累计页沿用原规则，要求同一账号同一次扫描有至少两个不同有效任务的正证据，不代表对当前持有状态重新核验。

## 边界

- 统一在 mp_garage_index.render 读取模板所在项目的国服策略，仅内嵌按稳定 ID 选出的昵称及规则。五区、四区取并集，双向映射不一致、重复 ID 或昵称跳过。无分区单独计数。损坏或错误服别禁用复制，保留原编辑器。
- 仅用 confirmed 和 personal_vehicle_ids 判断拥有，同时存在计扫描一次。开关控制仅靠补录拥有的车辆，扫描车的明确手填星级仍保留。当前扫描不产生 confirmedStars，这一字段只在测试模拟未来已核实数据。starCandidate 不输出。手填与已核实星级冲突时可逐辆选择扫描值或手填值，未选仅发昵称。关闭后清空选择。候选与手填不同会提示。
- 真实星级须为 1 到 6 的整数且不高于已知车型上限。官网按 zone5 限制导入，保留真实合法输入，逐车提示官网调整后的值。四区限制只提示。省略星级时，当前官网合并 starsMap，会保留旧值或使用计算默认值。替换与合并均覆盖明确提供的星级。官网再次导出的默认值不能用作扫描事实。游客导入会自动保存本机，登录用户需点击保存车库。
- 只读当前页面状态，不调用 serializeOrder、保存、下载、网络或目录选择。沿用原账号标签校验，无标签旧数据仍需玩家自行确认归属。

## 离线复测

在 MA9 根目录 PowerShell 设置 PYTHON 为本地虚拟环境 Python，PWCORE 为 playwright-core 路径，CHROME_BIN 为 Chrome 路径。输出目录必须为新目录。

~~~powershell
$env:PYTHON = ".venv/Scripts/python.exe"
& $env:PYTHON -B -X utf8 -m unittest agent.tests.test_rp02_pages agent.tests.test_personal_orders agent.tests.test_mp_offline_tools
node tools/check_mp_car_planner.cjs
node tools/test_rp02.cjs build/rp02-new ../MutualExclusionAllocator/repo
node tools/test_planner_browser.cjs build/rp02-new/regression.html
~~~

本次输出 build/rp02-receipt-final。15 项 Python 测试通过，个人扫描入口模拟已验证扫描记录，累计入口用虚构双任务。包目录读写用内存句柄。离线 Chrome 使用虚构数据和模拟剪贴板，覆盖取消、复制、拒绝、未保存状态、跨标签、筛选、排序、撤销、补录、JSON 往返、擂台及 7 种视口。未测试系统实际剪贴板授权和官网保存。

复制前重新生成并比对，内容不一致时阻止复制。官网归档 14 条解析结果逐项一致，五区优先再补四区的全量码与归档 all 完全相同。510 组星级输入中，15 组超过 MA9 车型上限而省略，289 组保留真实输入并提示官网调整，206 组原值接收。官网 carRules 与 parseGarageCode 回读全部 85 辆无星级车单，无未知、调整或虚构星级。协议样例依次为三车两星级、重复去重为两车、狼崽 3 调为 5、f5:7 单项拒绝、未知车型列入 unknown 且保留 f5:3、国际服拒绝、空码拒绝。

## 成品接入

保留当前打包入口 assemble 中 render(load_choices(), ...) 与包内模板、策略文件，更新 mp_garage_index 所属运行组件。每次 RP-01 更新后重生成静态页，旧 HTML 不自动更新。下一轮在独立新包核对根目录 MA9-我的车单.html 和包内生成的新扫描页、累计页，复跑虚构码回读、实际浏览器授权、标签隔离及配置前后哈希。无需向玩家分发 Node 或官网源码。
