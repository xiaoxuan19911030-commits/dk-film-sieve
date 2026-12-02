@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
powershell -STA -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup-desktop.ps1"
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
  echo.
  echo [提示] 配置或启动未完成（退出码 %EXIT_CODE%），请查看上方红色错误信息。
  pause
) else (
  echo.
  echo 按任意键关闭窗口...
  pause >nul
)
exit /b %EXIT_CODE%
