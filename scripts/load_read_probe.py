"""Sonda de carga de SOLO LECTURA (GET) para validacion en local o DEV. Nunca escribe y nunca acepta produccion.

    python scripts/load_read_probe.py --url http://127.0.0.1:8000/health --requests 200 --concurrency 10 --max-p95-ms 500

Un host que no sea local debe indicarse ademas con --allow-host. El token, si hace falta, se toma de la variable PROBE_BEARER_TOKEN (nunca de la linea de comandos).
Cada peticion autenticada puede consultar BigQuery: acordar el presupuesto antes de usarla contra DEV. Sale con codigo 1 si hay errores o si el p95 supera el limite.
"""

import argparse
import math
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
PRODUCTION_HOSTS = ("catalogo-api.apps.autoinsights.mx", "catalogo.apps.autoinsights.mx")
MAX_REQUESTS = 2000
MAX_CONCURRENCY = 32


def guard_url(url, allow_host=None):
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").lower()

    if parts.scheme not in ("http", "https") or not host:
        raise SystemExit("La URL debe ser http(s) con host.")
    if host in PRODUCTION_HOSTS:
        raise SystemExit("Esta sonda no se ejecuta contra produccion.")
    if host not in LOCAL_HOSTS and host != (allow_host or "").lower():
        raise SystemExit(f"Host no local '{host}': repetirlo en --allow-host.")

    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):          # una redireccion podria llevar el token a otro host
        return None


def fetch(url, token=None, timeout=30):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    opener = urllib.request.build_opener(_NoRedirect)
    start = time.perf_counter()

    try:
        with opener.open(urllib.request.Request(url, headers=headers, method="GET"), timeout=timeout) as response:
            response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        status = error.code
    except OSError:
        status = 0

    return status, (time.perf_counter() - start) * 1000


def percentile(values, q):
    ordered = sorted(values)

    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def summarize(results, max_p95_ms=None):
    times = [ms for _, ms in results]
    errors = sum(1 for status, _ in results if not 200 <= status < 300)
    summary = {"peticiones": len(results), "errores": errors, "p50_ms": round(percentile(times, 0.50)), "p95_ms": round(percentile(times, 0.95)), "max_ms": round(max(times))}
    summary["ok"] = errors == 0 and (max_p95_ms is None or summary["p95_ms"] <= max_p95_ms)

    return summary


def main(argv=None, fetcher=fetch):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True)
    parser.add_argument("--allow-host")
    parser.add_argument("--requests", type=int, default=50)
    parser.add_argument("--concurrency", type=int, default=5)
    parser.add_argument("--max-p95-ms", type=float)
    args = parser.parse_args(argv)

    if not 1 <= args.requests <= MAX_REQUESTS or not 1 <= args.concurrency <= MAX_CONCURRENCY:
        raise SystemExit(f"--requests 1-{MAX_REQUESTS} y --concurrency 1-{MAX_CONCURRENCY}.")

    url = guard_url(args.url, args.allow_host)
    token = os.environ.get("PROBE_BEARER_TOKEN")

    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        results = list(pool.map(lambda _: fetcher(url, token), range(args.requests)))

    summary = summarize(results, args.max_p95_ms)
    print(summary)

    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
