"""Da (o retira) a la cuenta de servicio del backend acceso de escritura
(WRITER = dataEditor) SOLO a los datasets que la app usa: el de metadatos y el de
catalogos de cada organizacion activa. No toca datos ni otros datasets.

Los destinos son: el dataset de metadatos (acceso tecnico interno), el `dataset_catalogos` de cada organizacion activa y TODOS los datasets ACTIVOS de la allowlist por organizacion
(`organization_catalog_datasets`, F-D de "Dataset configurable por catalogo"). "Permitido en metadata" NO implica que el runtime ya tenga IAM: el simulacro muestra por separado, para cada
destino, de donde sale (organizacion / allowlist / metadata) y si la cuenta YA TIENE acceso o le FALTA. Un destino que la barrera explicita del entorno rechaza (dataset prohibido, formato
invalido, fuera de los destinos de produccion) NO se concede nunca: se informa como OMITIDO. El acceso es siempre a nivel de DATASET (WRITER), nunca global ni de proyecto.

Por defecto solo MUESTRA lo que haria (simulacion). Desde la raiz del repo:

    backend\\.venv\\Scripts\\python scripts\\grant_bigquery_access.py ^
        --service-account catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com

    ... --apply      agrega el acceso (antes guarda una copia de los accesos
                     originales de cada dataset en scripts/backups/)
    ... --revoke --apply   retira ese mismo acceso

Requiere que quien lo ejecute pueda modificar los permisos de esos datasets
(por ejemplo, propietario de cada proyecto).
"""

import argparse
import datetime
import json
import pathlib
import sys
import warnings
from dataclasses import dataclass, field

warnings.filterwarnings("ignore")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "backend"))

from google.api_core.exceptions import NotFound  # noqa: E402
from google.cloud import bigquery  # noqa: E402
from google.oauth2.credentials import Credentials  # noqa: E402

from _environment import require_environment  # noqa: E402
from migrate_image_cleanup_table import token  # noqa: E402 - comprueba la cuenta bdccenter
from app.environments import Environment, catalog_barrier  # noqa: E402
from app.services import catalog_dataset_policy as policy  # noqa: E402

BACKUP_DIR = pathlib.Path(__file__).parent / "backups"


def is_service_account_entry(entry, sa: str) -> bool:
    return (
        entry.entity_type == "userByEmail"
        and str(entry.entity_id).lower() == sa
        and entry.role in ("WRITER", "roles/bigquery.dataEditor")
    )


SOURCE_METADATA = "metadata"
SOURCE_ORGANIZATION = "organizacion"
SOURCE_ALLOWLIST = "allowlist"


@dataclass
class Target:
    """Un dataset al que el runtime necesita acceso. `skipped` = motivo por el que NO se concede (la barrera lo rechaza)."""

    project: str
    dataset: str
    sources: set = field(default_factory=set)
    skipped: str | None = None

    @property
    def ref(self) -> str:
        return f"{self.project}.{self.dataset}"


def _rejection(barrier, project: str, dataset: str) -> str | None:
    """Motivo (o None) por el que un DESTINO de catalogo no debe recibir acceso: formato invalido, dataset prohibido o fuera de los destinos del entorno."""

    decision = policy.evaluate_organization_config(project, dataset, barrier)

    return None if decision.allowed else decision.reason


def collect_targets(client, project: str, metadata_dataset: str, barrier) -> list[Target]:
    """Metadatos + `dataset_catalogos` de las organizaciones activas + datasets ACTIVOS de la allowlist. Solo lecturas. Una allowlist inexistente (aun sin migrar) se omite; cualquier otro error de
    lectura se propaga (falla cerrada: no se simula ni se aplica con una lista incompleta)."""

    found: dict[tuple, Target] = {}

    def add(project_id, dataset_id, source, validate=True):
        key = (project_id, dataset_id)
        target = found.setdefault(key, Target(project_id, dataset_id))
        target.sources.add(source)

        if validate and target.skipped is None:
            target.skipped = _rejection(barrier, project_id, dataset_id)

    add(project, metadata_dataset, SOURCE_METADATA, validate=False)       # acceso tecnico interno: NO es un destino de catalogo

    base = f"`{project}.{metadata_dataset}"

    for row in client.query(f"SELECT DISTINCT proyecto_bigquery, dataset_catalogos FROM {base}.organizaciones` WHERE activo = TRUE").result():
        add(row["proyecto_bigquery"], row["dataset_catalogos"], SOURCE_ORGANIZATION)

    try:
        rows = list(client.query(f"SELECT DISTINCT proyecto_bigquery, dataset_bigquery FROM {base}.organization_catalog_datasets` WHERE activo = TRUE").result())
    except NotFound:
        rows = []

    for row in rows:
        add(row["proyecto_bigquery"], row["dataset_bigquery"], SOURCE_ALLOWLIST)

    return sorted(found.values(), key=lambda target: (target.project, target.dataset))


