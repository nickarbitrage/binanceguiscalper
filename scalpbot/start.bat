@echo off
cd /d "%~dp0"
if not exist ".venv\" (
    echo Creating virtual environment...
    py -3.11 -m venv .venv
    call .venv\Scripts\activate.bat
    pip install -U pip setuptools wheel
    pip install -r requirements.txt
) else (
    call .venv\Scripts\activate.bat
)
python main.py
pause
