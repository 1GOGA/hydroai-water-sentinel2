@echo off
chcp 65001 >nul
setlocal
set "ROOT=%~dp0"
set "OSGEO4W_ROOT="

for /d %%D in ("C:\Program Files\QGIS*") do (
    if exist "%%~fD\bin\python3.exe" set "OSGEO4W_ROOT=%%~fD"
)
if not defined OSGEO4W_ROOT (
    for /d %%D in ("C:\OSGeo4W*") do (
        if exist "%%~fD\bin\python3.exe" set "OSGEO4W_ROOT=%%~fD"
    )
)
if not defined OSGEO4W_ROOT (
    for /d %%D in ("%LOCALAPPDATA%\Programs\QGIS*") do (
        if exist "%%~fD\bin\python3.exe" set "OSGEO4W_ROOT=%%~fD"
    )
)
if not defined OSGEO4W_ROOT (
    if exist "C:\OSGeo4W64\bin\python3.exe" set "OSGEO4W_ROOT=C:\OSGeo4W64"
)
if not defined OSGEO4W_ROOT goto :NO_QGIS

set "PY_APP="
for /d %%P in ("%OSGEO4W_ROOT%\apps\Python3*") do (
    if exist "%%~fP\Lib\os.py" set "PY_APP=%%~fP"
)
if not defined PY_APP set "PY_APP=%OSGEO4W_ROOT%\apps\Python312"

set "PATH=%PY_APP%\Scripts;%OSGEO4W_ROOT%\bin;%PATH%"
set "PYTHONHOME=%PY_APP%"
set "GDAL_DATA=%OSGEO4W_ROOT%\apps\gdal\share\gdal"
set "PROJ_DATA=%OSGEO4W_ROOT%\share\proj"

set "EXTRA_LIBS="
if exist "%ROOT%.pylibs" set "EXTRA_LIBS=%ROOT%.pylibs;"
set "PYTHONPATH=%EXTRA_LIBS%%ROOT%"
set "PYTHONUTF8=1"
"%OSGEO4W_ROOT%\bin\python3.exe" %*
exit /b %errorlevel%

:NO_QGIS
echo [!] На этом компьютере не найден QGIS ^(искали в C:\Program Files\QGIS* и C:\OSGeo4W*^).
exit /b 1
