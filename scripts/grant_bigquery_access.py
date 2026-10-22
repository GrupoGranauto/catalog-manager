"""Da (o retira) a la cuenta de servicio del backend acceso de escritura
(WRITER = dataEditor) SOLO a los datasets que la app usa: el de metadatos y el de
catalogos de cada organizacion activa. No toca datos ni otros datasets.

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

warnings.filterwarnings("ignore")

from google.cloud import bigquery  # noqa: E402

from _environment import require_environment  # noqa: E402

BACKUP_DIR = pathlib.Path(__file__).parent / "backups"


def is_service_account_entry(entry, sa: str) -> bool:
    return (
        entry.entity_type == "userByEmail"
        and str(entry.entity_id).lower() == sa
        and entry.role in ("WRITER", "roles/bigquery.dataEditor")
    )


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
    client = bigquery.Client(project=args.project)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")

    targets = {(args.project, args.metadata_dataset)}

    rows = client.query(
        f"SELECT DISTINCT proyecto_bigquery, dataset_catalogos "
        f"FROM `{args.project}.{args.metadata_dataset}.organizaciones` "
        f"WHERE activo = TRUE"
    ).result()

    for row in rows:
        targets.add((row["proyecto_bigquery"], row["dataset_catalogos"]))

    action = "RETIRAR" if args.revoke else "AGREGAR"
    mode = "APLICANDO" if args.apply else "SIMULACION (no se cambia nada)"
    print(f"{mode}: {action} acceso WRITER de {sa}\n")

    failures = 0

    for project, dataset in sorted(targets):
        ref = f"{project}.{dataset}"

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
                print(f"  SIN ACCESO {ref} (nada que retirar)")
                continue

            new_entries = [e for e in entries if not is_service_account_entry(e, sa)]
            label_plan, label_done = "RETIRARIA ", "RETIRADO  "
        else:
            if has_access:
                print(f"  YA TIENE  {ref}")
                continue

            new_entries = entries + [bigquery.AccessEntry("WRITER", "userByEmail", sa)]
            label_plan, label_done = "AGREGARIA ", "AGREGADO  "

        if not args.apply:
            print(f"  {label_plan}{ref}  (ubicacion {ds.location}; hoy {len(entries)} accesos)")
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

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
