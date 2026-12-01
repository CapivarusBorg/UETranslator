@echo off
rem Usage: traduzir-imagens.bat [profile] [backend]
rem Without a profile, uses the current uetl game. Without a backend, uses the profile's image translator.
setlocal
cd /d "%~dp0"
set "GAME=%~1"
set "BACKEND=%~2"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  set "PY=python"
  echo [warning] no .venv folder: using the system python ^(run "python -m venv .venv" and install the requirements^) 1>&2
)
set "GAME_ARGS="
set "BACKEND_ARGS="
if not "%BACKEND%"=="" set BACKEND_ARGS=--backend "%BACKEND%"
set "SHOWN=%BACKEND%"
if "%SHOWN%"=="" set "SHOWN=the profile's"
if not "%GAME%"=="" set GAME_ARGS=--game "%GAME%"
if "%GAME%"=="" (echo [uetl] Profile: the current game   backend: %SHOWN%) else (echo [uetl] Profile: %GAME%   backend: %SHOWN%)
echo [uetl] Keep the game open on the screen you want to translate.
echo [uetl] The script asks the mod for a scan, translates the textures and the cache is applied by itself.
echo [uetl] Ctrl+C stops the watcher.
"%PY%" uetl-images.py %GAME_ARGS% %BACKEND_ARGS% --watch --enable --scan
pause
