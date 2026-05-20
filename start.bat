@echo off
setlocal enableextensions
cd /d "%~dp0"

echo === scalpbot launcher ===

if not exist .venv\Scripts\python.exe (
    echo [ERROR] .venv not found.
    pause
    exit /b 1
)

echo Python: .venv\Scripts\python.exe
.venv\Scripts\python.exe --version

echo Checking numpy...
.venv\Scripts\python.exe -c "import numpy; print('numpy OK:', numpy.__version__)"
if errorlevel 1 (
    echo [ERROR] numpy not found. Installing...
    .venv\Scripts\python.exe -m pip install numpy pyqtgraph
)

echo Starting scalpbot...
.venv\Scripts\python.exe scalpbot\main.py
set RC=%errorlevel%

if not "%RC%"=="0" (
    echo scalpbot exited with code %RC%
    pause
)

endlocal
