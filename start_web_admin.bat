@echo off
setlocal
cd /d "%~dp0"

echo ======================================
echo   TV Bot Web Admin (inicio rapido)
echo ======================================

where python >nul 2>nul
if errorlevel 1 (
  echo Python no esta en PATH. Instala Python 3.10+ y activa Add to PATH.
  exit /b 1
)

if not exist ".env" (
  if exist ".env.example" (
    copy ".env.example" ".env" >nul
    echo Se creo .env desde .env.example
  ) else (
    echo No existe .env ni .env.example
    exit /b 1
  )
)

call "%~dp0cleanup_orphan_server.bat" --quiet >nul 2>nul

echo Iniciando servidor en segundo plano...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath python -ArgumentList 'tvbot_server.py' -WorkingDirectory '%CD%' -WindowStyle Hidden" >nul 2>nul

echo Esperando servidor en http://127.0.0.1:8081 ...
set "UP=0"
for /L %%I in (1,1,20) do (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "try { $r=Invoke-WebRequest -Uri 'http://127.0.0.1:8081/api/state' -UseBasicParsing -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>nul
  if not errorlevel 1 (
    set "UP=1"
    goto :OPEN
  )
  >nul timeout /t 1
)

:OPEN
if "%UP%"=="1" (
  echo Servidor activo.
  start "" "http://127.0.0.1:8081/admin"
  echo Abierto: http://127.0.0.1:8081/admin
  echo Red local: http://192.168.1.5:8081/admin
  exit /b 0
)

echo No fue posible iniciar el servidor.
echo Prueba manual: .\start_tvbot.bat --console
exit /b 1
