@echo off
chcp 936 >nul
setlocal

rem ==============================================
rem  Embedding service (llama-server) - one click
rem  Port 8788 / minimized window / idempotent
rem ==============================================

set "BASE=%~dp0"
set "EXE=F:\AI\llama.cpp\cpu\llama-server.exe"
set "MODEL=F:\AI\models\Qwen3-Embedding-0.6B-Q8_0.gguf"
set "PORT=8788"

if not exist "%EXE%" (
  echo [x] llama-server not found: %EXE%
  pause & exit /b 1
)
if not exist "%MODEL%" (
  echo [x] model not found: %MODEL%
  pause & exit /b 1
)

netstat -ano | findstr /R /C:":%PORT% .*LISTENING" >nul
if not errorlevel 1 (
  echo [=] port %PORT% already listening - nothing to do
  echo     health: http://127.0.0.1:%PORT%/health
  echo     rebuild index: python common\tool_rag.py
  exit /b 0
)

echo [*] starting embedding service (window minimized; close it to stop)
echo     model: %MODEL%
echo     port : %PORT%

start "llama-embed-8788" /min "%EXE%" -m "%MODEL%" --embeddings --pooling last --embd-normalize 2 --host 127.0.0.1 --port %PORT% -c 8192 -b 8192 -ub 1024 -np 4

echo [*] waiting for readiness (max 60s) ...
set /a n=0
:wait
timeout /t 2 >nul
set /a n+=2
powershell -NoProfile -Command "try{(Invoke-WebRequest -Uri 'http://127.0.0.1:%PORT%/health' -TimeoutSec 2 -UseBasicParsing).StatusCode^|Out-Null;exit 0}catch{exit 1}" >nul 2>&1
if not errorlevel 1 (
  echo [OK] ready: http://127.0.0.1:%PORT%
  echo      next: python common\tool_rag.py   (rebuild tool index with real vectors)
  exit /b 0
)
if %n% GEQ 60 (
  echo [x] not ready in 60s - check the minimized llama-server window for errors
  exit /b 1
)
goto wait
