@echo off
setlocal
cd /d "%~dp0"

set "TASK_NAME=TVBot Studio Autostart"
set "LAUNCHER=%~dp0start_tvbot_gui.bat"

if /I "%~1"=="--remove" goto REMOVE
if /I "%~1"=="--status" goto STATUS

if not exist "%LAUNCHER%" (
  echo No se encontro start_tvbot_gui.bat.
  exit /b 1
)

echo Creando tarea programada de autoinicio...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $taskName='%TASK_NAME%'; $launcher='%LAUNCHER%'; $user=[System.Security.Principal.WindowsIdentity]::GetCurrent().Name; $action=New-ScheduledTaskAction -Execute 'cmd.exe' -Argument ('/c ""' + $launcher + '""'); $trigger=New-ScheduledTaskTrigger -AtLogOn; $principal=New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited; $settings=New-ScheduledTaskSettingsSet -StartWhenAvailable; Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description 'Inicio automatico de TVBot GUI al iniciar sesion.' -Force | Out-Null"
if errorlevel 1 (
  echo No se pudo crear la tarea programada.
  exit /b 1
)

echo Tarea creada: %TASK_NAME%
echo Se iniciara al entrar en Windows.
echo Para quitarla: install_tvbot_task_autostart.bat --remove
exit /b 0

:REMOVE
echo Eliminando tarea programada...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; Unregister-ScheduledTask -TaskName '%TASK_NAME%' -Confirm:$false"
if errorlevel 1 (
  echo No se pudo eliminar la tarea (o no existia).
  exit /b 1
)

echo Tarea eliminada: %TASK_NAME%
exit /b 0

:STATUS
schtasks /Query /TN "%TASK_NAME%" >nul 2>nul
if errorlevel 1 (
  echo Estado: no configurado.
  exit /b 1
)
echo Estado: configurado.
schtasks /Query /TN "%TASK_NAME%" /FO LIST /V
exit /b 0
