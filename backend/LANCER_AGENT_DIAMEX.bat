@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ========================================
echo DiameX Local Agent
Echo ========================================
echo.

python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=2)" >nul 2>&1
if not errorlevel 1 (
    echo Un agent DiameX utilise deja le port 8765.
    echo Gardez la fenetre de l'agent deja ouvert et fermez celle-ci.
    pause
    exit /b 0
)

echo Lancement de l'agent local...
echo Les scans TIFF seront convertis en PDF pour l'ouverture locale et l'upload web.
python diamex_local_agent.py

echo.
echo Agent arrete.
pause