def save_backup(ref: str, ds, stamp: str) -> pathlib.Path:
    BACKUP_DIR.mkdir(exist_ok=True)
    path = BACKUP_DIR / f"{stamp}_{ref.replace('.', '__')}.json"
    path.write_text(
        json.dumps(
            {
                "dataset": ref,
                "etag": ds.etag,
                "access_entries": [e.to_api_repr() for e in ds.access_entries],
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    return path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--service-account", required=True)
    parser.add_argument("--project", default="base-maestra-gn")
    parser.add_argument("--metadata-dataset", default="catalog_manager")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--revoke", action="store_true")
    parser.add_argument("--environment", help="Obligatorio con --apply: production (A-21)")
    args = parser.parse_args()
    require_environment(args.environment, args.apply, "grant_bigquery_access.py")

    sa = args.service_account.strip().lower()
    # OPS-01: con --apply la identidad se comprueba antes de la primera escritura; la simulacion sigue igual.
    client = bigquery.Client(project=args.project, credentials=Credentials(token())) if args.apply else bigquery.Client(project=args.project)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")

    # Este script solo opera sobre PRODUCCION (require_environment): la barrera es la de produccion.
    targets = collect_targets(client, args.project, args.metadata_dataset, catalog_barrier(Environment.PRODUCTION))

    action = "RETIRAR" if args.revoke else "AGREGAR"
    mode = "APLICANDO" if args.apply else "SIMULACION (no se cambia nada)"
    print(f"{mode}: {action} acceso WRITER de {sa}\n")

    failures = 0
    missing: list[str] = []
    skipped: list[str] = []

    for target in targets:
        ref = target.ref
        origin = "+".join(sorted(target.sources))

        if target.skipped:
            # La barrera explicita lo rechaza: nunca se concede ni se toca (ni siquiera se lee).
            print(f"  OMITIDO   {ref}  [{origin}]  (rechazado por la barrera: {target.skipped})")
            skipped.append(ref)
            continue

        try:
            ds = client.get_dataset(ref)
        except Exception as error:  # noqa: BLE001
            print(f"  ERROR     {ref}: {type(error).__name__}: {str(error)[:80]}")
            failures += 1
            continue

        entries = list(ds.access_entries)
        has_access = any(is_service_account_entry(e, sa) for e in entries)

        if args.revoke:
            if not has_access:
                print(f"  SIN ACCESO {ref}  [{origin}] (nada que retirar)")
                continue

            new_entries = [e for e in entries if not is_service_account_entry(e, sa)]
            label_plan, label_done = "RETIRARIA ", "RETIRADO  "
        else:
            if has_access:
                print(f"  YA TIENE  {ref}  [{origin}]")
                continue

            missing.append(ref)

            new_entries = entries + [bigquery.AccessEntry("WRITER", "userByEmail", sa)]
            label_plan, label_done = "AGREGARIA ", "AGREGADO  "

        if not args.apply:
            print(f"  {label_plan}{ref}  [{origin}]  (ubicacion {ds.location}; hoy {len(entries)} accesos)")
            continue

        try:
            backup = save_backup(ref, ds, stamp)
            ds.access_entries = new_entries
            # update_dataset envia el etag leido: si alguien cambio los accesos
            # entre la lectura y la escritura, falla en lugar de pisarlos.
            client.update_dataset(ds, ["access_entries"])
            print(f"  {label_done}{ref}  (copia previa: {backup.name})")
        except Exception as error:  # noqa: BLE001
            print(f"  ERROR     {ref}: {type(error).__name__}: {str(error)[:80]}")
            failures += 1

    if not args.revoke:
        print(f"\nResumen: {len(targets)} destino(s); le FALTA acceso en {len(missing)}; omitidos por la barrera: {len(skipped)}; errores: {failures}.")

        if missing and not args.apply:
            print("Ojo: estar permitido en la allowlist NO implica que el runtime ya tenga IAM. Antes del despliegue que permita elegirlos, un Owner debe aplicar estos accesos (--apply).")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
