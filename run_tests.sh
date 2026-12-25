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
    assert meta['method']=='filing_event_form_vol_phase18', sym
    assert (meta['status']=='ok') == bool(t.get('widthTested')), sym
    assert meta['signalMatching']=='none_no_signal_matching', sym
    if meta['verdict'] not in ('wider','narrower'):
        assert meta['appliedScale']==1.0, sym  # null never rescales headline
    assert all(a['ticker']==sym for a in t['analogues']), sym
    k=t['latest8k']; assert [x['tier'] for x in t['evidenceTiers']]==['periodic_10k_q','current_8k'], sym
    assert k['filing']['type']=='8-K' and k['filing']['filed']<=d['asOf'] and k['widthTested'] is False, sym
    assert k['filing']['accession']!=f['accession'], sym
    assert all(sg['accession']==k['filing']['accession'] and sg['extractionMethod'] in ('mock_keyword_8k','mock_keyword_8k_exhibit') and sg['quote'] for sg in k['signals']), sym
from collections import Counter
assert Counter(t['analogueMeta']['status'] for t in d['tickers'].values())=={'ok':61,'exploratory':1,'insufficient_cases':1}
assert Counter(t['latest8k']['exhibitStatus'] for t in d['tickers'].values())=={'not_applicable':30,'ok':28,'insufficient_evidence':5}
assert Counter(t['latest8k']['status'] for t in d['tickers'].values())=={'ok':41,'insufficient_evidence':22}
assert Counter(sg['extractionMethod'] for t in d['tickers'].values() for sg in t['latest8k']['signals'])=={'mock_keyword_8k_exhibit':109,'mock_keyword_8k':27}
assert d['tickers']['XOM']['widthTested'] is False and d['tickers']['TKO']['widthTested'] is False
print('frontend/data.json QA checks pass, 63 tickers calibrated, phase18 analogues 61 ok/1 exploratory/1 insufficient, mock-labelled, distinct 8-K tier + phase19 furnished exhibits 28 ok/109 exhibit signals')
PY
