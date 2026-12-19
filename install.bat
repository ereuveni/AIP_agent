@echo off
setlocal
cd /d "%~dp0"
echo === AIP Chart Agent setup ===
where py >nul 2>nul
if errorlevel 1 (
  echo Python launcher not found. Install Python 3.11 or 3.12 from python.org.
  pause
  exit /b 1
)
py -3.11 -m venv .venv
if errorlevel 1 py -3.12 -m venv .venv
if errorlevel 1 (
  echo Could not create virtual environment. Install Python 3.11 or 3.12.
  pause
  exit /b 1
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m playwright install chromium
echo.
echo Setup complete.
echo Next: install Ollama from https://ollama.com/download/windows
echo Then run: ollama pull qwen3:14b
pause
