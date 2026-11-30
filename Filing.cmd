@echo off
rem Double-click to open the guided filing menu (needs PowerShell 7: pwsh).
where pwsh >nul 2>nul || (echo PowerShell 7 (pwsh) is not installed or not on PATH. & pause & exit /b 1)
pwsh -NoLogo -ExecutionPolicy Bypass -File "%~dp0filing.ps1" menu
echo.
pause
