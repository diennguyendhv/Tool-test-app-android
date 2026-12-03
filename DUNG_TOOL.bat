@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
set "DATA=%LOCALAPPDATA%\TestCheo12"
if not exist "%DATA%" mkdir "%DATA%"
echo stop>"%DATA%\STOP"
if exist "%DATA%\PAUSE" del "%DATA%\PAUSE"
echo Tool se dung sau khi xong app dang test.
timeout /t 5 >nul
