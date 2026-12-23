# Trip Agent 源码

本目录的 `web/` 是浏览器界面，`server.py` 同源提供页面和 DeepSeek 接口。旅行数据仍由浏览器 localStorage 保存；API 密钥仅从服务器外部的文件读取，不发送给浏览器。

功能：出发城市、日期范围与人数输入、偏好多选标签、自定义要求、DeepSeek 生成景点/餐饮/住宿/交通完整行程、全程预算校验、按指定日期对话调整、Open-Meteo 每日天气、本地保存、每日路线地图、手动编辑、撤销、导出 Markdown/JSON。成都示例无需密钥即可打开，使用本地规则做简单调整；旧行程可继续查看，但不会自动补出食宿交通建议。

本分支强化了服务端核对与修订预览：

- 时间校验覆盖活动–活动、活动–用餐、用餐–用餐重叠（每餐预留 60 分钟）和活动/用餐跨午夜；往返交通校验 `from`/`to` 必须指向出发地/目的地（允许“上海虹桥站”“成都东站”这类站名），去程只在首日、返程只在末日；全部费用估算为 0 会被拒绝。活动顺序、餐食数量和住宿/往返完整性继续校验。
- `generate` 与 `revise` 返回 `checks.items`（`status` 为 `passed` 或 `unverified`）；`price_verification` 固定为 `unverified`，明确未实时核验价格与开放时间。修订响应还包含实际变更日 `changed_days`、逐日变更字段 `changes`。
- 修订指令可识别“第一天保持原样/别动/其他天不变”等保护表达，以及“预算不变/花费不能增加/总费用不变”等费用不增加表达；已勾选的 `protected_days` 始终是硬约束。修改预览只列实际变化字段，应用后才能保存，可撤销。
- DeepSeek 调用默认 `thinking` 关闭（`TRIP_AGENT_THINKING=disabled`，可设 `enabled`）；`max_tokens=32000`；单次超时 45 秒、总时限 90 秒（`TRIP_AGENT_MODEL_TIMEOUT`、`TRIP_AGENT_MODEL_BUDGET` 可调）。JSON 解析失败、空输出、响应截断、429/5xx 和网络超时会重试一次；401/402/403 不重试。请求体上限 200 KB。
- 服务端按 `X-Trip-Client`（缺省回退到 IP）对生成、修订、地图、天气分别限流；前端请求超时 120 秒。手动编辑活动会清空该行程的 `checks`，因为手动改动不经过服务端校验；编辑后请重新核对时间与预算。

从仓库根目录启动无需密钥的完整示例：

```bash
./01-AI旅行助手/06.源代码/trip-agent/start-local.sh
```

点击页面上的「无需密钥，打开完整示例行程」即可查看完整食宿交通和预算。若需调用 DeepSeek，先在仓库外保存密钥文件，然后使用 `TRIP_AGENT_KEY_FILE=/absolute/path/to/deepseek.key` 前缀启动同一脚本。`GET /api/health` 的 `ready` 字段用于确认密钥文件已配置。

默认只监听 `127.0.0.1:8765`，通过 SSH 转发访问。地图在访客点击后使用 DeepSeek 估算地点坐标、OSRM 查步行道路并显示 OpenStreetMap 底图；具体路线和地点位置必须在出行前核对。天气由 Open-Meteo 提供，未来最多 16 天。未接入高德导航、实时开放时间、景点票价、酒店房源或车票价格 API；食宿交通金额均为全员规划估算。

## 一句话旅行 Demo

打开 `http://127.0.0.1:8765/demo.html`，输入“我想从上海去成都玩3天，2个人，预算5000，不想早起，喜欢美食和 Citywalk”即可体验。`demo.js` 在浏览器本地把句子解析为出发地、目的地、天数、人数、预算与偏好，再调用现有 `/api/trips/generate`；配置密钥时为真实 DeepSeek 输出，无密钥时显示明确标注的演示样例。结果含逐日行程、预算环图、核对项、天气、地图搜索链接、复制/导出/分享，并可保存到完整工作台继续改。相关文件：`web/demo.html`、`web/demo.css`、`web/demo.js`、`web/demo-sample.json`。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

20 个用例覆盖新增的时间/跨午夜/往返方向/零费用校验（含站名）、结构化检查、重试策略、中文保护与费用约束、实际变更字段、10 天修订请求体上限，以及 summary 文字金额与分项合计的一致性。并非真实模型质量评测。
