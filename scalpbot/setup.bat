@echo off
cd /d "%~dp0"
echo Creating virtual environment...
py -3.11 -m venv .venv
call .venv\Scripts\activate.bat
pip install -U pip setuptools wheel
pip install -r requirements.txt
echo.
echo Setup complete! Run start.bat to launch the bot.
pause
