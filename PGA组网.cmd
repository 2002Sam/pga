@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\windows\network.ps1" %*
set "pga_exit=%errorlevel%"
if "%~1"=="" pause
exit /b %pga_exit%
