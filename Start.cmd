@echo off
setlocal
cd /d "%~dp0"
set "PYTHONPATH="
set "PYTHONHOME="
set "PYTHONNOUSERSITE=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONUTF8=1"
set "PATH=%USERPROFILE%\anaconda3\Library\bin;%USERPROFILE%\anaconda3;%PATH%"
if not exist "%USERPROFILE%\anaconda3\python.exe" goto missing
"%USERPROFILE%\anaconda3\python.exe" app.py
if errorlevel 1 pause
exit /b
:missing
echo This build expects your current Anaconda installation under %USERPROFILE%\anaconda3.
echo See START_HERE.txt for Python requirements.
pause
