"""A-32: destino append-only de la auditoria de Catalog Manager (bucket de Cloud Logging dedicado + sink con filtro exacto).

DRY-RUN por defecto: muestra el plan y, si hay sesion valida de bdccenter, el inventario de lo que ya existe. Solo con `--apply`
(y `--environment production`, `--retention-days N`) crea lo que falta. Alcance cerrado:

  - cuenta unica: bdccenter@grupogranauto.mx; proyecto unico: base-maestra-gn; servicio unico: catalog-manager-api-prod;
  - nombres fijos: bucket `catalog-manager-audit`, sink `catalog-manager-audit-prod`;
  - SOLO CREA lo que no existe. Si existe con otra configuracion, informa la diferencia y NO la sobrescribe (nunca modifica ni
    toca buckets/sinks de otros sistemas);
  - no borra nada; no cambia IAM; NO BLOQUEA el bucket (el bloqueo de retencion es irreversible y exige aprobacion expresa del Owner:
    se hace aparte, despues de verificar el enrutamiento);
  - la retencion NO tiene valor por defecto: se pasa explicitamente la que apruebe el responsable.

    python scripts/configure_audit_archive.py                                   # dry-run
    python scripts/configure_audit_archive.py --retention-days <aprobado> --environment production --apply
"""

import argparse
import os
import re
import shutil
import subprocess
import sys

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
SERVICE = "catalog-manager-api-prod"
BUCKET_ID = "catalog-manager-audit"
SINK_NAME = "catalog-manager-audit-prod"
LOCATION = "global"
MAX_RETENTION_DAYS = 3650
DOC = "docs/auditoria-append-only.md"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend"))

from app.utils.audit_archive import SINK_FILTER, SINK_SERVICE  # noqa: E402  (una sola fuente del filtro)

assert SINK_SERVICE == SERVICE

BUCKET_NAME = f"projects/{PROJECT}/locations/{LOCATION}/buckets/{BUCKET_ID}"
DESTINATION = f"logging.googleapis.com/{BUCKET_NAME}"
BUCKET_DESCRIPTION = "Catalog Manager - auditoria append-only (A-32)"
SINK_DESCRIPTION = "Catalog Manager - copia append-only de la auditoria de produccion (A-32)"


class Abort(Exception):
    pass


def validate_retention(value):
    if value is None:
        return None

    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_RETENTION_DAYS:
        raise Abort(f"--retention-days debe ser un entero entre 1 y {MAX_RETENTION_DAYS}.")

    return value


def build_bucket(retention_days):
    body = {"description": BUCKET_DESCRIPTION}

    if retention_days:
        body["retentionDays"] = retention_days

    return body


def build_sink():
    return {"name": SINK_NAME, "destination": DESTINATION, "filter": SINK_FILTER, "description": SINK_DESCRIPTION}


def check_identity(run=subprocess.run, which=shutil.which, need_token=True):
    """Cuenta activa de gcloud = bdccenter. Devuelve el token, o None si no hay sesion y `need_token` es False."""

    gcloud = which("gcloud") or which("gcloud.cmd")

    if not gcloud:
        raise Abort("gcloud no esta instalado. No se hace nada.")

    active = run([gcloud, "config", "get-value", "account"], capture_output=True, text=True).stdout.strip()

    if active != ACCOUNT:
        raise Abort(f"La cuenta activa de gcloud es '{active}', se requiere {ACCOUNT}. No se hace nada.")

    result = run([gcloud, "auth", "print-access-token", f"--account={ACCOUNT}"], capture_output=True, text=True)

    if result.returncode != 0 or not result.stdout.strip():
        if need_token:
            raise Abort(f"{ACCOUNT} no tiene una sesion valida (ejecutar `gcloud auth login`). No se hace nada.")

        return None

    return result.stdout.strip()


