@echo off
setlocal
cd /d "%~dp0.."
chcp 65001 >nul
title Hearts2Line - 云端阅读
call "%~dp0hearts2line_python.cmd"
if errorlevel 1 goto missing
"%HEARTS2LINE_PYTHON%" -B "%~dp0..\src\hearts2line_cloud.py" --checks
if not errorlevel 1 exit /b 0
pause
exit /b 1
:missing
echo 找不到可运行的 Python。请设置 HEARTS2LINE_PYTHON 为 python.exe 的完整路径。
pause
exit /b 1
