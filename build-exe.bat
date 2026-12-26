@echo off
rem Builds UETranslator.exe (no console) and copies it to release\, with the uetl-ui-files\ folder.
rem The .exe needs the folder next to it. release\ is ignored by git and carries over from one build to
rem the next: the uetl.config.json, profiles\ and models\ that the .exe creates there stay put.
setlocal
cd /d "%~dp0"

rem Uses the project's local virtual environment, avoiding optional packages from the global Python.
rem Python 3.10: the small libraries of vendor\ are made for it.
set "BUILD_ENV=%~dp0.venv"
set "BUILD_PYTHON=%BUILD_ENV%\Scripts\python.exe"
if not exist "%BUILD_PYTHON%" (
  py -3.10 -m venv "%BUILD_ENV%" || goto :erro
)

rem The exact versions uetl was tested with (requirements-lock.txt).
"%BUILD_PYTHON%" -m pip install --quiet -r requirements-lock.txt || goto :erro

rem What goes into the .exe (and what is left out) is in uetl-ui.spec.
"%BUILD_PYTHON%" -m PyInstaller --noconfirm --clean uetl-ui.spec || goto :erro

if not exist "release" mkdir "release" || goto :erro
rem The .exe first: if the app is open, the copy fails here and the folder stays as it was
rem (a new .exe with the old folder, or the other way around, does not start).
copy /y "dist\UETranslator\UETranslator.exe" "release\UETranslator.exe" >nul 2>&1
if errorlevel 1 goto :em_uso
rem /MIR makes the folder identical to the build's (deletes what is left over from an earlier
rem build). Only uetl-ui-files\ is mirrored: the config, profiles and models next to the .exe
rem are not touched.
robocopy "dist\UETranslator\uetl-ui-files" "release\uetl-ui-files" /MIR /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto :em_uso
echo.
echo [ok] release\UETranslator.exe and release\uetl-ui-files\ ^(and in dist\UETranslator\^)
goto :fim

:em_uso
echo.
echo [warning] release\UETranslator.exe is in use ^(the app or a "Play translated" session is open^).
echo           Close UETranslator and run this .bat again, or copy the contents of dist\UETranslator\ to release\.
echo           The new version is already built in dist\UETranslator\
goto :fim

:erro
echo [error] build failed
exit /b 1

:fim
endlocal
