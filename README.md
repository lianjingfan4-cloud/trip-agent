# Trip Agent · 智旅汇

Trip Agent 是在本机运行的多智能体旅行规划工具。输入出发地、目的地、日期、人数和全程预算，工作台会按天展示景点、食宿、交通、天气和费用。你可以保护已确定的日期，先比较修改前后的安排，再决定是否应用。

[快速启动](#快速启动) · [配置 DeepSeek](#配置-deepseek) · [规划与修改](#规划与修改) · [运行测试](#运行测试) · [源码和接口](01-AI旅行助手/06.源代码/trip-agent/README.md) · [部署和排错](01-AI旅行助手/07.部署文件/部署说明.md)

**`main` 默认使用 DeepSeek 的 `deepseek-flash`。** 无需模型密钥即可体验完整的成都示例、局部调整、撤销和导出。在线定制行程会发出多次模型请求，费用由服务商结算。

## 快速启动

准备 Python 3.10 或更高版本。从仓库根目录执行适合当前系统的一组命令。首次安装需联网，虚拟环境放在仓库外。若从旧版 `main` 升级，需重新安装 `requirements.txt` 中的 LangGraph 依赖。

**Windows PowerShell**

```powershell
py -3 -m venv "$HOME\.trip-agent\venv"
& "$HOME\.trip-agent\venv\Scripts\python.exe" -m pip install -r '.\01-AI旅行助手\06.源代码\trip-agent\requirements.txt'
.\01-AI旅行助手\06.源代码\trip-agent\start-local.ps1
```

**macOS / Linux**

```sh
python3 -m venv "$HOME/.trip-agent/venv"
"$HOME/.trip-agent/venv/bin/python" -m pip install -r 01-AI旅行助手/06.源代码/trip-agent/requirements.txt
sh 01-AI旅行助手/06.源代码/trip-agent/start-local.sh
```

保留终端窗口。以后只需运行对应代码块的最后一行。按 `Ctrl+C` 停止服务。

### 不用密钥试一次完整流程

1. 打开[行程工作台](http://127.0.0.1:8765/)，点击「无需密钥，打开完整示例行程」。示例为两人从上海出发到成都游玩三天。展开「查看示例流程」可检查本地规则的执行记录。
2. 在「保护日期」中选中第 1 天和第 3 天，勾选「全程费用估算不增加」，输入「第二天晚点出发」，点击「调整行程」。
3. 检查预览。示例中第 2 天首项活动由 09:00 推迟到 10:00，另两天保持原样。可以放弃建议，或应用后刷新网页，再点撤销。

也可以打开[一句话旅行](http://127.0.0.1:8765/demo.html)，输入「从上海去成都玩 3 天，2 个人，预算 5000，喜欢美食和博物馆」。点击「只看本地样例」即可根据地点库和规则生成示例。点击「进入完整工作台」可以继续修改。示例不调用模型，天气、票价来源、道路和底图等信息仍可能需要网络。

## 高德 Key 真实联调（2026-12-23）

真实高德 Web 服务 Key 已保存在仓库外，本地服务已实际接通高德地点、地理编码、步行、静态底图和跨城参考路线，不再只走模拟响应。真实端到端实测：上海→杭州 2 天 2 人预算 ¥3,000，**HTTP 200 / 17.8 秒**，DeepSeek 与高德真实调用共同完成，返回真实景点（湖滨公园、清河坊、吴山景区、胡雪岩旧居）、真实高德匹配的酒店与餐厅以及高铁参考价；`amap_usage={search:7, walk:6, cache_hits:2, geocode:2, transit:2}`。景点卡片现在附高德真实类型/地址/评分/参考营业时间/电话/实景照片、可点击的高德地点页与高德定位链接；人工目录同名条目也会补评分/照片/高德坐标而不覆盖人工来源与票价快照。

边界：高德不提供真实门票/房价/库存；跨城票价为参考价而非 12306 实时可售；快速连续请求会触发 QPS 限制。携程/美团/飞猪/小红书的授权/联盟 API 申请方法见[高德真实联调记录与外部授权 API 申请指南](01-AI旅行助手/14.高德真实联调与授权申请/高德真实联调记录与外部授权API申请指南.md)。

## 配置 DeepSeek

| 分支 | 默认服务和模型 | 默认密钥文件 |
| --- | --- | --- |
| `main` | [DeepSeek](https://api-docs.deepseek.com/zh-cn/) · `deepseek-flash` | `~/.trip-agent/deepseek.key` |
| `muti-agent-version` | [Modelflare](https://docs.modelflare.dev/models/text/chat-completions/) · `gpt-6.2-sol` | `~/.trip-agent/modelflare.key` |

两条分支共用规划代码。服务启动时读取[源码目录的 provider.env](01-AI旅行助手/06.源代码/trip-agent/provider.env)，其中只保存服务名。`main` 默认向 `https://api.deepseek.com/chat/completions` 发送模型请求。

**仅在需要使用在线规划时配置密钥。** 在仓库根目录另开一个交互式终端，运行对应命令并按提示输入。输入不会回显，请勿把密钥写入源码、`provider.env` 或命令行参数。

```powershell
# Windows PowerShell
& "$HOME\.trip-agent\venv\Scripts\python.exe" -B -X utf8 '01-AI旅行助手/06.源代码/trip-agent/configure_key.py' deepseek
```

```sh
# macOS / Linux
"$HOME/.trip-agent/venv/bin/python" -B -X utf8 01-AI旅行助手/06.源代码/trip-agent/configure_key.py deepseek
```

刷新页面，打开[本机健康检查](http://127.0.0.1:8765/api/health)。在未覆盖默认配置的 `main` 上，应该看到以下字段。

| 字段 | 预期值与含义 |
| --- | --- |
| `provider` / `model` | `DeepSeek` / `deepseek-flash` |
| `architecture` / `workflow` | `supervisor` / `langgraph` |
| `ready` | `false` 时仍可打开示例。`true` 仅表示能读到格式有效的密钥，健康检查不会向模型服务发请求，也无法验证账户余额、权限或在线可用性。 |

如果页面仍显示其他模型，先检查终端是否设置了 `TRIP_AGENT_PROVIDER`、`TRIP_AGENT_MODEL` 或 `TRIP_AGENT_BASE_URL`。环境变量优先于分支默认值，切换分支或更改环境变量后须重启服务。

**已经设置密钥却显示 `ready=false`？** 本项目从仓库外的文件读取密钥，仅设置 `DEEPSEEK_API_KEY` 不会生效。服务优先读取 `TRIP_AGENT_DEEPSEEK_KEY_FILE` 指向的文件，其次采用旧版 `TRIP_AGENT_KEY_FILE`，两者均未设置时才使用 `~/.trip-agent/deepseek.key`。若已指定的文件不存在，请修正路径或移除对应变量。两家服务各用自己的密钥，模型请求失败时不会切换服务。

## 规划与修改

新行程支持 **1–10 天、1–12 人、全员总预算 100 至 100,000 元**。出发日期可选北京时间当天至 365 天后，起止日期均计入行程。手动录入火车票或机票时，请按**单人单程**填写。

团队使用 [LangGraph](https://docs.langchain.com/oss/python/langgraph/use-graph-api) 编排任务。下面展示新建行程时的主要步骤。

```mermaid
flowchart TD
    A[行程需求] --> B[主控核对地点与偏好]
    B --> C[需求分析]
    B --> D[景点票价与城际交通查询]
    B --> E[天气分析]
    E --> F[景点、美食、住宿、交通]
    C --> G[生成逐日草案]
    D --> G
    F --> G
    G --> H[匹配商户与交通]
    H --> K[规则、天气和场馆核验]
    K --> I[行程审查]
    K -->|可调整| G
    I -->|通过| J[返回工作台]
    I -->|可调整| G
```

主控在天气分析后并行征集景点、美食、住宿和交通建议。系统检查活动与用餐时间、预算上限、天气影响和场馆开放信息。若草案没通过检查，团队会在次数和时间限制内重新规划。

局部修改先确定允许调整的日期和费用上限，再选择需要的角色。没有历史对话、仅修改多日行程中一天的时间时，可以只调用规划和审查两个角色。工具查询、返工和网络重试可能增加请求次数。展开「查看协作记录」可核对模型、请求次数、耗时和已报告的 token 用量。

| 想解决的问题 | 工作台如何处理 |
| --- | --- |
| 景点不够排满每天 | [内置地点](01-AI旅行助手/06.源代码/trip-agent/catalog/places.json)含成都 12 处、高密 4 处。可按需查询高德或 Photon、OpenStreetMap 等开放数据。地点偏少时可以确认保留自由活动，没有候选时会提示调整。可用一句话页面的「高密 · 10天 · 覆盖检查」试用。 |
| 想省钱或用足预算 | 系统核算分项合计和使用率。默认低于 70% 会提示，明确要求用足预算时可触发重新规划。`TRIP_AGENT_BUDGET_POLICY=target` 可启用自动消费目标，省钱要求优先。 |
| 出发前天气有变化 | [Open-Meteo](https://open-meteo.com/en/docs) 提供逐日预报。系统关注降水、雷暴、风、雾和高低温，缺少预报时会标明。可在天气卡片填入当天调整要求，核对后再提交。 |
| 想确认餐厅、酒店和步行路线 | 配置高德 Web 服务后可按景点和时段匹配商户。「当天路线地图」可切换景点与餐饮住宿。实线表示已查到的步行道路，虚线表示地点顺序。 |
| 想核对费用和班次 | 可在「当天真实地点、简介与来源」检查出处和核对时间。铁路可使用高德路线或适用区间的公告参考价，也支持极速数据、聚合数据。直飞机票查询另需聚合数据密钥。核实后可在「录入已查票价」中修正。 |

景点成人票价可在[熊猫基地](https://www.panda.org.cn/cn/service/)和[武侯祠](https://wuhouci.net.cn/)官网核对。无法取得最新票价时会标注历史参考价，刷新来源不会改写已保存的金额。

在密钥配置命令中将 `deepseek` 换成 `amap` 可配置高德，其他供应商与查询限制见[部署说明](01-AI旅行助手/07.部署文件/部署说明.md)。选票时间是接驳要求，参考价不保证可购。酒店房型和库存、餐厅菜单、景点票价和开放情况需要出行前核实。应用不提供预订。

### 记忆、保存与隐私

- **行程**保存在当前浏览器的站点存储中，可以导出 JSON 或 Markdown。分享链接只预填一句话输入，包含原文，转发前请检查隐私。
- **旅行记忆**默认关闭。可在[规划表单](http://127.0.0.1:8765/#planner)打开「管理记忆」，输入「我不吃辣，喜欢逛博物馆」，点击「提取并保存」。偏好保存在本机 SQLite。暂停会保留画像，如需删除，请先在管理页清空记忆，再清理浏览器数据。
- **在线规划**会把旅行要求和已启用的相关偏好发给模型。本次明确要求优先。启用记忆后，系统在新行程通过审查后学习偏好。局部修改需应用并勾选「同时记住」才会保存新偏好。示例不读取或写入旅行记忆。
- **修改时的数据范围**包括本次要求、可调整日期的明细、其余费用合计及最近最多 6 条对话消息。地图按需使用高德或 OSRM、OpenStreetMap。服务仅监听本机回环地址，不提供账号登录。

## 运行测试

在仓库根目录使用前面安装的虚拟环境。以下测试使用本地数据与模拟响应，无需配置模型密钥。

```powershell
# Windows PowerShell
Set-Location -LiteralPath '01-AI旅行助手/06.源代码/trip-agent'
& "$HOME\.trip-agent\venv\Scripts\python.exe" -B -X utf8 -m unittest discover -s tests -v
```

```sh
# macOS / Linux
cd 01-AI旅行助手/06.源代码/trip-agent
"$HOME/.trip-agent/venv/bin/python" -B -X utf8 -m unittest discover -s tests -v
```

继续在同一源码目录中运行前端检查。测试需要 Node.js 18 或以上版本，打开网页无需安装 Node.js。

```sh
node --test tests/test_wish.js
node tests/test_demo.cjs
```

只想核对模型适配时，可将 Python 命令末尾的 `discover -s tests -v` 改为 `discover -s tests -p "test_branch_config.py" -v`。[模型适配测试](01-AI旅行助手/06.源代码/trip-agent/tests/test_branch_config.py)覆盖服务选择、密钥隔离、请求参数、工具调用和生成后修改。模拟测试无法测量真实模型的回答质量、延迟或费用。

## 项目文档

- [系统架构与数据流](01-AI旅行助手/04.架构设计/系统架构.md) · [存储与数据字典](01-AI旅行助手/05.数据设计/数据字典.md)
- [源码、HTTP 接口和测试](01-AI旅行助手/06.源代码/trip-agent/README.md) · [部署与排错](01-AI旅行助手/07.部署文件/部署说明.md) · [项目交接](01-AI旅行助手/07.部署文件/项目交接说明.md)
- [预算目标与校验](01-AI旅行助手/12.真实景点与预算目标改造/阶段1_预算目标与泛化校验.md) · [全球地点与可点击来源](01-AI旅行助手/13.全球真实地点与可点击来源/实现与验证.md) · [团队更新日志](UPDATE_LOG.md)

## 课程档案

[项目报告](01-AI旅行助手/09.项目报告/项目报告.md)、[可编辑 Word](01-AI旅行助手/09.项目报告/TripAgent项目报告.docx)、[提交清单](01-AI旅行助手/09.项目报告/提交清单.md)与[展示材料](01-AI旅行助手/10.一句话Demo与展示PPT/)保留团队在主分支的版本（基于 `c7db93c` 的验证）。[演示视频](01-AI旅行助手/08.演示视频和照片/TripAgent演示Demo.mp4)保留早期 `992bf10` 的界面和操作。

- [11 页展示 PPT](01-AI旅行助手/10.一句话Demo与展示PPT/TripAgent_一句话旅行_展示.pptx)及[PDF](01-AI旅行助手/10.一句话Demo与展示PPT/TripAgent_一句话旅行_展示.pdf)
- [智能体学习笔记](01-AI旅行助手/10.一句话Demo与展示PPT/从零看懂TripAgent_智能体学习笔记.md)与[旧版真实接口记录](01-AI旅行助手/10.一句话Demo与展示PPT/真实API本地实测记录.md)

[地点与长行程修复记录](01-AI旅行助手/12.真实数据与长行程修复/实现与验证.md)保留主分支的接口验证和原始地点范围。上述材料中的 DeepSeek、历史测试数与耗时对应原版本。运行本分支请遵循当前说明。

## 外部网页数据接入验证

[携程与美团公开页面的抓取可行性记录](01-AI旅行助手/11.外部数据接入验证/网页抓取可行性实测.md)保留了早期实验结果。该实验曾读取指定日期的列车展示信息，未验证完整酒店报价、库存及最终支付价格，尚未接入当前网页。

## 范连璟个人站部署：环游（2026-12-24）

本仓库最新源码已嵌入范连璟的个人站「环游」页（取代原「玩」入口，原一盆花 / 幼稚园迁入拾趣）：

- 前端：<https://lianjingfan4-cloud.github.io/flj520/travel/>（`index.html` 完整工作台）与 `.../travel/demo.html`（一句话体验）。
- 本仓库额外包含：`quota.py`（访客额度：2/日·12:00 重置、3/滚动 7 天、5/滚动 30 天；设备号 + 网络指纹；原子预占/退款；全站熔断）、`GET /api/quota`、CORS/OPTIONS、`tests/test_public_quota.py`，以及 `web/config.js`、`web/quota.js`、`web/quota.css` 的额度条与跨域 API 前缀；`server.py` 仍只在密钥文件配置好后调用真实模型。
- 线上后端：本机 `127.0.0.1:8766` + Tunnelmole 免费隧道，由个人站 `_trip-deploy/watchdog.ps1` 守护并自动同步新地址；密钥只在仓库外 `%USERPROFILE%\.trip-agent\*.key`。部署/守护说明与脚本见 `01-AI旅行助手/07.部署文件/公开部署与访客额度.md`、`public-hosting/`。
- 限制：免费隧道 + 本机后端，依赖个人电脑开机联网；要 7×24 稳定可把同一套 `server.py + quota.py` 迁到有持久磁盘的云主机/命名隧道，改 `_trip-deploy/api-base.txt` 即可。
