@echo off
chcp 65001 >nul
setlocal
set "ROOT=%~dp0"
cd /d "%ROOT%"
set "PYTHONUTF8=1"

:TRY_LAUNCH
if not exist "%ROOT%.venv\Scripts\python.exe" goto :TRY_SYS_PY
"%ROOT%.venv\Scripts\python.exe" -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL" >nul 2>nul
if errorlevel 1 goto :TRY_SYS_PY
echo Запуск FastAPI через .venv на http://127.0.0.1:8085 ...
"%ROOT%.venv\Scripts\python.exe" -m uvicorn service.app:app --host 127.0.0.1 --port 8085
exit /b %errorlevel%

:TRY_SYS_PY
set "PYTHONPATH=%ROOT%.pylibs;%ROOT%"
where python >nul 2>nul
if errorlevel 1 goto :TRY_PY3
python -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL" >nul 2>nul
if errorlevel 1 goto :TRY_PY3
echo Запуск FastAPI через системный Python на http://127.0.0.1:8085 ...
python -m uvicorn service.app:app --host 127.0.0.1 --port 8085
exit /b %errorlevel%

:TRY_PY3
where py >nul 2>nul
if errorlevel 1 goto :TRY_QGIS
py -3 -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL" >nul 2>nul
if errorlevel 1 goto :TRY_QGIS
echo Запуск FastAPI через py -3 на http://127.0.0.1:8085 ...
py -3 -m uvicorn service.app:app --host 127.0.0.1 --port 8085
exit /b %errorlevel%

:TRY_QGIS
call "%ROOT%run_py.cmd" -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL" >nul 2>nul
if errorlevel 1 goto :DO_INSTALL
echo Запуск FastAPI через QGIS Python на http://127.0.0.1:8085 ...
call "%ROOT%run_py.cmd" -m uvicorn service.app:app --host 127.0.0.1 --port 8085
exit /b %errorlevel%

:DO_INSTALL
if defined TRIED_INSTALL goto :NO_DEPS
set "TRIED_INSTALL=1"
echo [*] Не хватает библиотек для сервера — запускаю автоустановку...
call "%ROOT%Установить_Зависимости.cmd" --nopause
if not errorlevel 1 goto :TRY_LAUNCH

:NO_DEPS
echo.
echo [!] Не удалось запустить FastAPI. Запустите 01_УСТАНОВИТЬ_ЗАВИСИМОСТИ.cmd чтобы увидеть причину.
pause
exit /b 1
