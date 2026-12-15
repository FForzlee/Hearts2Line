@echo off
setlocal
cd /d "%~dp0.."
chcp 65001 >nul
title Hearts2Line - 专用窗口登录
call "%~dp0hearts2line_python.cmd"
if errorlevel 1 goto missing
"%HEARTS2LINE_PYTHON%" -B "%~dp0..\src\hearts2line_web_sync.py" login
if not errorlevel 1 exit /b 0
echo 登录窗口未正常结束，请查看上方提示。
pause
exit /b 1
:missing
echo 找不到可运行的 Python。请设置 HEARTS2LINE_PYTHON。
pause
exit /b 1
