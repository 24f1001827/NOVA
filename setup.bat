@echo off
title NOVA — Windows Installer
echo.
echo  ============================================
echo    NOVA — Personal AI Computer Agent Setup
echo  ============================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup_nova.ps1"
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo Setup encountered an error. Please review the message above.
    pause
    exit /b %ERRORLEVEL%
)
echo.
echo Setup complete! Launching NOVA...
pause
