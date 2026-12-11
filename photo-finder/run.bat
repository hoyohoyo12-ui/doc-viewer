@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 사진 대조 검색 서버를 시작합니다. 이 PC의 IP 주소:
ipconfig | findstr /i "IPv4"
echo 폰 브라우저에서 http://위IP:8000 으로 접속하세요. (끄려면 이 창을 닫기)
venv\Scripts\python app.py
pause
