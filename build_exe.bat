@echo off
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo Python no esta en PATH.
  pause
  exit /b 1
)

python -m pip install -r requirements.txt
python -m pip install pyinstaller pystray
python build_icon.py

pyinstaller --noconfirm --clean --onefile --windowed --name "TVBotStudio" --icon app_icon.ico tvbot_gui.py
if errorlevel 1 (
  echo Fallo el build.
  pause
  exit /b 1
)

echo EXE creado en dist\TVBotStudio.exe
pause
