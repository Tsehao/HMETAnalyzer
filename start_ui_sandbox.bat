@echo off
setlocal
set "DEV_ENV=%~dp0software\scripts\dev_env.bat"
if not exist "%DEV_ENV%" (
    echo [ERROR] Could not find dev_env.bat: %DEV_ENV%
    pause
    exit /b 1
)
call "%DEV_ENV%" sandbox --page welcome %*
if errorlevel 1 (
    echo.
    echo [ERROR] UI Sandbox exited with error code %ERRORLEVEL%.
    pause
    exit /b %ERRORLEVEL%
)
exit /b 0
