@echo off
setlocal
cd /d "%~dp0"
where git >nul 2>nul
if errorlevel 1 ( echo Git is not installed. Install Git for Windows and run this again. & pause & exit /b 1 )
echo Getting the latest version...
git pull --ff-only
if errorlevel 1 (
  echo Update stopped. You may have local changes to the shipped files. Ask for help; nothing was overwritten.
  pause & exit /b 1
)
if exist .venv\Scripts\activate.bat (
  call .venv\Scripts\activate.bat
  python -m pip install --quiet -r requirements.txt
)
echo Done. Close Studio if it is running, then run start.bat.
pause
