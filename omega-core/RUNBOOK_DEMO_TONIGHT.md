# Demo Tonight Runbook

## 0) Set MT5 env vars (PowerShell)

```powershell
setx MT5_LOGIN "YOUR_LOGIN"
setx MT5_PASSWORD "YOUR_PASSWORD"
setx MT5_SERVER "YOUR_SERVER"
setx MT5_PATH "C:\\Path\\To\\terminal64.exe"
```

## 1) One‑trade smoke check (executor + idempotency)

```powershell
python -m omega smoke-exec --config config/core.yaml --market mt5 --dry-run false --trade-enabled true --one-trade --repeat-intent 3 --restart-between --sl-pips 15
```

## 2) Enable tonight preset (safe, FTMO ON, all edges)

```powershell
RUN_TONIGHT_DEMO.bat
```

## 3) Check attribution + blocks after 30–60 minutes

```powershell
python -m omega report --since 2h --config config/core.yaml
python -m omega explain --since 2h --config config/core.yaml
```

## 4) Safety tools

```powershell
python -m omega flatten --config config/core.yaml --dry-run
python -m omega kill --config config/core.yaml --flatten --reason "manual"
```

## 5) Where to read

- Status: `omega-status.json`
- Journal: `omega-journal.jsonl`
- Reports: `reports/`
