@echo off
chcp 65001 >nul
rem 설정, 기기 목록, 지침서, 기록, ADB 키를 backups 폴더에 zip 하나로 백업한다. 러너가 떠 있어도 된다.
title 폰 자동화 백업
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo 가상환경이 없습니다. README의 "초기 설치"를 먼저 진행하세요.
    pause
    exit /b 1
)
set PYTHONUTF8=1
".venv\Scripts\python.exe" -m app.backup %*
pause
