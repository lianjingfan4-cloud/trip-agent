# Trip Agent 源码

本目录为运行入口，要求 Python 3.10+。先按[部署说明](../../07.部署文件/部署说明.md)在仓库外的虚拟环境中安装 requirements.txt。Windows 执行 `.\start-local.ps1`，macOS / Linux 执行 `sh start-local.sh`。打开 [首页](http://127.0.0.1:8765/)。

| 文件 | 职责 |
| --- | --- |
| server.py | 本机 HTTP、静态网页、同源检查、限流、JSON 和逐行进度 |
| trip/workflow.py | LangGraph 状态、新建研究子图、修改分工、条件路由、复核与有界返工 |
| trip/agents.py | 每次请求的 Supervisor、模型提示、工具调用、记忆读取和提交 |
| trip/weather.py | 天气字段解析、逐日影响分析、露天活动识别和备选方案检查 |
| trip/constraints.py | 单日时间调整、必留地点、分项预算建议、活动空档和偏好提醒 |
| facts.py、catalog/places.json | 目的地覆盖、来源和别名、留白确认、全员票价与估算明细 |
| web/facts-ui.js、facts-ui.css | 两个页面共享的来源展示、刷新、留白确认和 Markdown 导出 |
| world.py | 无高德和人工候选时从 Photon、Overpass 和 DBpedia 获取全球地点、坐标与简介 |
| trip/venues.py | 有日期范围的闭馆公告、可选的高德营业时间参考 |
| trip/memory/ | MemoryManager 组织读取与提交，profile.py 提取和筛选偏好，store.py 管理 SQLite 事务 |
| web/memory.js | 匿名画像、记忆开关、查看与编辑、修改确认与撤销 |
| web/api.js | 两个网页共用的请求、逐行进度、匿名限流标识与协作统计 |
| web/wish.js | 一句话入口的本地日期、预算、人数和城市解析 |
| web/demo.html、demo.js、demo.css | 一句话输入、本地解析、示例、预算环图、分享及保存到工作台 |
| trip/gateway.py | 读取 provider.env 与环境变量，隔离两家密钥，适配 DeepSeek 和 Modelflare 的模型与工具调用 |
| trip/tools.py、trip/places.py | 高德限速、地点与营业时间解析、天气缓存、步行及 OSRM |
| trip/itinerary.py | 按可改日期匹配餐厅、酒店，复核真实步行间隔和全程费用 |
| trip/fares.py | 高铁与直飞查询、参考价、可用性与方向约束 |
| trip/maps.py | 当天地图、坐标核对、高德静态底图和分段降级 |
| trip/domain.py | 参数、时间、旅行费用、保护日期和局部合并 |
| trip/demo.py、trip/chengdu.json | 内置上海至成都样例，使用本地规则 |
| web/ | 复用原来的行程工作台、地图和本地存储，展示进度及审查结论 |

## 分支与模型服务

两条分支使用同一套 LangGraph 和前端。`provider.env` 仅记录公开的默认服务名。主分支 `main` 为 `deepseek`，`muti-agent-version` 为 `modelflare`。可用进程环境变量 `TRIP_AGENT_PROVIDER` 切换服务，重启进程生效。密钥在仓库外，具体顺序与旧版变量见[部署说明](../../07.部署文件/部署说明.md)。合并分支时保留目标分支的 `provider.env`，检查所用模型与账户。代码不会在请求失败时切换供应商。

## 本地接口

| 方法与路径 | 行为 |
| --- | --- |
| GET /api/health | 返回 provider、模型、架构、密钥配置状态，railway 为 jisu、juhe、amap 或空字符串，flight 为布尔值 |
| POST /api/trips/generate | 发送行程表单，生成计划 |
| POST /api/trips/revise | 发送当前行程、修改指令、日期保护、费用限制及对话，返回提案 |
| POST /api/trips/example | 根据提供的城市、日期、人数和预算构造有来源的示例，省略参数时使用默认值 |
| POST /api/trips/evidence | 提交 trip，返回重新核对的地点和票价依据，不回写行程 |
| POST /api/demo/generate | 发送空对象获取固定示例和流程记录 |
| POST /api/demo/revise | 以本地规则调整示例行程 |
| POST /api/weather/forecast | 提交 destination、start_date、end_date，返回 status、days 与 guidance，供工作台刷新 |
| POST /api/map/day | 按服务端核对的地点返回当天底图、坐标与分段步行路线，跳过留白。仅在点开地图后调用 |
| POST /api/memory/profile | 用空对象读取 version、items 和可选字段 fields |
| POST /api/memory/learn | 提交 version 和 text，在本机提取用户主动要求保存的偏好 |
| POST /api/memory/update | 提交 version、key 和 value，value 为 null 时删除该偏好 |
| POST /api/memory/clear | 提交 version，清空本画像及记忆撤销记录 |
| POST /api/memory/confirm | 应用行程修改时提交预览 version 和本轮原始指令 text，重新提取后保存 |
| POST /api/memory/undo | 提交确认返回的 version，撤销最近一次仍有效的偏好修改 |

POST 使用 application/json。规划接口默认一次返回 JSON。请求头 Accept 设为 application/x-ndjson 可接收进度，每行一个含 type 和 data 的对象。progress 表示阶段变化，result 表示最终方案，error 表示失败。流建立后即使 HTTP 状态为 200 也须检查终止事件。

生成请求包含 origin、destination、start_date、end_date、duration、party_size、budget，可选 preferences、custom_requirements 和 sparse_policy。日期格式 YYYY-MM-DD，含起止日。修改请求包含 trip 和 instruction，可选 protected_days、keep_cost 和 conversation。trip 需带上完整 days 和原方案的 sparse_policy。返回 days、summary、checks、changed_days、weather、trace、model 和 calls。示例生成还返回输入 trip。

## 地点与票价

生成前按目的地检查候选覆盖。当前人工清单含成都 12 处和高密 4 处。在线规划可通过高德 Web 服务补充同城候选，地点记录不代表有票，`business.cost` 不作为票价。人工和高德均无候选时，使用 Photon 定位，Overpass 查询周边 OSM 地点，必要时退回 Photon 周边检索。无模型样例优先使用人工清单，其他城市可联网获取开放地点。小红书仅提供搜索链接。`web/demo-sample.json` 保留为旧版展示及回归输入。

- 默认 `sparse_policy` 为 `strict`。天数大于候选数除以二向上取整时，返回 HTTP 409 和 `code=planning_coverage`，包括 candidate_count、recommended_days、can_relax。即使客户端请求逐行进度，也先执行这项检查。
- 仅当 can_relax 为真并经用户确认，重发带 `"sparse_policy":"relaxed"` 的请求。没有景点的日期归并为一项零费用自由活动，保留餐食、住宿和必要交通。无候选仍会中止。
- 程序按名称和别名核对全部日期，修改时排除不可改日占用的候选，只更新提交修改日期的票价。未改动的旧行程若有未收录地点，会保留并标为待核实。
- `evidence.activities` 提供逐项地点来源、核对时间和门票状态。熊猫基地、武侯祠成人票价可核对官网，内存缓存最多 6 小时。只有有效且与活动预算一致的官网公布价才计入 `evidence.budget.published_ticket_total`。其余金额在 `estimated_remainder` 中。刷新不会改写已保存的行程。

[主分支的实现与验证记录](../../12.真实数据与长行程修复/实现与验证.md)保留原始验证环境与数据范围。

### 高德真实数据补充（2026-12-23）

县级目的地（如阳朔→高德 `adname=阳朔县`）通过 `places.admin_key` 归一化匹配；候选首查为空时会尝试 `县/区/市` 后缀。评审对首批 25 条之外的真实提及地点执行 `facts.amap_verify` 按需高德核验（精确或短前后缀包含才接受，虚构名称仍拒绝）；`遇龙河竹筏（阳朔段）` 这类由真实候选派生的子活动名可安全映射回候选规范名。 ≥5 天行程会取高德第二页候选（去重最多 50 个），`facts.prompt` 写明候选数/天数/每日上限；重复景点重试时反馈会要求用未使用候选替换。 按需核验不再拒绝“博物馆/公园/景区”等真实去处类别，只拦“城市中心/市中心/风情小镇/特色小镇”；裸“博物馆”可由高德解析为具体博物馆。`facts.resolve` 优先匹配规范名/显式别名，避免“穿山景区”被子条目别名撞成歧义。

配置高德 Web 服务 Key 后，`CityTools.candidates()` 以 `show_fields=business,photos,navi` 获取真实景点候选；`trip/places.py` 仅保留 AMap 域名下的 https 图片（最多 3 张）。`facts.amap_places` 现在保留：真实高德地点页 `https://www.amap.com/place/{id}`、高德定位 `https://uri.amap.com/marker?...`、类型/评分/地址/电话/参考营业时间、实景照片和字段摘要；同名人工条目会补充这些信息但不覆盖人工来源、开放提示和票价快照。`evidence` 新增 `rating/photos/tel/amap_hours/summary_source`；`facts-ui` 在来源面板显示评分、电话、可点击实景照片和来源/定位链接，Markdown 导出同步带出。

实测：地理编码、v5 POI、步行、静态底图、公交/铁路参考路线均返回 `status=1`；真实生成上海→杭州 2 天 2 人 ¥3,000 为 200 / 17.8 秒，真实调用高德搜索/步行/地理编码/跨城路线并生成含真实酒店、餐厅、景点和实景图的来源面板。高德不提供可订门票/房价/库存，跨城车次为参考价；QPS 有限速，冒烟时曾见 `CUQPS_HAS_EXCEEDED_THE_LIMIT`。外部授权 API（携程/美团/飞猪/小红书）申请路径见 `../../14.高德真实联调与授权申请/高德真实联调记录与外部授权API申请指南.md`。

## 食宿与城际交通

在工作台填入「上海到杭州，2 人高铁往返，住同一家酒店两晚，第二天午餐吃杭帮菜」。生成后查看「当天生活与交通安排」。餐厅人均价按人数相乘并向上取整，缺失时沿用预算。出发前、自备、返程途中等餐食不强行改成目的地商家。酒店匹配给出名称、地址、评分和高德入口，金额仍为每晚全员预算。周营业时间只用作筛选，菜单、忌口、实际营业和房态请再核对。

| 交通来源 | 返回内容和金额处理 |
| --- | --- |
| 已配置 jisu 或 juhe | 按方向、日期、车站、席别、查询时余票及游览时段选直达车次。可用时为 `quoted`，显示查询时间，超过 5 分钟标为已过期 |
| 高德跨城路线 | 提取单个直达铁路段的席别报价。多价按上限估算，`reference` 不指定可售车次 |
| 沪杭票价公告 | 限上海虹桥与杭州东对应高速列车，显示公布价参考，其他线路不套用 |
| 已配置 flight | 查询覆盖城市间当日直飞航班的参考价，含税、行李额及余票需另查 |
| 暂无匹配 | `unknown` 保留预算，说明无密钥、无直达、时段冲突或服务不可用等原因 |
| 工作台「录入已查票价」 | `manual` 记录单程每人单价和录入时间，修改受日期锁和预算约束，支持撤销 |

服务端不会登录或抓取 12306。铁路密钥按 jisu、juhe 顺序选择一家。航班独立配置，样例不会触发上述查询。配置方法见[部署说明](../../07.部署文件/部署说明.md)。

## 当天路线地图

两个页面共用 `web/route-map.js`。请求体包含 `destination` 和 `activities`，最多 10 个地点。每项填 `place`，可选 `role` 为 sights、food、hotel。商户须附带高德 `place_id`。示例行程传 `demo: true`。服务端忽略客户端坐标，按名称、城市及编号复核。返回 `points`、`kind`、`expires_at` 等。高德分支另有 `system=GCJ-02`、`frame`、`backdrop`、`segments` 和 `skipped`。

点击「只看景点」或「含餐饮住宿」切换路线，地点列表和编号可定位。部分地点无法解析时给出提示，断开的路段不累计为全程步行。底图只做临时缓存，导出保留商户、交通来源和步行明细。

## 结果校验

新增核对项 `budget_target` 展示分项合计和预算使用比例。低于参考区间 70% 时标为 warning，普通行程不因此重试。行程明确希望充分利用预算时建议约 85%，不虚构价格。部署时可设置 `TRIP_AGENT_BUDGET_POLICY=target` 对新建行程自动应用此目标，明确要求省钱时不触发低消费返工。系统在正常餐段内移动了未固定的用餐时间时，会用 `meal_repair` 列出前后时刻。

生成和修改的响应包含真实使用的 `source`（deepseek、modelflare 或 demo），供工作台保存与导出。

生成与修改在服务端检查活动和每餐 60 分钟的占用时段、跨午夜、往返日期与方向、正数总价及预算上限。支持带城市前缀的车站或机场名。返回 `checks.items` 的每个核对项包含 id、label、status、detail。票价、房源与开放情况仍需确认。摘要金额以明细为准。

修改接受“第一天别动”“其他天不变”“总费用不增加”“住宿不变”等限制。返回 `changes` 逐日列出实际修改的字段，预览用这些字段对照原计划，应用后可以撤销。手动编辑后清除原核对结论。浏览器使用 `X-Trip-Client` 区分限流来源，和跨会话画像标识相互独立。

## 工作流与天气

健康检查的 workflow 为 langgraph，architecture 为 supervisor。两个规划入口共用编译后的 StateGraph。请求专属网关、预报函数和 MemoryManager 由 Runtime.context 提供。新建时需求摘要、景点票价核对、城际票价、天气与专业建议并行，修改按涉及日期和内容选角色。专业角色用独立的键写入 advice，统一合并后才开始规划。草案生成后再处理商户与交通。规则、天气、场馆及模型审查通常共用一次返工机会。新建时启用消费目标或明确写「用足预算」可扩展到最多三份草案，仍受整轮请求上限约束。图不持久化原始对话。

请求成功时会返回 `elapsed_s`、`calls`、`usage`、`amap_usage` 和 `fare_usage`。模型计数包含传输重试。未收到用量的请求不会计入 token 合计，`usage.reported_calls` 可与 `calls` 比较。高德单独统计地点、步行、地理编码、跨城和缓存命中次数。`fare_usage.requests` 记录额外供应商请求次数。服务端不根据 token 猜测账单。

返回 weather 为原始逐日预报，weather_guide 为日期到建议的映射，outdoor_places 为按天编号的露天地点索引。日期状态 level 可取 unknown、normal、caution 或 alert。checks.weather_exposure 列出本次规划受天气影响的地点。每日可选 weather_backup 字符串在修改预览、每日卡片和导出中展示。规则阈值及限制见[系统架构](../../04.架构设计/系统架构.md)。

## 记忆接口约定

浏览器按站点生成随机标识。记忆接口需要请求头 `X-Trip-Profile`，值为去连字符的随机 UUID，32 位小写十六进制。它仅用于本机原型的画像隔离，持有标识即可管理对应画像。请勿记录或分享。在线规划接口在用户开启时带此头，省略时沿用无长期记忆流程。示例、天气和地图忽略该头。

首次读取返回 `{"version":"0","items":{},"fields":{...}}`。写入时必须带最近读到的 version，例如 `{"version":"0","text":"我不吃辣，喜欢博物馆"}`。每次有效写入都会返回新版本和完整画像。管理接口在版本过期时返回 HTTP 409，应重新读取并让用户核对。数据库不可用时返回 503。已通过审查的新行程如遇写入冲突，仍返回行程并附带 memory_warning。

在线修改命中候选偏好时，响应包含 `memory_preview`，其中 version 用于确认，items 是展示给用户的偏好。预览本身不写库。确认时只发送原始修改指令，服务端按同一规则重新提取。未勾选「同时记住」或放弃时无需发确认请求。撤销仅在记忆启用且版本仍匹配时回退该次记忆。关闭记忆对后续请求生效。

识别范围及角色分发见[系统架构](../../04.架构设计/系统架构.md)。接口不提供账号验证，请仅在受信任的本机环境使用。

## 检查

```powershell
& "$HOME\.trip-agent\venv\Scripts\python.exe" -B -X utf8 -m unittest discover -s tests -v
```

测试使用本地 HTTP 端口与模拟上游，不消耗模型额度。可另外用 Node.js 18+ 执行 `node --test tests/test_wish.js`，覆盖中文天数、跨年日期和不合法输入。执行 `node tests/test_demo.cjs` 检查同城十天、结果组件与导出。网页运行本身不需要 Node.js。

需要在线验证时先配置密钥，再新建短途行程并查看「协作记录」的模型名、调用次数和耗时。详情见[部署说明](../../07.部署文件/部署说明.md)。

## 公开网页部署：环游（2026-12-24）

范连璟的个人网站的「环游」页把整套 Trip Agent 前端放在 `https://lianjingfan4-cloud.github.io/flj520/travel/`（`index.html` 工作台 + `demo.html` 一句话体验），通过 `web/config.js` 里的 `window.TRIP_API_BASE` 指向公网后端；`api.js` 统一给 `/api/*` 加上这个前缀，因此本地同源预览（`config.js` 为空）和跨域网页都能用。

公网后端在本机 `127.0.0.1:8766` 由同一个 `server.py` 提供（密钥仍只在 `~/.trip-agent/*.key`，不进入浏览器和仓库），通过 Tunnelmole 公网隧道（`_trip-deploy/tm` 的 npm 包，本机 node 进程连接）暴露；`server.py` 新增了：

- `GET /api/quota`：返回当前访客的额度快照（`limits / used / remaining / blocked / daily_reset_at / daily_reset_in`）。
- 跨域：`Access-Control-Allow-Origin` 回显允许的来源（`TRIP_AGENT_ALLOWED_ORIGINS`，含 `https://lianjingfan4-cloud.github.io` 与本机 `localhost/127.0.0.1` 任意端口）；`OPTIONS /api/*` 预检返回 204；其他来源的 POST 返回 403。
- 访客身份与额度（`quota.py` + `~/.trip-agent/public-quota.sqlite3`）：只对会调用大模型的 `POST /api/trips/generate` 与 `POST /api/trips/revise` 计次，每次计 1 次；本地示例 `/api/demo/*`、`/api/trips/example`、地图/天气/证据/记忆接口不扣次数。请求开始即原子预占，成功提交；模型/校验失败或额度外错误会退回（退款），不会白扣。保留的 `source=demo` 与地图/天气能力不变。
- **默认额度**：每天 2 次（按北京时间中午 12:00 重置，可用 `TRIP_AGENT_QUOTA_RESET_HOUR` 改；若你理解成午夜 0 点，把它设为 0 即可）、滚动 7 天 3 次、滚动 30 天 5 次。环境变量 `TRIP_AGENT_QUOTA_DAY/WEEK/MONTH` 可调。
- **身份**：同时按浏览器持久化的 `X-Trip-Client`（`localStorage['trip-agent-client-v1']`）与 `HMAC-SHA256(salt, 客户端 IP + User-Agent)` 的网络指纹计数；清 `localStorage` / 无痕新开只能换设备号，但同一网络指纹的额度仍算在一起；换设备号也换网络才会重新计数。IP 只参与哈希，不落库。通过 Cloudflare / 代理时优先取 `CF-Connecting-IP`，本地/直连取 socket 对端地址。
- **全站保护**：另有全局熔断（`TRIP_AGENT_GLOBAL_DAY/WEEK/MONTH`，默认 120 / 350 / 800），防止很多人同时来把 API 余额花光；触发时返回 `code=quota_exceeded, blocked="global"`。
- **超限**：HTTP 429 `{"error":"…今天/…中午 12:00 之后再来吧。","code":"quota_exceeded","quota":{…}}`，不触发任何模型调用；`web/quota.js` 在页面显示「环游额度 今日 x/2 · 本周 x/3 · 本月 x/5」与重置说明，收到每次响应里的 `quota` 后即时更新，额度为 0 时禁用主生成按钮，示例/地图仍可用。

启动公网后端（示例，密钥文件按本机路径）：

```powershell
$env:TRIP_AGENT_PORT='8766'
$env:TRIP_AGENT_DEEPSEEK_KEY_FILE="$HOME\.trip-agent\deepseek.key"
$env:TRIP_AGENT_AMAP_KEY_FILE="$HOME\.trip-agent\amap.key"
$env:TRIP_AGENT_QUOTA_DB="$HOME\.trip-agent\public-quota.sqlite3"
$env:TRIP_AGENT_MEMORY_DB="$HOME\.trip-agent\memory.sqlite3"
$env:TRIP_AGENT_ALLOWED_ORIGINS='https://lianjingfan4-cloud.github.io,http://127.0.0.1:8766'
python server.py
```

公网隧道：安装 `tunnelmole` 后运行 `node _trip-deploy/tm/node_modules/tunnelmole/dist/bin/tunnelmole.js 8766`（首次 `npm install tunnelmole`；输出里的 `https://*.tunnelmole.net` 写到个人站 `_trip-deploy/api-base.txt` 后运行 `node me/_tools/build-travel.mjs` 并部署；免费隧道每次重连域名会变，个人站的 `watchdog.ps1` 会自动重启并更新 GitHub Pages，见 `07.部署文件/公开部署与访客额度.md`）。**注意**：这是本机 + 免费隧道的临时公网后端，PC 休眠/断网/重启后会停，需要长期稳定在线时应改用有账号的云主机或 Cloudflare Named Tunnel。

验证：`python -m unittest tests.test_public_quota`（8 项：午间重置、2/日、滚动 3/周、5/月、设备+网络绑定、并发不超卖、退款、全站熔断）；与原有 188 项合计 196 项通过。真实 API 实测：上海→成都 3 天 2 人 ¥5000 生成 200 / 约 16–17 秒，额度 1/2；第二次 200 后第三次即时 429（未触发模型）；新设备同网络仍 429；新设备+新网络从 0/2 起算。上述测试使用测试库，不消耗正式访客额度。
