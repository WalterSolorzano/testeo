
@echo off
setlocal
cd /d "%~dp0"

call "%~dp0cleanup_orphan_server.bat"

echo ======================================
echo   Telegram TV Bot + URL fija TV
echo ======================================
echo Consejo: si quieres activar el servicio desde Telegram, usa start_listener.bat.

echo [1/3] Verificando Python...
where python >nul 2>nul
if errorlevel 1 (
  echo Python no esta en PATH. Instala Python 3.10+ y activa "Add to PATH".
  pause
  exit /b 1
)

echo [2/3] Instalando dependencias...
python -m pip install -r requirements.txt
if errorlevel 1 (
  echo No se pudieron instalar dependencias.
  pause
  exit /b 1
)

if not exist ".env" (
  echo [3/3] Creando .env desde plantilla...
  copy ".env.example" ".env" >nul
  echo.
  echo Edita .env y coloca TELEGRAM_BOT_TOKEN antes de continuar.
  pause
  exit /b 1
)

if /I "%~1"=="--console" goto START_CONSOLE

echo [3/3] Abriendo interfaz grafica...
pythonw tvbot_gui.py
if errorlevel 1 (
  echo No se pudo abrir la interfaz grafica. Iniciando modo consola...
  python tvbot_server.py
  echo Servicio detenido.
  pause
)
exit /b 0

:START_CONSOLE
echo [3/3] Iniciando servidor y bot (modo consola)...
python tvbot_server.py

echo Servicio detenido.
pause
