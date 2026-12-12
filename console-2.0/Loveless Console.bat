@echo off
setlocal
cd /d "%~dp0"
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python 3 was not found. Install it from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^),
  echo or download the ready-to-run release from https://lovelessgaming.com/mods/
  pause
  exit /b 1
)
%PY% -m loveless_console %*
rem 0, 1, 2 = --check's clean / warnings / problems: close. 3 (the console could not do it) or anything else: keep the window open.
if not "%ERRORLEVEL%"=="0" if not "%ERRORLEVEL%"=="1" if not "%ERRORLEVEL%"=="2" pause
