# BaseRate — static demo (default) + batch extraction job (command override).
#
# One image, two run modes, both scale-to-zero friendly:
#   demo :  docker run -p 8000:8000 baserate            (static frontend)
#   batch:  docker run baserate python3 -m baserate.proof_harness --mock-demo
#           (run-to-completion; container exits, nothing stays billing)
#
# No secrets baked in: live Nebius config comes from the environment at
# run time only (see .env.example). Mock mode is the default; a live batch
# still needs the proof harness's explicit --live + confirmations.
# Stdlib-only Python: no pip installs, no third-party supply chain.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    PORT=8000 \
    NEBIUS_MODE=mock

WORKDIR /app

# Only what the two run modes need. Fetched data, build/ artefacts, tests
# and .env stay out of the image (see .dockerignore).
COPY frontend/ ./frontend/
COPY src/ ./src/
COPY deploy/healthcheck.py ./deploy/healthcheck.py
COPY scripts/ ./scripts/
COPY data/master_real.json ./data/master_real.json

# Non-root; batch outputs go to a mounted volume (proof_output/).
RUN useradd --create-home --uid 10001 baserate \
    && mkdir -p /app/proof_output \
    && chown -R baserate:baserate /app
USER baserate

EXPOSE 8000

# Healthy = index AND data.json actually serve (not just process alive).
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python3 deploy/healthcheck.py

# Static demo. The browser never computes stats or calls an LLM; all data
# is precomputed into frontend/data.json by the offline pipeline.
CMD ["sh", "-c", "python3 -m http.server ${PORT} --bind 0.0.0.0 --directory frontend"]
