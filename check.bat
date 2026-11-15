@echo off
chcp 65001 >nul
rem 필요한 것들이 준비됐는지 점검한다. 러너가 떠 있는 동안 실행해도 된다.
title 폰 자동화 점검
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo 가상환경이 없습니다. MANUAL.md의 "처음 설치"를 먼저 진행하세요.
    pause
    exit /b 1
)
set PYTHONUTF8=1
".venv\Scripts\python.exe" -m app.check
pause
