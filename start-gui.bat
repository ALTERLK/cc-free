@echo off
rem cc-free: open the GUI in its own window (gui\launcher.py). This console closes at once; nothing stays behind.
rem Uses pythonw.exe from PATH (no console window), or the one named in CC_FREE_PYTHONW.
setlocal
set "PYW=%CC_FREE_PYTHONW%"
if not defined PYW for %%P in (pythonw.exe) do set "PYW=%%~$PATH:P"
if not defined PYW if exist "D:\ProgramData\anaconda3\pythonw.exe" set "PYW=D:\ProgramData\anaconda3\pythonw.exe"
if not defined PYW (
  echo cc-free: pythonw.exe not found. Install Python 3.10 or newer, or set CC_FREE_PYTHONW to its pythonw.exe.
  pause
  exit /b 1
)
start "" "%PYW%" -I -X utf8 "%~dp0gui\launcher.py"
endlocal
