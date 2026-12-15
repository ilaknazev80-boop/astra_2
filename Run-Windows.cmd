@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
title RIFT - Port 17
set "PORT=10000"
if exist ".venv\Scripts\python.exe" goto ready
py -3 -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>nul
if errorlevel 1 goto python
py -3 -m venv .venv
if errorlevel 1 goto problem
goto ready
:python
python -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>nul
if errorlevel 1 goto missing
python -m venv .venv
if errorlevel 1 goto problem
:ready
".venv\Scripts\python.exe" -c "import aiohttp" >nul 2>nul
if not errorlevel 1 goto play
echo Устанавливается aiohttp в папку игры. Для этого нужен интернет.
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto problem
:play
echo Не закрывай это окно во время игры. Для остановки нажми Ctrl+C.
".venv\Scripts\python.exe" server.py --open
if errorlevel 1 goto problem
exit /b
:missing
echo Нужен Python 3.11 или новее с python.org. При установке выбери Add Python to PATH.
pause
exit /b 1
:problem
echo Не удалось запустить игру. Проверь сообщения выше и убедись, что порт 10000 свободен.
pause
exit /b 1
