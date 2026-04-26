@echo off
setlocal
cd /d "%~dp0"

set "QUIET=0"
if /I "%~1"=="--quiet" set "QUIET=1"

set "RESULT="
for /f "usebackq delims=" %%R in (`powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0cleanup_orphan_server.ps1"`) do set "RESULT=%%R"

for /f "tokens=* delims= " %%A in ("%RESULT%") do set "RESULT=%%A"

if "%QUIET%"=="0" (
  if "%RESULT%"=="" set "RESULT=killed:none"
  if /I "%RESULT%"=="killed:none" (
    echo [orphan-cleanup] No habia servicio huertano en el puerto 8081.
  ) else (
    echo [orphan-cleanup] Servicio anterior detenido: %RESULT%
  )
)

if exist "tvbot_server.pid" del /q "tvbot_server.pid" >nul 2>nul

exit /b 0
