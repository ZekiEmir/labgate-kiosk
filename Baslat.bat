@echo off
setlocal
cd /d "%~dp0"

set "KIOSK_ENV="
for %%P in (
    "%USERPROFILE%\miniforge3\envs\kiosk-face"
    "%USERPROFILE%\miniconda3\envs\kiosk-face"
    "%USERPROFILE%\anaconda3\envs\kiosk-face"
    "%LOCALAPPDATA%\miniforge3\envs\kiosk-face"
    "%LOCALAPPDATA%\miniconda3\envs\kiosk-face"
    "%~dp0.venv"
) do (
    if not defined KIOSK_ENV (
        if exist "%%~P\python.exe" set "KIOSK_ENV=%%~P"
        if exist "%%~P\Scripts\python.exe" set "KIOSK_ENV=%%~P"
    )
)

set "PYTHON_EXE="
if defined KIOSK_ENV (
    if exist "%KIOSK_ENV%\python.exe" set "PYTHON_EXE=%KIOSK_ENV%\python.exe"
    if exist "%KIOSK_ENV%\Scripts\python.exe" set "PYTHON_EXE=%KIOSK_ENV%\Scripts\python.exe"
    set "PATH=%KIOSK_ENV%;%KIOSK_ENV%\Library\bin;%KIOSK_ENV%\Scripts;%PATH%"
    set "CONDA_PREFIX=%KIOSK_ENV%"
    set "DLL_SEARCH_MODIFICATION_ENABLE=1"
    set "PYTHONNOUSERSITE=1"
) else (
    for /f "delims=" %%I in ('where python 2^>nul') do if not defined PYTHON_EXE set "PYTHON_EXE=%%I"
)

if not defined PYTHON_EXE (
    echo Python ortami bulunamadi. Miniforge/Conda uzerinde "kiosk-face" ortamini veya .venv olusturun.
    pause
    exit /b 1
)

"%PYTHON_EXE%" app.py
if errorlevel 1 pause
endlocal
