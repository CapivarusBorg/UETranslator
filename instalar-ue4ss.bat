@echo off
rem Installs UE4SS + the uetl_translator mod into the game. Close the game first.
setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  set "PY=python"
  echo [warning] no .venv folder: using the system python ^(run "python -m venv .venv" and install the requirements^) 1>&2
)
"%PY%" uetl.py install
pause
