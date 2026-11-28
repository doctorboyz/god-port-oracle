# God Port Trading — Technology Stack

## Language & Runtime
- **Python 3.11** — primary language (Docker image: python:3.11-slim)
- **asyncio** — async bridge communication (cTrader Open API)

## Data & ML
- **pandas, numpy** — data processing
- **XGBoost** — trade outcome prediction (P(LOSS)) · ML risk-scaling path (currently disabled in P22)
- **scikit-learn** — calibration, feature importance
- **Custom indicators** — RSI/Stoch/Boll/ATR/ADX implemented in `broky/indicators/` (pandas-ta is dev-only)

## Database
- **SQLite** (per-engine .db in `/app/data/`) — trades, signals, snapshots, outcomes
  - `live_trades` — executed trades with entry/exit/pnl/exit_reason
  - `trade_outcoes` — features + outcome for ML training
  - `account_registry` — account metadata + kill-switch baselines

## Broker Connection (2026-11 era)
- **IC Markets cTrader Open API** — active (`ctrader/bridge.py` → TCP/JSON → demo.ctraderapi.com:5036)
- **cTrader price feed** — `scripts/paper_feed_fetcher.py` → CSV for paper farm
- **Exness MT5 via RPyC** — retired 17-18/11/26 (code kept in `metty/bridge/` + `docker/mt5/`)

## Infrastructure
- **Docker** — production runtime (VPS vpsdeluna, Tailscale-only)
- **Mac mini** — development + test suite (~2,000 tests; exact count per tag)

## Testing
- **pytest** — full suite per commit (causal + contract + guard tests)
- **ruff** — lint

## Deploy Flow
Mac mini (commit) → `ssh vpsdeluna` → `git pull` → `docker compose -f <file> build <service>` → `up -d --no-deps <service>`
