"""API local para probar la autenticacion (E1-E8 de docs/matriz-dev-usuarios.md) contra el emulador de Firebase o un proyecto de QA.

    cd backend
    python ../scripts/qa-harness/auth_qa_server.py [--port 8000] [--max-jobs 160]

Es la aplicacion tal cual (verificacion real de tokens, BigQuery DEV) con dos diferencias: las fotografias se guardan en memoria (development no admite el FTPS
real) y se detiene la escritura de jobs al llegar al tope. Solo arranca con ENVIRONMENT=development y el emulador local o un proyecto de Firebase de QA. Lee la configuracion de
`backend/.env` como siempre; no imprime valores.
"""

import argparse
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))


def refusal(settings) -> str | None:
    """Motivo para no arrancar, o None."""

    from app.environments import auth_emulator_active, is_qa_firebase_project

    if settings.environment.strip().lower() != "development":
        return "solo con ENVIRONMENT=development"

    if not is_qa_firebase_project(settings.firebase_project) and not auth_emulator_active(settings):
        return "FIREBASE_PROJECT_ID debe ser el proyecto de QA (catalog-manager-qa...) o el emulador local (demo-catalog-manager-qa)"

    return None


def cap_jobs(client_class, limit: int, out=print):
    """Cuenta los jobs de BigQuery de este proceso y rechaza los que pasen del tope."""

    real_query = client_class.query
    lock, used = threading.Lock(), [0]

    def query(self, sql, *args, **kwargs):
        config = kwargs.get("job_config") or (args[0] if args else None)

        if not getattr(config, "dry_run", False):
            with lock:
                if used[0] >= limit:
                    raise RuntimeError(f"Tope de {limit} jobs alcanzado")

                used[0] += 1

                if used[0] % 20 == 0:
                    out(f"jobs de BigQuery: {used[0]} de {limit}")

        return real_query(self, sql, *args, **kwargs)

    client_class.query = query
    client_class.query_and_wait = None                      # sin el atajo de un solo viaje: todo pasa por query()

    return used


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--max-jobs", type=int, default=160)
    options = parser.parse_args()

    from google.cloud import bigquery

    cap_jobs(bigquery.Client, options.max_jobs)

    from app.config import settings

    reason = refusal(settings)

    if reason:
        print(f"No arranca: {reason}.")
        return 2

    import uvicorn

    from app.main import app
    from app.maintenance.check_private_photos import MemoryFtp
    from app.services.private_photo_storage import private_photo_storage

    private_photo_storage.service = MemoryFtp()
    print(f"API de QA en http://127.0.0.1:{options.port} (fotografias en memoria, tope {options.max_jobs} jobs)")
    uvicorn.run(app, host="127.0.0.1", port=options.port)

    return 0


if __name__ == "__main__":
    sys.exit(main())
