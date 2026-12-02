@echo off
rem Terminal-only setup; the MCP client starts the relay after registration.
setlocal
chcp 65001 >nul
cd /d "%~dp0"

echo.
echo   BAS Relay - automatic setup
echo   -----------------
echo.

if not exist "%~dp0start-setup.ps1" (
    echo   start-setup.ps1 is missing next to this file.
    echo   Unpack the whole release and run install.bat from that folder.
    echo.
    pause
    exit /b 1
)

where powershell.exe >nul 2>nul
if errorlevel 1 (
    echo   Windows PowerShell was not found.
    echo   This build of Windows cannot run the installer.
    echo.
    pause
    exit /b 1
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-setup.ps1" %*
set "RELAY_EXIT=%ERRORLEVEL%"

if not "%RELAY_EXIT%"=="0" (
    echo.
    echo   Setup stopped with code %RELAY_EXIT%.
    echo   Read the message above, then run install.bat again.
    echo.
    pause
    exit /b %RELAY_EXIT%
)

echo.
echo   Setup finished. Read the result above.
echo.
pause
exit /b 0
