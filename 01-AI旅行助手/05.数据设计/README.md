# 数据设计

浏览器 localStorage 的 `trip-agent-v1` 键保存行程 JSON 数组。一个行程包含 `days`，每一天包含 `activities`。活动字段：`time`、`place`、`description`、`cost`、`category`。行程还保存上一次修改前的快照用于撤销。
