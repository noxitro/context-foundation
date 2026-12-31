@echo off
rem Build (or rebuild) the search index. Asks for the workspace and the folders to search. Double-click to run.
rem It runs through ctxf.py, which reads the package from the src folder next to it, so that the folder can be
rem moved or copied (the copy then runs and registers its own code).
setlocal
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Run setup.bat first.
  pause
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -I "%~dp0ctxf.py" --run wizard index
set RC=%ERRORLEVEL%
rem A negative code means that the program crashed, sometimes without a word. Two of them mean that someone stopped it:
rem -1 is Stop-Process in PowerShell, and -1073741510 is Ctrl+C.
if "%RC%"=="-1" set RC=1
if %RC% LSS 0 if not "%RC%"=="-1073741510" (
  echo The index build ended unexpectedly, with exit code %RC%. This can happen when the PC runs out of memory.
  echo Close other programs, then run this again. The previous index, if any, still works.
  set RC=1
)
if "%~1"=="" pause
exit /b %RC%
