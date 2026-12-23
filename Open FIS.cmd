@echo off
setlocal
cd /d "%~dp0"
set "FIS_PYTHON=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not exist "%FIS_PYTHON%" set "FIS_PYTHON=python.exe"
"%FIS_PYTHON%" -m fis dashboard --open
if errorlevel 1 pause
