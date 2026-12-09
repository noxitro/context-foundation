@echo off
rem Open the search page in the browser. Double-click to run; close this window (or press Ctrl+C) to stop it.
rem It runs through ctxf.py, which reads the package from the src folder next to it, so that the folder can be
rem moved or copied (the copy then runs its own code).
setlocal
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Run setup.bat first.
  pause
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -I "%~dp0ctxf.py" --run wizard ui
set RC=%ERRORLEVEL%
if "%~1"=="" pause
exit /b %RC%
