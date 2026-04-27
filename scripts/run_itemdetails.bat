@echo off
REM Scheduled itemdetails scraper — uses venv Python explicitly.
cd /d "%~dp0\.."
call .venv\Scripts\activate.bat
python run.py itemdetails 1>> logs\task_itemdetails.out.log 2>> logs\task_itemdetails.err.log