@echo off
chcp 65001 >nul
rem 대화 폴더를 골라 폰 도구 연결 설정(.mcp.json)을 써 준다. 러너가 떠 있어도 된다.
title 폰 자동화 대화 연결
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo 가상환경이 없습니다. README의 "초기 설치"를 먼저 진행하세요.
    pause
    exit /b 1
)
set PYTHONUTF8=1
".venv\Scripts\python.exe" -m app.link %*
pause
