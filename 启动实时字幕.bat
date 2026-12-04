@echo off
chcp 65001 >nul
cd /d "%~dp0"
title LiveSub 实时字幕
if not exist ".venv\Scripts\pythonw.exe" goto noenv
start "" ".venv\Scripts\pythonw.exe" "app.py"
exit /b 0
:noenv
echo.
echo   [!] 没有找到运行环境 .venv
echo       请先双击 install.bat 安装依赖
echo.
pause
exit /b 1
