@echo off
setlocal
cd /d "%~dp0"

echo ======================================
echo   PC Screen Mirror - Inicio rapido
echo ======================================

echo [1/2] Verificando Python...
where python >nul 2>nul
if errorlevel 1 (
  echo Python no esta en PATH. Instala Python 3.10+ y activa "Add to PATH".
  pause
  exit /b 1
)

echo [2/2] Instalando dependencias (si falta algo)...
python -m pip install -r requirements.txt
if errorlevel 1 (
  echo No se pudieron instalar dependencias.
  pause
  exit /b 1
)

echo Iniciando transmision...
python stream_mirror.py --host 0.0.0.0 --port 8080 --fps 15 --quality 65 --max-width 1280 --max-height 720

echo Servidor detenido.
pause
