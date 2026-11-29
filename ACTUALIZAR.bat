@echo off
title Actualizar descargador
cd /d "%~dp0"
set "PY=python"
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
echo Actualizando yt-dlp (las webs cambian a menudo; si algo deja de bajar, ejecuta esto)...
"%PY%" -m pip install -U "yt-dlp[default]"
echo.
echo Listo.
pause
