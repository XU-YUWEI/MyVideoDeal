@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PY=..\VideoLingo\WPy64-31001\python-3.10.0.amd64\python.exe
"%PY%" main.py
pause
