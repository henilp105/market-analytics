@echo off
setlocal
title Market Lab - install
rem One-time install on Windows: a private Python environment, the libraries, then your own data and backtest (10-20 min).
rem Every step stops with a clear message instead of closing the window.
cd /d "%~dp0"
set PYTHONUTF8=1

if not exist "requirements.txt" goto :notextracted
if not exist "lab\setup.py" goto :notextracted

rem --- find a real Python 3.10+ (the "python" Microsoft Store shortcut is not one) ---
set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY=python"
if not defined PY python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY=python3"
if not defined PY goto :nopython
echo Using:
%PY% --version

echo.
echo [1/4] Creating the private Python environment (.venv)...
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "import sys" >nul 2>nul || rmdir /s /q ".venv"
)
if not exist ".venv\Scripts\python.exe" %PY% -m venv .venv
if not exist ".venv\Scripts\python.exe" goto :fail

echo.
echo [2/4] Installing the libraries (numpy, pandas, tzdata, requests)...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --upgrade pip
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto :fail

echo.
echo [3/4] Downloading price history and running the backtest (10-20 min, keep this window open)...
if not exist data mkdir data
".venv\Scripts\python.exe" -m lab.setup
if errorlevel 1 goto :fail

echo.
echo [4/4] Installed. Start it any time by double-clicking run.bat
echo.
pause
exit /b 0

:notextracted
echo.
echo  This folder is not complete. You probably opened install.bat from INSIDE the ZIP file.
echo  Right-click the ZIP, choose "Extract All", open the extracted folder and run install.bat there.
echo.
pause
exit /b 1

:nopython
echo.
echo  Python 3.10 or newer was not found.
echo  1. Install it free from https://www.python.org/downloads/
echo  2. In the installer, TICK "Add python.exe to PATH" at the bottom, then Install Now.
echo  3. Close this window and double-click install.bat again.
echo.
start "" https://www.python.org/downloads/
pause
exit /b 1

:fail
echo.
echo  The install stopped because of the error shown above.
echo  Check your internet connection and run install.bat again (it continues where it stopped).
echo  If it keeps failing, take a screenshot of this window and open an issue on GitHub.
echo.
pause
exit /b 1
