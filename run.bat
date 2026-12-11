@echo off
cd /d "%~dp0"
python voice_control.py
if errorlevel 1 pause
