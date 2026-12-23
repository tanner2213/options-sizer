@echo off
rem Rebuilds OptionsSizer.exe from the source (needs Python 3.10+ installed).
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe python -m venv .venv
.venv\Scripts\python -m pip install -q -r requirements.txt pyinstaller
.venv\Scripts\python -m PyInstaller --noconfirm --clean --onefile --windowed --name OptionsSizer ^
  --icon app_icon.ico --add-data "app_icon.ico;." --collect-all winrt --exclude-module numpy sizer.py
copy /y dist\OptionsSizer.exe . >nul
echo.
echo Built OptionsSizer.exe
pause
