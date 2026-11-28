FROM python:3.11-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc g++ && \
    rm -rf /var/lib/apt/lists/*

COPY pyproject.toml .

# Install runtime dependencies (pandas-ta excluded — not needed at runtime;
# broky indicators are computed with custom implementations)
RUN pip install --no-cache-dir \
    pandas>=2.2.0 numpy>=1.26.0 \
    aiosqlite>=0.20.0 pydantic>=2.7.0 pyyaml>=6.0 \
    click>=8.1.0 "rpyc>=5.2.0,<6.0.0" matplotlib>=3.8.0 tabulate>=0.9.0 \
    python-dotenv>=1.0.0 finnhub-python>=2.4.0 requests>=2.31.0 \
    yfinance>=0.2.40 \
    "scikit-learn>=1.3.0,<1.9.0" "xgboost>=2.0.0,<4.0.0"

COPY . .

# Install project packages so broky/, metty/, shared/ are importable
RUN pip install --no-cache-dir --no-deps . || true

# Create data directory
RUN mkdir -p /app/data

ENV TRADING_PHASE=both
ENV DB_PATH=/app/data/oracle.db
ENV DRY_RUN=1
ENV ACCOUNTS=A,B,C
ENV COLLECT_INTERVAL=300
ENV TRADE_INTERVAL=300
ENV SCALP_ENABLED=0
ENV SCALP_INTERVAL=60
ENV SCALP_SPREAD_MAX=30
ENV SCALP_RISK_PER_TRADE=0.01
ENV TG_BOT_TOKEN=
ENV TG_CHAT_ID=

VOLUME ["/app/data"]

# Health check: heartbeat-file age probe (ISSUE-092). The old check
# imported LiveCollector + LiveTrader, which takes >10s on the VPS and left
# every engine container permanently "unhealthy". Engines stamp
# /app/data/heartbeat.json every cycle; healthy iff its age is within
# HEARTBEAT_MAX_AGE_SECONDS (default 900 = 3 × the 300s cycle).
HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
    CMD python3 scripts/heartbeat_check.py || exit 1

CMD ["python3", "scripts/oracle_runner.py"]