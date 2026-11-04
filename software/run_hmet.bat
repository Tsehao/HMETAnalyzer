@echo off
setlocal
rem Source launcher: dev_env.bat validates and exports project TMP paths before
rem its Python interpreter starts. Frozen releases keep their per-user paths.
call "%~dp0scripts\dev_env.bat" app %*
set "HMET_EXIT_CODE=%ERRORLEVEL%"
if not "%HMET_EXIT_CODE%"=="0" goto failed
exit /b 0

:failed
if not defined HMET_EXIT_CODE set "HMET_EXIT_CODE=1"
echo.
echo [ERROR] HMET could not start. Review the messages above.
pause
exit /b %HMET_EXIT_CODE%
