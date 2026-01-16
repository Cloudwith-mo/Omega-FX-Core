@echo off
setlocal
cd /d %~dp0
python -m omega config set --key runtime.market_source --value mt5 --config config/core.yaml
python -m omega config set --key execution.mode --value mt5 --config config/core.yaml
python -m omega config set --key runtime.dry_run --value false --config config/core.yaml
python -m omega config set --key runtime.armed --value true --config config/core.yaml
python -m omega config set --key trading.enabled --value true --config config/core.yaml
python -m omega config set --key edges.curry.enabled --value true --config config/core.yaml
python -m omega config set --key edges.klay.enabled --value true --config config/core.yaml
python -m omega config set --key edges.westbrook.enabled --value true --config config/core.yaml
python -m omega config set --key risk.r_per_trade_pct --value 0.001 --config config/core.yaml
python -m omega start --config config/core.yaml
