# Omega Core Demo Runbook

## Set MT5 env vars (PowerShell)

```powershell
setx MT5_LOGIN "YOUR_LOGIN"
setx MT5_PASSWORD "YOUR_PASSWORD"
setx MT5_SERVER "YOUR_SERVER"
setx MT5_PATH "C:\\Path\\To\\terminal64.exe"
```

## Smoke-exec one trade (demo)

```powershell
python -m omega smoke-exec --config config/core.yaml --market mt5 --dry-run false --trade-enabled true --one-trade
```

## Start agent

```powershell
python -m omega start --config config/core.yaml
```

## Kill / flatten

```powershell
python -m omega kill --config config/core.yaml --flatten --reason "manual"
```

```powershell
python -m omega flatten --config config/core.yaml --dry-run
```

## Where to read

- Status: `omega-status.json`
- Journal: `omega-journal.jsonl`
- Reports: `reports/`
