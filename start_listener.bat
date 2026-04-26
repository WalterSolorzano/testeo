@echo off
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo Python no esta en PATH. Instala Python 3.10+ y activa Add to PATH.
  pause
  exit /b 1
)

python bot_listener.py
if errorlevel 1 (
  echo El listener se cerro con error.
  pause
)
