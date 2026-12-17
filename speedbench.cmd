@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m speedbench %*
) else (
    python -m speedbench %*
)
exit /b %errorlevel%
