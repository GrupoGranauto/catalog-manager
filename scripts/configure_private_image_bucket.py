"""A-34: bucket PRIVADO de Cloud Storage para las fotografias de Catalog Manager (preparado; no se ha aplicado).

DRY-RUN por defecto: muestra el plan y, si hay sesion valida de bdccenter, comprueba si el bucket ya existe. Solo con `--apply`
(y `--environment production`, `--bucket` y `--location` explicitos, sin valores por defecto) crea el bucket. Alcance cerrado:

  - cuenta unica: bdccenter@grupogranauto.mx; proyecto unico: base-maestra-gn;
  - el bucket debe llamarse `catalog-manager-...` (nunca se toca un bucket de otro sistema);
  - se crea con Uniform Bucket-Level Access = ON y Public Access Prevention = ENFORCED; sin ACLs, sin allUsers / allAuthenticatedUsers;
  - SOLO CREA. Si el bucket existe con otra configuracion (publico, PAP no impuesto, UBLA apagado, otra ubicacion) informa la diferencia y NO la
    corrige ni toma posesion del bucket; no borra nada; no cambia IAM (el acceso de la cuenta de runtime lo concede un Owner: ver el documento);
  - no sube objetos ni imagenes.

    python scripts/configure_private_image_bucket.py --bucket catalog-manager-images-dev --location <aprobada>        # dry-run
    python scripts/configure_private_image_bucket.py --bucket <aprobado> --location <aprobada> --environment production --apply
"""

import argparse
import re
import shutil
import subprocess
import sys

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
BUCKET = re.compile(r"catalog-manager-[a-z0-9][a-z0-9_-]{0,40}[a-z0-9]")
LOCATION = re.compile(r"[A-Za-z]{2,30}(?:-[A-Za-z0-9]{1,15}){0,2}")
LABELS = {"application": "catalog-manager", "purpose": "private-images"}
DOC = "docs/fotografias-privadas-gcs.md"
API = "https://storage.googleapis.com/storage/v1/b"


class Abort(Exception):
    pass


def validate_bucket(name):
    if not name or not BUCKET.fullmatch(name):
        raise Abort("--bucket debe ser un bucket de Catalog Manager: catalog-manager-<nombre> (minusculas, digitos, - y _).")

    return name


def validate_location(value):
    if value is None:
        return None

    if not LOCATION.fullmatch(value):
        raise Abort("--location no es una ubicacion valida de Cloud Storage.")

    return value.upper()


def build_bucket(name, location):
    return {
        "name": name,
        "location": location,
        "iamConfiguration": {
            "uniformBucketLevelAccess": {"enabled": True},
            "publicAccessPrevention": "enforced",
        },
        "labels": LABELS,
    }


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

    def get_bucket(self, name):
        """(estado, bucket|None): estado = 'found' | 'absent' | 'unverifiable' (sin storage.buckets.get)."""

        response = self.http.get(f"{API}/{name}", headers=self.headers, timeout=30)

        if response.status_code == 200:
            return "found", response.json()
        if response.status_code == 404:
            return "absent", None
        if response.status_code == 403:
            return "unverifiable", None

        raise Abort(f"GET bucket -> HTTP {response.status_code}")

    def create_bucket(self, body):
        response = self.http.post(f"{API}?project={PROJECT}", headers=self.headers, json=body, timeout=30)

        if response.status_code == 409:
            raise Abort("El nombre del bucket ya existe (de este u otro proyecto). No se toma posesion.")
        if response.status_code >= 400:
            # Sin el cuerpo de la respuesta: puede incluir datos del recurso.
            raise Abort(f"POST bucket -> HTTP {response.status_code}")

        return response.json()


def diff_bucket(existing, location):
    iam = existing.get("iamConfiguration", {})
    diffs = []

    if not iam.get("uniformBucketLevelAccess", {}).get("enabled"):
        diffs.append("uniformBucketLevelAccess no esta habilitado")
    if iam.get("publicAccessPrevention") != "enforced":
        diffs.append("publicAccessPrevention no es 'enforced'")
    if location and str(existing.get("location", "")).upper() != location:
        diffs.append(f"ubicacion existente={existing.get('location')} esperada={location}")

    return diffs


def run(args, api, log=print):
    bucket = validate_bucket(args.bucket)
    location = validate_location(args.location)

    if args.apply:
        if args.environment != "production":
            raise Abort("Escribir exige --environment production (A-21). No se hace nada.")
        if location is None:
            raise Abort("Falta --location (ubicacion aprobada; no hay valor por defecto). No se hace nada.")
        if api is None:
            raise Abort("Se requiere sesion valida de bdccenter para --apply.")
    elif args.environment not in (None, "production"):
        raise Abort("Este bucket es de production; el de dev/test se crea por separado y con su propio nombre.")

    log(f"Proyecto: {PROJECT} | bucket: {bucket} | ubicacion: {location or 'PENDIENTE de aprobacion'} | UBLA=ON | PAP=enforced | sin IAM publico")
    log("IAM de la cuenta de runtime: NO lo cambia este script (requiere un Owner; ver el documento).")

    state, existing = api.get_bucket(bucket) if api else ("sin inventario", None)

    if state == "absent":
        action = "CREAR"
    elif state == "found":
        diffs = diff_bucket(existing, location)
        action = ("DIFIERE (no se corrige): " + "; ".join(diffs)) if diffs else "SKIPPED_EXISTS"
    elif state == "unverifiable":
        action = "no verificable (bdccenter no tiene storage.buckets.get)"
    else:
        action = "desconocido (sin inventario)"

    log(f"  [{action}] bucket: {bucket}")

    if args.apply and state == "absent":
        api.create_bucket(build_bucket(bucket, location))
        verified, created = api.get_bucket(bucket)
        log("Bucket creado." + (
            " Verificado." if verified == "found" and not diff_bucket(created, location)
            else " NO se pudo verificar la configuracion con esta cuenta: confirmarla con un Owner."
        ))
    elif args.apply:
        log("No se creo nada (el bucket ya existe o no se pudo comprobar).")

    log("Hecho." if args.apply else f"Dry-run: no se creo nada. Ver {DOC} antes de usar --apply.")

    return action


def main(argv=None, api=None, identity=check_identity):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bucket", required=True, help="catalog-manager-<nombre> (nombre aprobado y disponible)")
    parser.add_argument("--location", help="ubicacion aprobada (obligatoria con --apply; sin valor por defecto)")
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
