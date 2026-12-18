@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Python 3.12 is not installed or not on PATH. Install it from python.org and run this again.
  pause & exit /b 1
)
if not exist .venv (
  echo First run: creating a private Python environment...
  python -m venv .venv
  if errorlevel 1 ( echo Could not create the environment. & pause & exit /b 1 )
)
call .venv\Scripts\activate.bat
if not exist .venv\.installed (
  echo Installing packages, this takes a minute the first time...
  python -m pip install --quiet -r requirements.txt
  if errorlevel 1 ( echo Package install failed. & pause & exit /b 1 )
  echo ok> .venv\.installed
)
if not exist .env (
  echo No .env file yet. Copy .env.example to .env and fill it in by hand to run live checks. Demo mode works without it.
)
echo Starting the Compliance Agent. Keep this window open while you work.
python platform\studio.py --port 8123 --open
pause
