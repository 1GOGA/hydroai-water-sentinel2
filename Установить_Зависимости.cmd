@echo off
chcp 65001 >nul
setlocal EnableExtensions
set "ROOT=%~dp0"
set "NOPAUSE=0"
if /i "%~1"=="--nopause" set "NOPAUSE=1"

echo ==============================================================
echo   HYDROAI · АВТОМАТИЧЕСКАЯ УСТАНОВКА ЗАВИСИМОСТЕЙ
echo ==============================================================
echo.

if not exist "%ROOT%.venv\Scripts\python.exe" goto :CHECK_SYS_PY
"%ROOT%.venv\Scripts\python.exe" -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL" >nul 2>nul
if errorlevel 1 goto :CHECK_SYS_PY
echo [OK] Все зависимости уже готовы в "%ROOT%.venv".
goto :SUCCESS

:CHECK_SYS_PY
set "SYS_PY="
where python >nul 2>nul
if errorlevel 1 goto :TRY_PY_LAUNCHER
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul
if not errorlevel 1 set "SYS_PY=python"

:TRY_PY_LAUNCHER
if defined SYS_PY goto :USE_STANDALONE_PY
where py >nul 2>nul
if errorlevel 1 goto :TRY_LOCAL_DIRS
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul
if not errorlevel 1 set "SYS_PY=py -3"

:TRY_LOCAL_DIRS
if defined SYS_PY goto :USE_STANDALONE_PY
for /f "delims=" %%P in ('dir /b /a:d "%LOCALAPPDATA%\Programs\Python\Python3*" 2^>nul') do (
    if exist "%LOCALAPPDATA%\Programs\Python\%%P\python.exe" set "SYS_PY=%LOCALAPPDATA%\Programs\Python\%%P\python.exe"
)
if defined SYS_PY goto :USE_STANDALONE_PY
for /f "delims=" %%P in ('dir /b /a:d "C:\Python3*" 2^>nul') do (
    if exist "C:\%%P\python.exe" set "SYS_PY=C:\%%P\python.exe"
)
if defined SYS_PY goto :USE_STANDALONE_PY
goto :TRY_QGIS_PY

:USE_STANDALONE_PY
echo [1/3] Найден Python: %SYS_PY%
"%SYS_PY%" -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL" >nul 2>nul
if not errorlevel 1 (
    echo [OK] Все зависимости уже установлены в системном Python.
    goto :SUCCESS
)
if /i "%SYS_PY%"=="py -3" (
    py -3 -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL" >nul 2>nul
    if not errorlevel 1 (
        echo [OK] Все зависимости уже установлены в Python ^(py -3^).
        goto :SUCCESS
    )
)

if exist "%ROOT%.venv\Scripts\python.exe" goto :INSTALL_VENV
echo [2/3] Создаю локальное виртуальное окружение .venv ...
if /i "%SYS_PY%"=="py -3" (
    py -3 -m venv "%ROOT%.venv" >nul 2>nul
) else (
    "%SYS_PY%" -m venv "%ROOT%.venv" >nul 2>nul
)

:INSTALL_VENV
if not exist "%ROOT%.venv\Scripts\python.exe" goto :FALLBACK_PYLIBS
echo [3/3] Устанавливаю пакеты для веб-сервера и ИИ в .venv ...
"%ROOT%.venv\Scripts\python.exe" -m pip --version >nul 2>nul
if errorlevel 1 "%ROOT%.venv\Scripts\python.exe" -m ensurepip --default-pip >nul 2>nul
"%ROOT%.venv\Scripts\python.exe" -m pip install --upgrade pip --prefer-binary
"%ROOT%.venv\Scripts\python.exe" -m pip install --prefer-binary -r "%ROOT%requirements_web.txt"
"%ROOT%.venv\Scripts\python.exe" -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL; print('[OK] Пакеты готовы в .venv')"
if not errorlevel 1 goto :SUCCESS

:FALLBACK_PYLIBS
echo [2/3] Пробую локальную папку .pylibs ...
if not exist "%ROOT%.pylibs" mkdir "%ROOT%.pylibs"
if /i "%SYS_PY%"=="py -3" (
    py -3 -m pip install --prefer-binary --target "%ROOT%.pylibs" -r "%ROOT%requirements_web.txt"
) else (
    "%SYS_PY%" -m pip install --prefer-binary --target "%ROOT%.pylibs" -r "%ROOT%requirements_web.txt"
)
set "PYTHONPATH=%ROOT%.pylibs;%ROOT%"
if /i "%SYS_PY%"=="py -3" (
    py -3 -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL; print('[OK] Пакеты готовы в .pylibs')"
) else (
    "%SYS_PY%" -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL; print('[OK] Пакеты готовы в .pylibs')"
)
if not errorlevel 1 goto :SUCCESS
goto :INSTALL_FAILED

:TRY_QGIS_PY
echo [1/3] Системный Python не найден. Ищу Python внутри любого QGIS...
call "%ROOT%run_py.cmd" -c "import sys; print('[1/3] Найден QGIS Python:', sys.version.split()[0])"
if errorlevel 1 goto :NO_PYTHON

call "%ROOT%run_py.cmd" -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL" >nul 2>nul
if not errorlevel 1 (
    echo [OK] Все пакеты уже доступны в QGIS / .pylibs.
    goto :SUCCESS
)

echo [2/3] Устанавливаю fastapi, uvicorn и зависимости в локальную папку .pylibs ...
if not exist "%ROOT%.pylibs" mkdir "%ROOT%.pylibs"
call "%ROOT%run_py.cmd" -m pip --version >nul 2>nul
if errorlevel 1 call "%ROOT%run_py.cmd" -m ensurepip --default-pip >nul 2>nul
call "%ROOT%run_py.cmd" -m pip install --prefer-binary --target "%ROOT%.pylibs" -r "%ROOT%requirements_web.txt"
if errorlevel 1 goto :INSTALL_FAILED

echo [3/3] Проверяю импорт всех библиотек...
call "%ROOT%run_py.cmd" -c "import fastapi, uvicorn, multipart, numpy, scipy, PIL; print('[OK] Библиотеки успешно установлены!')"
if not errorlevel 1 goto :SUCCESS
goto :INSTALL_FAILED

:NO_PYTHON
echo.
echo [!] На компьютере не найдены ни Python 3, ни QGIS.
echo     1. Скачайте Python 3.12 с официального сайта: https://www.python.org/downloads/
echo     2. В установщике ОБЯЗАТЕЛЬНО поставьте галочку "Add python.exe to PATH".
echo     3. После установки запустите 01_УСТАНОВИТЬ_ЗАВИСИМОСТИ.cmd ещё раз.
if "%NOPAUSE%"=="0" pause
exit /b 1

:INSTALL_FAILED
echo.
echo [!] Ошибка установки библиотек. Проверьте доступ в интернет и запустите ещё раз.
if "%NOPAUSE%"=="0" pause
exit /b 1

:SUCCESS
echo.
echo Готово! Теперь можно запускать сайт файлом 02_ЗАПУСТИТЬ_САЙТ.cmd
if "%NOPAUSE%"=="0" pause
exit /b 0
