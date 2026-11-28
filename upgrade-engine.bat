@echo off
rem cc-free: upgrade the Claude Code engine from a terminal (the same as 设置 - 引擎 in the window).
rem   upgrade-engine.bat               status;   --to latest | --to 2.1.332   install, check (free), then ask to switch
rem   --check 2.1.332   --switch 2.1.332   --rollback
setlocal
set "PY=%CC_FREE_PYTHON%"
if not defined PY for %%P in (python.exe) do set "PY=%%~$PATH:P"
if not defined PY if exist "D:\ProgramData\anaconda3\python.exe" set "PY=D:\ProgramData\anaconda3\python.exe"
if not defined PY (
  echo cc-free: python.exe not found. Install Python 3.10 or newer, or set CC_FREE_PYTHON to its python.exe.
  exit /b 1
)
"%PY%" -I -X utf8 "%~dp0gui\tools\upgrade_engine.py" %*
exit /b %ERRORLEVEL%
