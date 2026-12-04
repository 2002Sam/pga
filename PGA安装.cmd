@echo off
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\windows\network.ps1" -Mode Prepare %*
if errorlevel 1 pause
