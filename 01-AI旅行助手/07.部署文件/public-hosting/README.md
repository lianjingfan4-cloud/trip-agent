# 个人站公网守护脚本（参考副本）

这里的 `watchdog.ps1`、`start-public.cmd`、`build-travel.mjs`、`travel-site-embed.css` 是范连璟个人站 `flj520` 仓库外 `_trip-deploy/` 与 `me/_tools/` 的同步副本，实际运行在个人站目录下（脚本按 `_trip-deploy` 为 `$PSScriptRoot`、`dist/` 与 `me/` 同级来定位路径）：

- `watchdog.ps1`：每 25 秒检查本机 `127.0.0.1:8766/api/health` 与 Tunnelmole 公网 URL；后端挂了重启 `server.py`，隧道挂了重启 `node .../tunnelmole.js 8766`；拿到新公网地址后重建 `me/travel`、同步 `dist/travel` 并推送 GitHub Pages。已通过当前用户「启动」文件夹的 `TripAgentPublicWatchdog.lnk` 在登录时自动启动。
- `build-travel.mjs`：把 `trip-agent/01-AI旅行助手/06.源代码/trip-agent/web` 生成到个人站 `me/travel/`（注入 `config.js` 的公网 API 地址、站点返回胶囊与标题）。
- `start-public.cmd`：手动启动守护（隐藏窗口）。

完整说明见 `../公开部署与访客额度.md`。密钥路径固定从 `%USERPROFILE%\.trip-agent\{deepseek,amap}.key` 读取，脚本和仓库里不含密钥。
