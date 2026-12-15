@echo off
setlocal
set "app=%~dp0..\dist"
if not exist "%app%\Hearts2Line.exe" set "app=%~dp0..\dist\Hearts2Line"
if not exist "%app%\Hearts2Line.exe" goto browser
start "" /D "%app%" "%app%\Hearts2Line.exe"
exit /b %errorlevel%
:browser
call "%~dp0reader.cmd"
exit /b %errorlevel%
