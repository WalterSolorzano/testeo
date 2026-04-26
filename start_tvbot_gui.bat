@echo off
setlocal
cd /d "%~dp0"

call "%~dp0cleanup_orphan_server.bat" --quiet

where python >nul 2>nul
if errorlevel 1 (
  echo Python no esta en PATH. Instala Python 3.10+ y activa Add to PATH.
  pause
  exit /b 1
)

if exist "dist\TVBotStudio.exe" (
  start "" "dist\TVBotStudio.exe"
  exit /b 0
)

pythonw tvbot_gui.py
if errorlevel 1 (
  echo No se pudo abrir la interfaz grafica.
  pause
)
