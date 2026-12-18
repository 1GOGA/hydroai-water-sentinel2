@echo off
chcp 65001 >nul
setlocal
set "ROOT=%~dp0"
set "PORT=8085"
set "DRY=%~1"

echo ==============================================================
echo   HYDROAI · ПОИСК ВОДЫ SENTINEL-2 — порт %PORT%
echo ==============================================================

powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }"
if not errorlevel 1 goto :ALREADY_UP

set "CAN_SERVE=0"
if not exist "%ROOT%.venv\Scripts\python.exe" goto :CHK_SYS
"%ROOT%.venv\Scripts\python.exe" -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL" >nul 2>nul
if not errorlevel 1 set "CAN_SERVE=1"

:CHK_SYS
if "%CAN_SERVE%"=="1" goto :AFTER_CHK
set "PYTHONPATH=%ROOT%.pylibs;%ROOT%"
where python >nul 2>nul
if errorlevel 1 goto :CHK_PY3
python -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL" >nul 2>nul
if not errorlevel 1 set "CAN_SERVE=1"

:CHK_PY3
if "%CAN_SERVE%"=="1" goto :AFTER_CHK
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL" >nul 2>nul
    if not errorlevel 1 set "CAN_SERVE=1"
)

:CHK_QGIS
if "%CAN_SERVE%"=="1" goto :AFTER_CHK
call "%ROOT%run_py.cmd" -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL" >nul 2>nul
if not errorlevel 1 set "CAN_SERVE=1"

:AFTER_CHK
if /i not "%DRY%"=="--check" goto :START_OR_INSTALL
if "%CAN_SERVE%"=="1" (
    echo   [CHECK] Все зависимости для http://127.0.0.1:%PORT%/ найдены!
    exit /b 0
)
echo   [CHECK] Нужна установка зависимостей ^(Установить_Зависимости.cmd^).
exit /b 0

:START_OR_INSTALL
if "%CAN_SERVE%"=="1" goto :LAUNCH_SERVER
echo   Некоторые пакеты не установлены — запускаю автоустановку...
call "%ROOT%Установить_Зависимости.cmd" --nopause
if errorlevel 1 goto :OPEN_OFFLINE

:LAUNCH_SERVER
echo   Запускаю FastAPI сервер в отдельном окне...
start "HydroAI FastAPI" /min cmd /c call "%ROOT%run_service.cmd"

echo   Ожидаю готовности http://127.0.0.1:%PORT%/health ...
powershell -NoProfile -Command "$ok=$false; for($i=0;$i -lt 20;$i++){ try{ $r=Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 'http://127.0.0.1:%PORT%/health'; if($r.StatusCode -eq 200){ $ok=$true; break } }catch{}; Start-Sleep -Milliseconds 700 }; if($ok){ exit 0 }else{ exit 1 }"
if errorlevel 1 goto :OPEN_OFFLINE

start "" "http://127.0.0.1:%PORT%/"
echo   Открыто в браузере: http://127.0.0.1:%PORT%/
exit /b 0

:ALREADY_UP
echo   Сервер уже запущен на http://127.0.0.1:%PORT%/
if /i "%DRY%"=="--check" (
    echo   [CHECK] Порт %PORT% слушает, готов к открытию.
    exit /b 0
)
start "" "http://127.0.0.1:%PORT%/"
exit /b 0

:OPEN_OFFLINE
echo   [!] FastAPI не запустился — открываю локальный docs\index.html...
start "" "%ROOT%docs\index.html"
exit /b 0
