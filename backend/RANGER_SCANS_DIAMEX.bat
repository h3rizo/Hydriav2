@echo off
chcp 65001 >nul <nul
rem Double-cliquer, ou deposer le dossier des scans sur ce fichier.
python "%~dp0ranger_scans_diamex.py" %*
echo.
pause
