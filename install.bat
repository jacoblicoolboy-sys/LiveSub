@echo off
chcp 65001 >nul
cd /d "%~dp0"
title LiveSub 安装依赖
set "PYEXE="
if exist "python311\python.exe" set "PYEXE=python311\python.exe"
if not defined PYEXE where python >nul 2>nul && set "PYEXE=python"
if not defined PYEXE goto nopy
echo   使用解释器：%PYEXE%
if not exist ".venv\Scripts\python.exe" (
    echo   正在创建虚拟环境...
    %PYEXE% -m venv .venv
)
echo   正在安装依赖，首次约 300MB，请稍等...
".venv\Scripts\python.exe" -m pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
if errorlevel 1 goto fail
echo   安装完成，以后双击「启动实时字幕.bat」即可。
pause
exit /b 0
:fail
echo   [!] 安装失败，请检查网络后重试。
pause
exit /b 1
:nopy
echo   [!] 没找到 Python，请安装 Python 3.10+ 或把便携版放到 python311 目录。
pause
exit /b 1
