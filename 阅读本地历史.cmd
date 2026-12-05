@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
echo Hearts2Line - 本地历史
call "%~dp0hearts2line_python.cmd"
if errorlevel 1 goto missing
"%HEARTS2LINE_PYTHON%" -B hearts2line_sync.py read --database "%HEARTS2LINE_HOME%\timeline.sqlite"
if errorlevel 1 echo 读取失败，请查看上面的错误信息。
goto end
:missing
echo 找不到可运行的 Python。请设置 HEARTS2LINE_PYTHON 为 python.exe 的完整路径。
:end
echo.
pause
