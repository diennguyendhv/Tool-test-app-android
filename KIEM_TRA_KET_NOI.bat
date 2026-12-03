@echo off
chcp 65001 >nul
title Kiem tra ket noi dien thoai
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" launcher.py --check
echo.
pause
