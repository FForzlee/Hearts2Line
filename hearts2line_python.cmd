@echo off
set "PYTHONIOENCODING=utf-8"
if not defined HEARTS2LINE_HOME set "HEARTS2LINE_HOME=%LOCALAPPDATA%\Hearts2Line"
if defined HEARTS2LINE_PYTHON goto check
for /f "usebackq delims=" %%P in (`powershell.exe -NoProfile -Command "Get-AppxPackage '*CodexPrimaryRuntime*' | Sort-Object Version -Descending | ForEach-Object { Join-Path $_.InstallLocation 'dependencies\python\python.exe' } | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1"`) do set "HEARTS2LINE_PYTHON=%%P"
if not defined HEARTS2LINE_PYTHON for /d %%R in ("%ProgramFiles%\WindowsApps\OpenAI.CodexPrimaryRuntime*") do if exist "%%~fR\dependencies\python\python.exe" set "HEARTS2LINE_PYTHON=%%~fR\dependencies\python\python.exe"
if not defined HEARTS2LINE_PYTHON set "HEARTS2LINE_PYTHON=python"
:check
"%HEARTS2LINE_PYTHON%" -c "import sqlite3; print('H2L_READY')" 2>nul | findstr /x "H2L_READY" >nul
exit /b %errorlevel%
