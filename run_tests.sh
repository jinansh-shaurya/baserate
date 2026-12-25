#!/usr/bin/env bash
# All BaseRate tests: offline, stdlib unittest only, no network, no secrets.
set -euo pipefail
cd "$(dirname "$0")"
PYTHONPATH=src:. python3 -m unittest discover -s tests -t . -v
python3 -m unittest discover -s label-pack-60 -p 'test_*.py' -v
if command -v node >/dev/null; then node --check frontend/app.js && echo "app.js syntax OK"; fi
python3 scripts/qa_demo.py frontend/data.json
