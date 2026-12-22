@echo off
setlocal
if not "%~1"=="" goto cli
start "" "%SystemRoot%\System32\wscript.exe" "%~dp0Start-CampusNetKit.vbs"
if errorlevel 1 goto cli
exit /b 0
:cli
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
pushd "%~dp0" || exit /b 1
set "runner="
py -3 -c "import sys; sys.exit(sys.version_info < (3,8))" >nul 2>&1
if not errorlevel 1 set "runner=py -3"
if defined runner goto run
python -c "import sys; sys.exit(sys.version_info < (3,8))" >nul 2>&1
if not errorlevel 1 set "runner=python"
if defined runner goto run
echo Python 3.8 or newer is required. Install Python or check PATH.
set "rc=1"
goto finish
:run
%runner% -X utf8 campus_netkit.py %*
set "rc=%errorlevel%"
:finish
popd
if "%rc%"=="0" exit /b 0
if defined CNK_BACKGROUND exit /b %rc%
echo CampusNetKit returned error %rc%.
pause
exit /b %rc%
