@echo off
rem Runs Options Sizer from source (needs Python 3.10+). Most people should just use OptionsSizer.exe.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo First run: setting up...
  python -m venv .venv
  .venv\Scripts\python -m pip install -q -r requirements.txt
)
if /i "%1"=="demo" start "" .venv\Scripts\pythonw.exe demo_chain.py
start "" .venv\Scripts\pythonw.exe sizer.py
