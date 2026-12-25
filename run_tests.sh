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
assert len(d['tickers'])==63 and d['tickerCount']==63, len(d['tickers'])
for sym,t in d['tickers'].items():
    f=t['filing']; assert f and f['filed'] <= d['asOf'], sym
    assert f['accession'] and f['edgarUrl'] and f['accession'].replace('-','') in f['edgarUrl'].replace('-',''), sym
    exp='mock_keyword_pilot' if sym in {'NVDA','AAPL','JPM'} else 'mock_keyword_pipeline'
    assert t.get('extractionMethod')==exp, (sym,t.get('extractionMethod'))
    assert 3 <= len(t['signals']) <= 4, sym
    assert all(sg['accession']==f['accession'] and sg['quote'] for sg in t['signals']), sym
    assert [r['days'] for r in t['ranges']]==[1,5,20], sym
    assert all(r['calibrated']['method']=='alldays_rolling5y_conformal' for r in t['ranges']), sym
    meta=t['analogueMeta']
    assert 'not by filing content' in t['analogueSummary'], sym
    if sym in {'NVDA','AAPL','JPM'}:
        assert meta['method']=='filing_event_vol_only_no_signal_matching', sym
        assert (meta['status']=='ok') == bool(t.get('widthTested')), sym
    else:
        assert t['widthTested'] is False and t['analogues']==[], sym
assert {s:(d['tickers'][s]['analogueMeta']['status'],d['tickers'][s]['analogueMeta']['n']) for s in ('NVDA','AAPL','JPM')}=={'NVDA':('ok',29),'AAPL':('ok',37),'JPM':('ok',29)}
print('frontend/data.json QA checks pass, 63 tickers calibrated, latest filings mock-labelled')
PY
