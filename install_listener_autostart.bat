@echo off
setlocal
cd /d "%~dp0"

set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
set "TARGET=%~dp0start_listener.bat"
set "LINK=%STARTUP%\TVBot Listener.lnk"

if not exist "%TARGET%" (
  echo No se encontro start_listener.bat.
  pause
  exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -Command "$w=New-Object -ComObject WScript.Shell; $s=$w.CreateShortcut('%LINK%'); $s.TargetPath='cmd.exe'; $s.Arguments='/c \"%TARGET%\"'; $s.WorkingDirectory='%~dp0'; $s.IconLocation='%~dp0app_icon.ico'; $s.Save()"
if errorlevel 1 (
  echo No se pudo crear el acceso directo de inicio.
  pause
  exit /b 1
)

echo Inicio automatico configurado.
echo El listener se abrira al entrar en Windows.
pause
