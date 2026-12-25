# BaseRate — deploy (static demo + batch job, scale-to-zero)

One image (`Dockerfile`), two run modes. The split is the whole point:
the thing judges touch is static files that cost ~nothing to keep alive,
and the expensive AI work is a batch job that runs, writes results, and
stops. Nothing is always-on except static hosting.

## Run modes

```bash
docker build -t baserate .
docker run -p 8000:8000 baserate                       # demo on :8000
docker compose up demo                                 # same, via compose

docker compose --profile batch run --rm batch          # mock proof batch
docker run --rm -v "$PWD/proof_output:/app/proof_output" baserate \
  python3 -m baserate.proof_harness --mock-demo \
  --ledger /app/proof_output/proof_ledger.jsonl \
  --out-dir /app/proof_output
```

- **demo** (default CMD): `python3 -m http.server` over `frontend/`.
  Precomputed `data.json` only — the browser never computes statistics
  and never calls an LLM, so there is no per-request AI cost and no
  endpoint that must stay warm.
- **batch** (command override, compose profile `batch`): the Nebius
  proof/extraction job (`baserate.proof_harness`, and
  `baserate.extraction_pipeline` for the 500-filing validation run).
  Run-to-completion: `--rm`, `restart: "no"`, exits when done. Default
  command is the offline `--mock-demo` — no spend is possible without
  explicitly overriding to `--live` plus the harness confirmations.

## Healthcheck

`deploy/healthcheck.py` (wired as Docker `HEALTHCHECK` and in compose)
requires **both** `/` (200, mentions BaseRate) and `/data.json` (200,
parses, has tickers). Process-alive-but-broken-demo reports unhealthy.
For the batch job there is no healthcheck: success is the exit code plus
`proof_output/report.json` (`MOCK_PASS` / `PASS`), and the ledger.

## Scale-to-zero notes (credits are the budget)

- **Demo through judging (to 9 Apr 2027):** serve `frontend/` from
  static hosting or a scale-to-zero container service. An always-on
  endpoint was estimated ~$43 against two separate, non-transferable
  $25 AI Cloud credits — static hosting avoids burning credit on idle
  time and survives credit expiry. Keep a static fallback copy even if
  a live endpoint exists (proof plan requires demo-works-endpoint-down).
- **Batch on Nebius AI Cloud:** start the smallest serving path, run
  the extraction batch, verify shutdown, reconcile balance (proof plan
  `baserate-nebius-proof-plan-jan3.md`). Hard caps already in code:
  $2.50 proof spend cap, 3h wall cap, budget/batch/request guardrails
  in `nebius_client.py`, resume-from-ledger so a re-run never re-pays.
- **No card, no paid billing:** AI Cloud promo credits only. Token
  Factory is excluded (card + auto-charge); the proof harness rejects
  Token Factory endpoints in preflight. Any card/auto-charge prompt at
  deploy time is a stop rule, not a form to fill in.
- **Secrets:** env only at run time (`.env`, never committed, excluded
  by `.gitignore` + `.dockerignore`); the image contains no key and
  defaults to `NEBIUS_MODE=mock`.

## Verification status

Docker is **not available** in the current dev environment, so the
image build itself is unverified. What is verified (phase 14):

- Static checks in `tests/test_deploy_static.py`: non-root user,
  healthcheck wired, mock default, no secret-shaped strings, batch
  behind a profile with `restart: "no"`, `.dockerignore` excludes
  `.env`/`build/`/fetched data.
- Simulated container layout: `frontend/` + `src/` + `deploy/` copied
  to a clean dir, demo served over HTTP, healthcheck passes against it
  and fails against a dead port; `python3 -m baserate.proof_harness
  --mock-demo` runs from that layout.
- First real `docker build` + `docker compose up demo` + batch run
  still needs one pass on a machine with Docker before submission;
  check `docker compose ps` shows `(healthy)`.

Known friction: the batch volume (`./proof_output`) is written by the
non-root container user (uid 10001); if the host directory is not
writable by it, `mkdir -p proof_output && chmod 777 proof_output`
locally, or run with `--user "$(id -u):$(id -g)"`.
