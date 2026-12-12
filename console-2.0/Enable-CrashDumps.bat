@echo off
rem Makes Windows keep a small crash dump (minidump) when any program crashes, so the console can name the module
rem that crashed. Writes one registry key (Windows Error Reporting > LocalDumps). Undo: Enable-CrashDumps.bat off
setlocal
net session >nul 2>nul || (
  echo Asking for administrator rights ^(the setting lives under HKEY_LOCAL_MACHINE^)...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs"
  exit /b
)
set "KEY=HKLM\SOFTWARE\Microsoft\Windows\Windows Error Reporting\LocalDumps"
if /i "%~1"=="off" (
  reg delete "%KEY%" /f >nul 2>nul
  echo Crash dumps are off again.
  pause
  exit /b
)
reg add "%KEY%" /v DumpFolder /t REG_EXPAND_SZ /d "%%LOCALAPPDATA%%\CrashDumps" /f >nul
reg add "%KEY%" /v DumpType /t REG_DWORD /d 1 /f >nul
reg add "%KEY%" /v DumpCount /t REG_DWORD /d 10 /f >nul
echo Done. Windows now keeps the last 10 small crash dumps in %%LOCALAPPDATA%%\CrashDumps
echo ^(a few MB each^). Run "Enable-CrashDumps.bat off" to undo.
pause
