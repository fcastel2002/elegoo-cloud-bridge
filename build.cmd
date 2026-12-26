@echo off
rem Builds the plugin with the Python that OrcaSlicer itself uses.
cd /d "%~dp0"
"%ProgramFiles%\OrcaSlicer\python\python.exe" -B scripts\build.py
pause
