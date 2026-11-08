@echo off
rem Second, isolated Claude Code. All logic lives in cc-free.ps1 (process-scoped, fail-closed).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0cc-free.ps1" %*
exit /b %ERRORLEVEL%
