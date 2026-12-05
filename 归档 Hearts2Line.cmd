@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
call "%~dp0hearts2line_python.cmd"
if errorlevel 1 goto missing
if "%~1"=="" goto usage
"%HEARTS2LINE_PYTHON%" -B hearts2line_archive.py %*
exit /b %errorlevel%
:usage
"%HEARTS2LINE_PYTHON%" -B hearts2line_archive.py --help
pause
exit /b 0
:missing
echo 找不到可运行的 Python。请设置 HEARTS2LINE_PYTHON 为 python.exe 的完整路径。
exit /b 1
