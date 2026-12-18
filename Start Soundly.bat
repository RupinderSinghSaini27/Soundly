@echo off
rem Double-click to start Soundly with no console window. Look for the coloured dot by the clock.
cd /d "%~dp0"
start "" ".venv\Scripts\pythonw.exe" soundly.py
