@echo off
setlocal
cd /d %~dp0
powershell -NoProfile -Command "while ($true) { if (Test-Path 'omega-status.json') { Get-Content -Raw 'omega-status.json' } else { 'status file not found' }; Start-Sleep -Seconds 2 }"
