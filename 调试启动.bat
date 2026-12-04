@echo off
chcp 65001 >nul
cd /d "%~dp0"
title LiveSub 调试模式
if not exist ".venv\Scripts\python.exe" goto noenv
".venv\Scripts\python.exe" "app.py"
echo.
echo   -------- 程序已退出，上面是全部输出 --------
pause
exit /b 0
:noenv
echo   [!] 没有找到运行环境，请先运行 install.bat
pause
exit /b 1
