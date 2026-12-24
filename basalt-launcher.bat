@echo off
setlocal
cd /d "%~dp0"

where uv >nul 2>nul
if errorlevel 1 (
    echo [ERROR] uv is required but was not found on PATH.
    echo Install uv on Windows PowerShell with:
    echo   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    echo Or with winget:
    echo   winget install --id=astral-sh.uv -e
    echo See README.md ^(Prerequisites: uv^) for details.
    pause
    exit /b 1
)

uv run python -m basalt_launcher %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] Basalt Launcher exited with code %EXIT_CODE%.
    pause
)
exit /b %EXIT_CODE%
