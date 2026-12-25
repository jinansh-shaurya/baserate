#!/usr/bin/env bash
# Regenerate frontend/data.json with REAL NVDA/AAPL/JPM base rates + real
# SEC filing signals (offline mock keyword pilot, NOT Nebius) + real
# same-ticker filing-event analogues (ticker/form/vol matching only).
# Inputs live in ../baserate-data/output/ (local, git-ignored: Yahoo prices
# need a licence/terms check before submission). Without that folder the
# committed frontend/data.json is kept as-is — it is the demo artifact.
set -euo pipefail
cd "$(dirname "$0")"
DATA=../baserate-data/output
if [ ! -f "$DATA/base_rates_NVDA.json" ]; then
  echo "No $DATA — keeping committed frontend/data.json (real NVDA/AAPL/JPM demo)."
  echo "Serve with: cd frontend && python3 -m http.server"
  exit 0
fi
mkdir -p build
python3 scripts/build_pilot_signals.py
python3 scripts/build_real_analogues.py
PYTHONPATH=src python3 -m baserate.build_data \
  --quant "$DATA/base_rates_NVDA.json" "$DATA/base_rates_AAPL.json" "$DATA/base_rates_JPM.json" \
  --master data/master_real.json \
  --signals build/signals_real.json \
  --sources build/sources_real.json \
  --analogues build/analogues_real.json \
  --price-source "Yahoo Finance chart API adjusted close, 10y daily (unofficial free source — licence/terms check needed before submission); Stooq was bot-checked" \
  --out frontend/data.json
echo "Real base rates; NVDA/AAPL/JPM real filings (mock keyword pilot, not Nebius); real filing-event analogues (ticker/form/vol only). Serve: cd frontend && python3 -m http.server"
