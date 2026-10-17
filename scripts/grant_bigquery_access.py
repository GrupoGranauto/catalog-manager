"""Da a la cuenta de servicio del backend acceso de escritura (WRITER = dataEditor)
SOLO a los datasets que la app usa: el de metadatos y el de catalogos de cada
organizacion activa. No toca datos ni otros datasets.

Por defecto solo MUESTRA lo que haria (simulacion). Para aplicar:

    backend\\.venv\\Scripts\\python scripts\\grant_bigquery_access.py ^
        --service-account catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com --apply

Requiere que quien lo ejecute pueda modificar los permisos de esos datasets
(por ejemplo, propietario de cada proyecto).
"""

import argparse
import sys
import warnings

warnings.filterwarnings("ignore")

from google.cloud import bigquery  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--service-account", required=True)
    parser.add_argument("--project", default="base-maestra-gn")
    parser.add_argument("--metadata-dataset", default="catalog_manager")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    sa = args.service_account.strip().lower()
    client = bigquery.Client(project=args.project)

    targets = {(args.project, args.metadata_dataset)}

    rows = client.query(
        f"SELECT DISTINCT proyecto_bigquery, dataset_catalogos "
        f"FROM `{args.project}.{args.metadata_dataset}.organizaciones` "
        f"WHERE activo = TRUE"
    ).result()

    for row in rows:
        targets.add((row["proyecto_bigquery"], row["dataset_catalogos"]))

    mode = "APLICANDO" if args.apply else "SIMULACION (no se cambia nada)"
    print(f"{mode}: acceso WRITER para {sa}\n")

    failures = 0

    for project, dataset in sorted(targets):
        ref = f"{project}.{dataset}"

        try:
            ds = client.get_dataset(ref)
        except Exception as error:  # noqa: BLE001
            print(f"  ERROR   {ref}: {type(error).__name__}: {str(error)[:80]}")
            failures += 1
            continue

        entries = list(ds.access_entries)
        already = any(
            e.entity_type == "userByEmail"
            and str(e.entity_id).lower() == sa
            and e.role in ("WRITER", "roles/bigquery.dataEditor")
            for e in entries
        )

        if already:
            print(f"  YA TIENE {ref}")
            continue

        if not args.apply:
            print(f"  AGREGARIA {ref}  (ubicacion {ds.location})")
            continue

        ds.access_entries = entries + [
            bigquery.AccessEntry("WRITER", "userByEmail", sa)
        ]

        try:
            client.update_dataset(ds, ["access_entries"])
            print(f"  AGREGADO  {ref}")
        except Exception as error:  # noqa: BLE001
            print(f"  ERROR   {ref}: {type(error).__name__}: {str(error)[:80]}")
            failures += 1

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
