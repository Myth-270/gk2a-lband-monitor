@echo off
rem lrit-monitor launcher (Windows)
rem First run: creates .venv and installs. Then starts the web app and opens the browser.
rem If exactly one SDR is connected it starts receiving with your last settings;
rem otherwise pick the device in the page. Options pass through, e.g. start.bat --bias-tee
setlocal
cd /d "%~dp0"
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
%PY% --version >nul 2>nul || goto nopy
if exist .venv\Scripts\python.exe goto run
echo Setting up Python environment (first run takes a minute)...
%PY% -m venv .venv || goto nopy
.venv\Scripts\python -m pip install -q --upgrade pip
.venv\Scripts\python -m pip install -q -e ".[plots]" || goto fail
:run
where hackrf_transfer >nul 2>nul || echo note: hackrf_transfer not on PATH - install the HackRF tools, e.g. from PothosSDR
where rtl_sdr >nul 2>nul || echo note: rtl_sdr not on PATH - install the rtl-sdr tools and the WinUSB driver with Zadig
.venv\Scripts\python -m lritmon app --auto --open %*
pause
exit /b 0
:nopy
echo Python 3.9 or newer is needed: https://www.python.org/downloads/  (tick "Add python.exe to PATH")
pause
exit /b 1
:fail
echo Install failed. Delete the .venv folder and try again.
pause
exit /b 1
