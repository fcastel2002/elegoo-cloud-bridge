@echo off
rem Runs the tests with the Python that OrcaSlicer itself uses.
cd /d "%~dp0"
set PYTHONPATH=src;tests
set PYTHONDONTWRITEBYTECODE=1
"%ProgramFiles%\OrcaSlicer\python\python.exe" -m unittest test_bridge test_plugin %*
