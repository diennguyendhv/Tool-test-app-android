@echo off
chcp 65001 >nul
title Test cheo 12 tester - Tu dong chay 50 app
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

if exist "%~dp0TestCheo12.exe" (
    start "" "%~dp0TestCheo12.exe"
    exit /b
)

set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not exist "%PY%" set "PY=python"

echo ============================================================
echo   TOOL TEST CHEO 12 TESTER - TU DONG CHAY DU 50 APP
echo   1. Cam dien thoai vao may tinh bang cap USB
echo   2. Mo khoa man hinh dien thoai
echo   3. Tool se tu chay, du 50 app se tu dung lai
echo   Muon dung giua chung: bam dup DUNG_TOOL.bat
echo ============================================================
echo.

"%PY%" launcher.py %*

echo.
echo Da xong. Bam phim bat ky de dong cua so.
pause >nul
