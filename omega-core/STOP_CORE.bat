@echo off
setlocal
cd /d %~dp0
python -m omega kill --config config/core.yaml --flatten --reason "manual"
