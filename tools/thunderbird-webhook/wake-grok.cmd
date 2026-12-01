@echo off
setlocal DisableDelayedExpansion
powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "%~dp0wake-grok.ps1" %*
exit /b %ERRORLEVEL%
