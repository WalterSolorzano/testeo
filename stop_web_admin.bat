@echo off
setlocal
cd /d "%~dp0"

echo ======================================
echo   TV Bot Web Admin (detener)
echo ======================================

echo Intentando apagar por API local...
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-WebRequest -Uri 'http://127.0.0.1:8081/api/control/shutdown' -Method POST -UseBasicParsing -TimeoutSec 3 | Out-Null; exit 0 } catch { exit 1 }" >nul 2>nul

>nul timeout /t 1
call "%~dp0cleanup_orphan_server.bat" --quiet >nul 2>nul

echo Servicio detenido (si estaba activo).
exit /b 0
