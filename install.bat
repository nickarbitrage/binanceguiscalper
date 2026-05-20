@echo off
setlocal enableextensions

REM ===============================================
REM rascor — installer for Windows
REM Creates a local virtual environment in .venv and
REM installs all Python dependencies.
REM ===============================================

cd /d "%~dp0"

echo.
echo === rascor: searching for Python 3.11+ ===

set "PYEXE="

REM 1) Try the Python launcher with explicit minor versions.
where py >nul 2>nul
if %errorlevel% equ 0 (
    for %%V in (3.13 3.12 3.11) do (
        if not defined PYEXE (
            py -%%V --version >nul 2>nul
            if not errorlevel 1 set "PYEXE=py -%%V"
        )
    )
    if not defined PYEXE (
        py -3 --version >nul 2>nul
        if not errorlevel 1 set "PYEXE=py -3"
    )
)

REM 2) Fall back to plain "python" on PATH.
if not defined PYEXE (
    where python >nul 2>nul
    if %errorlevel% equ 0 set "PYEXE=python"
)

if not defined PYEXE (
    echo [ERROR] Python not found.
    echo Install Python 3.11+ from https://www.python.org/downloads/
    echo and check "Add python.exe to PATH" during installation.
    pause
    exit /b 1
)

echo Using interpreter: %PYEXE%

%PYEXE% -c "import sys; print('Python', sys.version.split()[0]); raise SystemExit(0 if sys.version_info >= (3,11) else 2)"
if errorlevel 2 (
    echo [ERROR] Python 3.11 or newer is required.
    pause
    exit /b 1
)

echo.
echo === rascor: creating .venv ===
if exist .venv\Scripts\python.exe (
    echo .venv already exists, reusing it.
) else (
    %PYEXE% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
)

call ".venv\Scripts\activate.bat"
if errorlevel 1 (
    echo [ERROR] Failed to activate .venv
    pause
    exit /b 1
)

echo.
echo === rascor: upgrading pip / wheel / setuptools ===
python -m pip install --upgrade pip wheel setuptools
if errorlevel 1 (
    echo [ERROR] pip upgrade failed.
    pause
    exit /b 1
)

echo.
echo === rascor: installing dependencies (this can take a few minutes) ===
python -m pip install -e .
if errorlevel 1 (
    echo [ERROR] dependency install failed.
    pause
    exit /b 1
)

echo.
echo ================================================
echo == DONE.  Run start.bat to launch rascor.     ==
echo ================================================
echo.
pause
endlocal
