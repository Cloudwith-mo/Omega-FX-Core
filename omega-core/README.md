# Omega Core v0

Omega Core is the minimal, reusable trading engine that will serve as the permanent backbone for all future Omega versions.

## What Core does
- Orchestrates a single, reliable engine loop with explicit lifecycle control (start, stop, arm, disarm).
- Trades Curry, Klay, and Westbrook edges across multiple symbols with basic risk caps and universal guards.
- Provides safe execution plumbing (MT5 adapter interface, idempotent order intents, position snapshots).
- Builds UTC-only market time, M1/M5 bars, and real-time market snapshots.
- Exposes clear observability via canonical status plus JSON-only health/status endpoints.

## What Core never does
- No sessions, stories, or prop-specific logic.
- No strategy research, optimization, or backtesting.
- No discretionary overrides or manual trade workflows.
- No data warehousing, dashboards, or UI.
- No broker-specific hacks beyond the execution adapter contract.

## What future versions are allowed to extend
- Add new edges, symbols, and execution adapters without modifying Core components.
- Layer higher-level orchestration (sessions, stories, prop rules) on top of Core.
- Expand risk modules, analytics, and observability outputs outside Core.
- Add persistence, reporting, or UI as separate services.
