@echo off
chcp 65001 >nul
title Trip Agent 本地服务
cd /d "%~dp0"
set "TRIP_AGENT_KEY_FILE=%USERPROFILE%\.trip-agent\deepseek.key"
if not exist "%TRIP_AGENT_KEY_FILE%" (
  echo [提示] 未找到本地 Key 文件，将使用演示样例模式。
  set "TRIP_AGENT_KEY_FILE="
) else (
  echo [OK] 使用本机 DeepSeek Key 启动。
)
start "" /b powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:8765/demo.html'"
echo 正在启动 Trip Agent，地址: http://127.0.0.1:8765/demo.html
echo 按 Ctrl+C 停止服务；关闭本窗口也会停止服务。
python "01-AI旅行助手\06.源代码\trip-agent\server.py"
pause