@echo off
chcp 65001 >nul
rem 자동화 러너를 시작한다. 이미 떠 있으면 아무것도 하지 않는다. 끝내려면 이 창을 닫는다.
title 폰 자동화 러너
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo 가상환경이 없습니다. MANUAL.md의 "처음 설치"를 먼저 진행하세요.
    pause
    exit /b 1
)
set PYTHONUTF8=1
".venv\Scripts\python.exe" -m app.supervise
pause
