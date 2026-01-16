@echo off
setlocal
cd /d %~dp0
python -m omega start --config config/core.yaml
