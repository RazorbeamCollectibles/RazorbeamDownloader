@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

set "PYTHON="
set "PYTHONW="
set "DESKTOP=%USERPROFILE%\Desktop"
if not exist "%DESKTOP%" set "DESKTOP=%CD%"
set "LAUNCH_LOG=%DESKTOP%\Razorbeam Downloader launch failure.txt"

echo Razorbeam Downloader launcher
echo Working directory: %CD%
echo AppData dependency directory: %LOCALAPPDATA%\RazorbeamCollectibles\RazorbeamDownloader\dependencies
echo.

where python >nul 2>nul
if not errorlevel 1 (
    echo Checking PATH python...
    python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
    if not errorlevel 1 (
        set "PYTHON=python"
        where pythonw >nul 2>nul
        if not errorlevel 1 (set "PYTHONW=pythonw") else (set "PYTHONW=python")
        goto :python_found
    )
)

if exist ".python\python.exe" (
    echo Checking bundled .python\python.exe...
    ".python\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
    if not errorlevel 1 (
        set "PYTHON=.python\python.exe"
        if exist ".python\pythonw.exe" (set "PYTHONW=.python\pythonw.exe") else (set "PYTHONW=.python\python.exe")
        goto :python_found
    )
)

if exist "python\python.exe" (
    echo Checking bundled python\python.exe...
    "python\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
    if not errorlevel 1 (
        set "PYTHON=python\python.exe"
        if exist "python\pythonw.exe" (set "PYTHONW=python\pythonw.exe") else (set "PYTHONW=python\python.exe")
        goto :python_found
    )
)

if exist "runtime\python\python.exe" (
    echo Checking bundled runtime\python\python.exe...
    "runtime\python\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
    if not errorlevel 1 (
        set "PYTHON=runtime\python\python.exe"
        if exist "runtime\python\pythonw.exe" (set "PYTHONW=runtime\python\pythonw.exe") else (set "PYTHONW=runtime\python\python.exe")
        goto :python_found
    )
)

where py >nul 2>nul
if not errorlevel 1 (
    echo Checking py launcher 3.11...
    py -3.11 -c "import sys" >nul 2>nul
    if not errorlevel 1 (
        set "PYTHON=py -3.11"
        where pyw >nul 2>nul
        if not errorlevel 1 (set "PYTHONW=pyw -3.11") else (set "PYTHONW=py -3.11")
        goto :python_found
    )
    echo Checking py launcher 3.12...
    py -3.12 -c "import sys" >nul 2>nul
    if not errorlevel 1 (
        set "PYTHON=py -3.12"
        where pyw >nul 2>nul
        if not errorlevel 1 (set "PYTHONW=pyw -3.12") else (set "PYTHONW=py -3.12")
        goto :python_found
    )
    echo Checking py launcher 3.13...
    py -3.13 -c "import sys" >nul 2>nul
    if not errorlevel 1 (
        set "PYTHON=py -3.13"
        where pyw >nul 2>nul
        if not errorlevel 1 (set "PYTHONW=pyw -3.13") else (set "PYTHONW=py -3.13")
        goto :python_found
    )
)

call :write_failure PYTHON_NOT_FOUND "Python 3.11 or newer was not found."
goto :failed

:python_found
echo Selected Python command: %PYTHON%
echo Selected windowed Python command: %PYTHONW%

for /f "usebackq delims=" %%I in (`%PYTHON% "scripts\runtime_stamp.py" path`) do set "RBD_RUNTIME_SITE=%%I"
if defined RBD_RUNTIME_SITE (
    echo Runtime package directory: %RBD_RUNTIME_SITE%
    set "PYTHONPATH=%RBD_RUNTIME_SITE%;%PYTHONPATH%"
)

%PYTHON% "scripts\runtime_stamp.py" check >nul 2>nul
if not errorlevel 1 goto :launch

%PYTHON% -c "import sys, site; print('Python executable:', sys.executable); print('Python version:', sys.version.replace(chr(10), ' ')); print('User site:', site.getusersitepackages()); print('sys.path[0]:', sys.path[0] if sys.path else '')"
if errorlevel 1 (
    call :write_failure PYTHON_INFO_FAILED "Selected Python failed while printing runtime information."
    goto :failed
)
echo.

echo Checking source-runtime packages...
%PYTHON% -c "import PySide6, requests, tomlkit, qtawesome, platformdirs; print('Runtime packages: already installed')"
if not errorlevel 1 goto :launch

echo Installing Razorbeam Downloader runtime packages with uv...
%PYTHON% "scripts\install_runtime.py"
if errorlevel 1 (
    call :write_failure RUNTIME_INSTALL_FAILED "Runtime package installation failed."
    goto :failed
)

%PYTHON% -c "import PySide6, requests, tomlkit, qtawesome, platformdirs; print('Runtime packages: verified')"
if errorlevel 1 (
    call :write_failure RUNTIME_VERIFY_FAILED "Runtime packages installed but import verification failed."
    goto :failed
)
%PYTHON% "scripts\runtime_stamp.py" write

echo Razorbeam Downloader will install downloaded dependencies to:
echo %LOCALAPPDATA%\RazorbeamCollectibles\RazorbeamDownloader\dependencies
echo.
echo Install complete! You may now close this window.

:launch
echo Launching Razorbeam Downloader...
start "" %PYTHONW% "app\app.py"
if errorlevel 1 (
    call :write_failure APP_LAUNCH_FAILED "Windows could not start the Razorbeam Downloader process."
    goto :failed
)
exit /b 0

:write_failure
set "FAIL_CODE=%~1"
set "FAIL_MESSAGE=%~2"
(
    echo Razorbeam Downloader launch failure
    echo ================================
    echo Error code: %FAIL_CODE%
    echo Message: %FAIL_MESSAGE%
    echo Time: %DATE% %TIME%
    echo Working directory: %CD%
    echo AppData dependency directory: %LOCALAPPDATA%\RazorbeamCollectibles\RazorbeamDownloader\dependencies
    echo Selected Python command: %PYTHON%
    echo Selected windowed Python command: %PYTHONW%
    echo.
    echo PATH:
    echo %PATH%
    echo.
    echo where python:
    where python 2^>^&1
    echo.
    echo where pythonw:
    where pythonw 2^>^&1
    echo.
    echo where py:
    where py 2^>^&1
    echo.
    echo where pyw:
    where pyw 2^>^&1
    echo.
    echo Python details:
    if defined PYTHON %PYTHON% -c "import sys, site; print('executable=', sys.executable); print('version=', sys.version.replace(chr(10), ' ')); print('user_site=', site.getusersitepackages())" 2^>^&1
    echo.
    echo uv details:
    if exist "%LOCALAPPDATA%\RazorbeamCollectibles\RazorbeamDownloader\dependencies\uv.exe" "%LOCALAPPDATA%\RazorbeamCollectibles\RazorbeamDownloader\dependencies\uv.exe" --version 2^>^&1
    echo Runtime package directory: %RBD_RUNTIME_SITE%
) > "%LAUNCH_LOG%"
echo.
echo Launch failed. Error code: %FAIL_CODE%
echo Wrote failure report to:
echo %LAUNCH_LOG%
exit /b 1

:failed
echo.
echo Press any key to continue...
pause >nul
exit /b 1
