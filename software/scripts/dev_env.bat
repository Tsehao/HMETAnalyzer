@echo off
setlocal
for %%I in ("%~dp0..") do set "HMET_SOFTWARE_ROOT=%%~fI"
for %%I in ("%HMET_SOFTWARE_ROOT%\..") do set "_HMET_PARENT_ROOT=%%~fI"
set "HMET_PROJECT_ROOT="
if exist "%_HMET_PARENT_ROOT%\AGENTS.md" set "HMET_PROJECT_ROOT=%_HMET_PARENT_ROOT%"
if exist "%_HMET_PARENT_ROOT%\docs\architecture\SOFTWARE_SCRIPTS_ORGANIZATION_PLAN.md" set "HMET_PROJECT_ROOT=%_HMET_PARENT_ROOT%"
if not defined HMET_PROJECT_ROOT set "HMET_PROJECT_ROOT=%HMET_SOFTWARE_ROOT%"
set "HMET_DEV_ROOT=%HMET_PROJECT_ROOT%\TMP\dev\software"

powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0dev_env_preflight.ps1" -ProjectRoot "%HMET_PROJECT_ROOT%" -ManagedRoot "%HMET_DEV_ROOT%"
if errorlevel 1 exit /b %ERRORLEVEL%

set "TEMP=%HMET_DEV_ROOT%\temp"
set "TMP=%HMET_DEV_ROOT%\temp"
set "TMPDIR=%HMET_DEV_ROOT%\temp"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONPYCACHEPREFIX=%HMET_DEV_ROOT%\cache\python"
set "XDG_CACHE_HOME=%HMET_DEV_ROOT%\cache\xdg"
set "MPLCONFIGDIR=%HMET_DEV_ROOT%\cache\matplotlib"
set "NUMBA_CACHE_DIR=%HMET_DEV_ROOT%\cache\numba"
set "JOBLIB_TEMP_FOLDER=%HMET_DEV_ROOT%\cache\joblib"
set "PIP_CACHE_DIR=%HMET_DEV_ROOT%\cache\pip"
set "PYINSTALLER_CONFIG_DIR=%HMET_DEV_ROOT%\cache\pyinstaller"
set "TORCH_HOME=%HMET_DEV_ROOT%\cache\torch"
set "TORCHINDUCTOR_CACHE_DIR=%HMET_DEV_ROOT%\cache\torchinductor"
set "TRITON_CACHE_DIR=%HMET_DEV_ROOT%\cache\triton"
set "CUPY_CACHE_DIR=%HMET_DEV_ROOT%\cache\cupy"
set "HF_HOME=%HMET_DEV_ROOT%\cache\huggingface"
set "HUGGINGFACE_HUB_CACHE=%HMET_DEV_ROOT%\cache\huggingface\hub"
set "TRANSFORMERS_CACHE=%HMET_DEV_ROOT%\cache\huggingface\transformers"
set "HMET_LOG_DIR=%HMET_DEV_ROOT%\logs"
set "HMET_DEV_BUILD_ROOT=%HMET_DEV_ROOT%\build"
set "HMET_DEV_DIST_ROOT=%HMET_DEV_ROOT%\dist"
set "HMET_DEV_PYTEST_CACHE=%HMET_DEV_ROOT%\cache\pytest"

call :find_python
if errorlevel 1 exit /b 1

"%HMET_PYTHON_EXE%" "%~dp0dev_env.py" %*
exit /b %ERRORLEVEL%

:find_python
rem Machine-specific interpreter: put "set HMET_PYTHON=..." in the git-ignored
rem scripts\dev_env.local.bat instead of hard-coding a path here.
if not defined HMET_PYTHON if exist "%~dp0dev_env.local.bat" call "%~dp0dev_env.local.bat"
if defined HMET_PYTHON (
    if exist "%HMET_PYTHON%" (
        set "HMET_PYTHON_EXE=%HMET_PYTHON%"
        exit /b 0
    )
    echo [ERROR] HMET_PYTHON does not exist: %HMET_PYTHON%
    exit /b 1
)

if defined CONDA_PREFIX if exist "%CONDA_PREFIX%\python.exe" (
    set "HMET_PYTHON_EXE=%CONDA_PREFIX%\python.exe"
    exit /b 0
)
if defined HMET_CONDA_ROOT if exist "%HMET_CONDA_ROOT%\envs\aoi_env\python.exe" (
    set "HMET_PYTHON_EXE=%HMET_CONDA_ROOT%\envs\aoi_env\python.exe"
    if exist "%HMET_CONDA_ROOT%\Scripts\activate.bat" call "%HMET_CONDA_ROOT%\Scripts\activate.bat" "%HMET_CONDA_ROOT%\envs\aoi_env"
    exit /b 0
)
if exist "%USERPROFILE%\Miniconda3\envs\aoi_env\python.exe" (
    set "HMET_PYTHON_EXE=%USERPROFILE%\Miniconda3\envs\aoi_env\python.exe"
    exit /b 0
)
if exist "%USERPROFILE%\Anaconda3\envs\aoi_env\python.exe" (
    set "HMET_PYTHON_EXE=%USERPROFILE%\Anaconda3\envs\aoi_env\python.exe"
    exit /b 0
)
for /f "delims=" %%P in ('where python 2^>nul') do (
    echo "%%P" | findstr /I "WindowsApps" >nul
    if errorlevel 1 (
        set "HMET_PYTHON_EXE=%%P"
        exit /b 0
    )
)
echo [ERROR] Python was not found. Set HMET_PYTHON or HMET_CONDA_ROOT for this process.
exit /b 1
