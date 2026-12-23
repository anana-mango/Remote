@echo off
setlocal
chcp 65001 >nul
set "PY=%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
if not exist "%PY%" (
  echo Python 3.10 was not found under LocalAppData. No changes were made.
  pause
  exit /b 1
)
"%PY%" -E -s -B -X utf8 "%~dp0launcher\launch.py"
set "RC=%ERRORLEVEL%"
echo.
echo 아무 키나 누르면 안내 창만 닫힙니다. 열린 Codex 앱은 그대로 유지됩니다.
pause >nul
exit /b %RC%
