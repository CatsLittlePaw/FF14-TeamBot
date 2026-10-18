@echo off
chcp 65001 >nul
title FF14 Recruit Bot
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8

echo Starting bot... (press Ctrl+C to stop)
echo.
".venv\Scripts\python.exe" bot.py

echo.
echo Bot stopped. Press any key to close this window.
pause >nul
