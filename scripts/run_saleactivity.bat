@echo off
REM Scheduled saleactivity scraper — uses venv Python explicitly.
cd /d "%~dp0\.."
call .venv\Scripts\activate.bat
python run.py saleactivity 1>> logs\task_saleactivity.out.log 2>> logs\task_saleactivity.err.log