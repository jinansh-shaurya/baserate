#!/usr/bin/env bash
# All BaseRate tests: offline, stdlib unittest only, no network, no secrets.
set -euo pipefail
cd "$(dirname "$0")"
PYTHONPATH=src:. python3 -m unittest discover -s tests -t . -v
python3 -m unittest discover -s label-pack-60 -p 'test_*.py' -v
if command -v node >/dev/null; then node --check frontend/app.js && echo "app.js syntax OK"; fi
python3 - <<'PY'
import json
d=json.load(open('frontend/data.json'))
assert not d.get('sample') and 'sampleSignals' not in d, "demo must carry real data only, no sample keys"
assert set(d['tickers'])=={'NVDA','AAPL','JPM'}, d['tickers'].keys()
for sym,t in d['tickers'].items():
    f=t['filing']; assert f and f['filed'] <= d['asOf'], sym
    assert f['accession'] and f['edgarUrl'] and f['accession'].replace('-','') in f['edgarUrl'].replace('-',''), sym
    assert t.get('extractionMethod')=='mock_keyword_pilot', (sym,t.get('extractionMethod'))
    assert len(t['signals'])==4, sym
    meta=t['analogueMeta']; assert meta['method']=='filing_event_vol_only_no_signal_matching', sym
    assert 'not by filing content' in t['analogueSummary'], sym
    assert (meta['status']=='ok') == bool(t.get('widthTested')), sym
assert {s:(t['analogueMeta']['status'],t['analogueMeta']['n']) for s,t in d['tickers'].items()}=={'NVDA':('ok',29),'AAPL':('ok',37),'JPM':('ok',29)}
print('frontend/data.json QA checks pass, real NVDA/AAPL/JPM, mock-pilot labels, tickers:', list(d['tickers']))
PY
