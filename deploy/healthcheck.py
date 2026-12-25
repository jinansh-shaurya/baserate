#!/usr/bin/env python3
"""Container healthcheck for the BaseRate static demo (stdlib only).

Healthy means BOTH: index page serves (HTTP 200, mentions BaseRate) and
data.json serves, parses, and carries tickers. A server that is up but
serving a broken/empty demo must report unhealthy -- that is the failure
mode judges would hit. Exit 0 healthy, 1 unhealthy. No network beyond
localhost; no secrets.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request


def check(base: str, timeout: float = 3.0) -> tuple[bool, str]:
    base = base.rstrip("/")
    try:
        with urllib.request.urlopen(base + "/", timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
            if r.status != 200 or "BaseRate" not in body:
                return False, f"index unhealthy: status={r.status}"
        with urllib.request.urlopen(base + "/data.json", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
            if r.status != 200 or not data.get("tickers"):
                return False, "data.json unhealthy: no tickers"
    except Exception as exc:  # connection refused, timeout, bad JSON...
        return False, f"unhealthy: {type(exc).__name__}: {exc}"
    return True, f"healthy: index + data.json ({len(data['tickers'])} tickers)"


def main() -> int:
    port = os.environ.get("PORT", "8000")
    base = sys.argv[1] if len(sys.argv) > 1 else f"http://127.0.0.1:{port}"
    ok, msg = check(base)
    print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