class Api:
    def __init__(self, token, session=None):
        import requests

        self.http = session or requests.Session()
        self.headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _call(self, method, url, allow_404=False, **kwargs):
        response = self.http.request(method, url, headers=self.headers, timeout=30, **kwargs)

        if allow_404 and response.status_code == 404:
            return None

        if response.status_code >= 400:
            # Sin el cuerpo de la respuesta: puede incluir datos del recurso.
            raise Abort(f"{method} {url.split('?')[0].split('/v')[-1]} -> HTTP {response.status_code}")

        return response.json() if response.content else {}

    def get_bucket(self):
        return self._call("GET", f"https://logging.googleapis.com/v2/{BUCKET_NAME}", allow_404=True)

    def create_bucket(self, body):
        return self._call(
            "POST", f"https://logging.googleapis.com/v2/projects/{PROJECT}/locations/{LOCATION}/buckets?bucketId={BUCKET_ID}", json=body
        )

    def get_sink(self):
        return self._call("GET", f"https://logging.googleapis.com/v2/projects/{PROJECT}/sinks/{SINK_NAME}", allow_404=True)

    def create_sink(self, body):
        return self._call("POST", f"https://logging.googleapis.com/v2/projects/{PROJECT}/sinks?uniqueWriterIdentity=true", json=body)


def bucket_diff(existing, retention_days):
    diffs = []

    if retention_days and existing.get("retentionDays") != retention_days:
        diffs.append(f"retentionDays: existente={existing.get('retentionDays')} esperado={retention_days}")

    return diffs


def sink_diff(existing):
    return [
        f"{field}: existente != esperado"
        for field, expected in (("destination", DESTINATION), ("filter", SINK_FILTER))
        if existing.get(field) != expected
    ]


def run(args, api, log=print):
    retention = validate_retention(args.retention_days)

    if args.service_name != SERVICE:
        raise Abort(f"--service-name solo admite {SERVICE}.")

    if args.apply:
        if args.environment != "production":
            raise Abort("Escribir exige --environment production (A-21). No se hace nada.")
        if retention is None:
            raise Abort("Falta --retention-days (la retencion aprobada; no hay valor por defecto). No se hace nada.")
        if api is None:
            raise Abort("Se requiere sesion valida de bdccenter para --apply.")
    elif args.environment not in (None, "production"):
        raise Abort("El archivo de auditoria es de production; no existe modo development.")

    log(f"Proyecto: {PROJECT} | servicio: {SERVICE} | bucket: {BUCKET_ID} | sink: {SINK_NAME}")
    log(f"Retencion: {retention if retention else 'PENDIENTE de aprobacion (sin valor por defecto)'} dias | bloqueo: NO (no lo aplica este script)")
    log(f"Filtro del sink: {SINK_FILTER}")

    actions = []
    bucket = api.get_bucket() if api else None
    sink = api.get_sink() if api else None

    if api is None:
        actions.append(("bucket", BUCKET_ID, "desconocido (sin inventario)"))
    elif bucket is None:
        actions.append(("bucket", BUCKET_ID, "CREAR"))
        if args.apply:
            api.create_bucket(build_bucket(retention))
    else:
        diffs = bucket_diff(bucket, retention)
        actions.append(("bucket", BUCKET_ID, "DIFIERE (no se sobrescribe): " + "; ".join(diffs) if diffs else "SKIPPED_EXISTS"))

    if api is None:
        actions.append(("sink", SINK_NAME, "desconocido (sin inventario)"))
    elif sink is None:
        actions.append(("sink", SINK_NAME, "CREAR"))
        if args.apply:
            created = api.create_sink(build_sink())
            log(f"Identidad de escritura del sink: {created.get('writerIdentity', '(no informada)')}")
    else:
        diffs = sink_diff(sink)
        actions.append(("sink", SINK_NAME, "DIFIERE (no se sobrescribe): " + "; ".join(diffs) if diffs else "SKIPPED_EXISTS"))

    for kind, name, state in actions:
        log(f"  [{state}] {kind}: {name}")

    log("Hecho." if args.apply else f"Dry-run: no se creo nada. Ver {DOC} antes de usar --apply.")

    return actions


def main(argv=None, api=None, identity=check_identity):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--service-name", default=SERVICE, help=f"solo {SERVICE}")
    parser.add_argument("--retention-days", type=int, help="retencion aprobada (obligatoria con --apply; sin valor por defecto)")
    parser.add_argument("--environment", help="obligatorio con --apply: production")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)

    try:
        token = identity(need_token=args.apply)

        if api is None and token:
            api = Api(token)

        run(args, api)
    except Abort as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
