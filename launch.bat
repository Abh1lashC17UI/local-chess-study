@echo off
setlocal
set "APP_DIR=%~dp0"
set "PYTHONW=%APP_DIR%.venv\Scripts\pythonw.exe"

if not exist "%PYTHONW%" (
    echo [Local Chess Study] Virtual environment not found:
    echo   "%PYTHONW%"
    echo Follow the setup instructions in README.md to create .venv first.
    pause
    exit /b 1
)

start "" "%PYTHONW%" -m chess_study %*
exit /b 0
