@echo off
cd /d "%~dp0"
set PY=py -3
py -3 --version >nul 2>&1 || set PY=python
%PY% --version >nul 2>&1
if errorlevel 1 (
  echo Python 3.9 or newer is needed. Get it from https://www.python.org/downloads/
  pause
  exit /b 1
)
%PY% -c "import numpy, PIL" >nul 2>&1 && %PY% -c "import s2r.bundle" >nul 2>&1
if errorlevel 1 (
  echo Installing numpy, pillow and zstandard for the first run...
  %PY% -m pip install --user -r requirements.txt
)
%PY% source2rbx.py
if errorlevel 1 pause
