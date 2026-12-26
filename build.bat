@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

REM ============================================================
REM  Build script: single-file EXE (PyInstaller)
REM  Output: dist\<exe>
REM ============================================================

set "VENV=%~dp0.venv"
set "VPY=%VENV%\Scripts\python.exe"

if not exist "%VPY%" (
    echo [1/3] create venv and install dependencies ...
    python -m venv "%VENV%"
    "%VPY%" -m pip install --upgrade pip wheel
    "%VPY%" -m pip install -r "%~dp0requirements.txt"
    "%VPY%" -m pip install pywebview pythonnet pyinstaller
) else (
    echo [1/3] venv exists, ensure build deps ...
    "%VPY%" -m pip install --quiet pyinstaller
)

echo [2/3] running PyInstaller ...
"%VPY%" -m PyInstaller "odor_app.spec" --distpath "%~dp0dist" --workpath "%~dp0build" --noconfirm --clean
if errorlevel 1 goto :fail

echo [3/3] cleanup __pycache__ ...
for /d /r "%~dp0" %%d in (__pycache__) do @if exist "%%d" rd /s /q "%%d"

echo.
echo DONE. Output: dist\
exit /b 0

:fail
echo.
echo BUILD FAILED.
exit /b 1
