@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul || (echo Python 3.10 이상이 필요합니다. https://www.python.org 에서 설치하세요 ^(설치 시 "Add python.exe to PATH" 체크^).& pause & exit /b 1)
if not exist venv python -m venv venv
venv\Scripts\python -m pip install -r requirements.txt
if not exist config.json copy config.example.json config.json
echo.
echo [선택] 글자(OCR) 보조 비교를 쓰려면 Tesseract(한글 포함)를 별도로 설치하세요. README.md 참고.
echo 설치 완료. config.json 의 folders 를 실제 공유폴더 경로로 고친 뒤 run.bat 을 실행하세요.
notepad config.json
pause
