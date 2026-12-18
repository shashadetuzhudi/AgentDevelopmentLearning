@echo off
chcp 65001 >nul
cd /d "%~dp0.."
python "v8_评测\reset_env.py" --yes
echo.
pause