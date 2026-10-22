"""A-06: etiqueta (managed_by / catalogo_id) las tablas legitimas que Catalog Manager
ya administra, para que sigan funcionando con la verificacion de propiedad.

SEGURIDAD
- Por defecto es DRY-RUN: solo muestra el plan. Para modificar hay que pasar --apply.
- Solo considera las tablas referenciadas por `catalog_manager.catalogos` (nunca
  recorre ni etiqueta el resto de `raw_catalogos`).
- Una tabla solo es ELEGIBLE si demuestra ser de Catalog Manager:
    * es una tabla normal (TABLE),
    * no tiene ya etiquetas managed_by / catalogo_id,
    * contiene TODAS las columnas de sistema que crea la app
      (registro_id, fecha_creacion, fecha_actualizacion, creado_por, actualizado_por),
    * se creo DESPUES de la fila de su catalogo (una tabla de BI preexistente es
      anterior), y
    * ninguna otra fila de `catalogos` apunta a la misma tabla.
  Todo lo demas se reporta y NO se toca. Una tabla etiquetada para OTRO catalogo
  es un conflicto y nunca se modifica.
- Solo agrega las dos etiquetas (conserva las que ya tenga) y usa el etag leido
  como precondicion, para no pisar cambios hechos en paralelo.
- Usa SOLO la cuenta de Google Cloud bdccenter@grupogranauto.mx. No lee filas de
  las tablas (solo metadatos).

USO (desde la raiz del repositorio)
    backend\\.venv\\Scripts\\python scripts\\label_managed_tables.py                     # dry-run
    backend\\.venv\\Scripts\\python scripts\\label_managed_tables.py --catalog-id <id> --apply   # prueba con UNA (o --table <nombre>)
    backend\\.venv\\Scripts\\python scripts\\label_managed_tables.py --apply             # todas las elegibles
"""

import argparse
import datetime
import re
import shutil
import subprocess
import sys

import pathlib

import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # tambien al cargarlo con importlib (pruebas)

from _environment import require_environment  # noqa: E402

PROJECT = "base-maestra-gn"
ACCOUNT = "bdccenter@grupogranauto.mx"
METADATA_DATASET = "catalog_manager"

MANAGED_BY_LABEL = "managed_by"
MANAGED_BY_VALUE = "catalog-manager"
CATALOG_ID_LABEL = "catalogo_id"

SYSTEM_COLUMNS = {
    "registro_id", "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por",
}

LABEL_VALUE_RE = re.compile(r"[a-z0-9_-]{1,63}")
IDENT_RE = re.compile(r"[A-Za-z0-9_-]+")

# Estados
ELIGIBLE = "ELEGIBLE"
ALREADY = "YA ETIQUETADA"
MISSING = "SIN TABLA (se creara etiquetada)"
CONFLICT = "CONFLICTO (no tocar)"
NOT_ELIGIBLE = "NO ELEGIBLE (no tocar)"


def access_token() -> str:
    gcloud = shutil.which("gcloud") or shutil.which("gcloud.cmd")

    if not gcloud:
        sys.exit("No se encontro gcloud en el PATH.")

    result = subprocess.run(
        [gcloud, "auth", "print-access-token", f"--account={ACCOUNT}"],
        capture_output=True, text=True,
    )
    token = result.stdout.strip()

    if result.returncode != 0 or not token:
        sys.exit(f"No hay sesion valida de {ACCOUNT}. Ejecuta: gcloud auth login {ACCOUNT}")

    return token


class BigQueryApi:
    """Cliente REST minimo (solo metadatos de tablas y la consulta de catalogos)."""

    def __init__(self, token: str):
        self.session = requests.Session()
        self.session.headers.update(
            {"Authorization": f"Bearer {token}", "x-goog-user-project": PROJECT}
        )

    def catalogs(self) -> list[dict]:
        sql = (
            "SELECT c.catalogo_id, c.nombre, c.proyecto_bigquery, c.dataset_bigquery, "
            "c.tabla_bigquery, CAST(c.activo AS STRING) AS activo, "
            "UNIX_MILLIS(c.fecha_creacion) AS fecha_creacion_ms, o.codigo AS org "
            f"FROM `{PROJECT}.{METADATA_DATASET}.catalogos` c "
            f"LEFT JOIN `{PROJECT}.{METADATA_DATASET}.organizaciones` o "
            "ON o.organizacion_id = c.organizacion_id ORDER BY o.codigo, c.nombre"
        )
        response = self.session.post(
            f"https://bigquery.googleapis.com/bigquery/v2/projects/{PROJECT}/queries",
            json={"query": sql, "useLegacySql": False, "location": "US"},
            timeout=60,
        )
        response.raise_for_status()
        body = response.json()
        names = [f["name"] for f in body["schema"]["fields"]]

        return [
            dict(zip(names, [cell["v"] for cell in row["f"]]))
            for row in body.get("rows", [])
        ]

    def _url(self, catalog: dict) -> str:
        for key in ("proyecto_bigquery", "dataset_bigquery", "tabla_bigquery"):
            if not IDENT_RE.fullmatch(catalog[key] or ""):
                raise ValueError(f"Identificador no valido en {key}")

        return (
            "https://bigquery.googleapis.com/bigquery/v2/projects/"
            f"{catalog['proyecto_bigquery']}/datasets/{catalog['dataset_bigquery']}"
            f"/tables/{catalog['tabla_bigquery']}"
        )

    def get_table(self, catalog: dict) -> dict | None:
        """Metadatos de la tabla (sin filas) o None si no existe."""

        response = self.session.get(
            self._url(catalog),
            params={"fields": "type,labels,schema,creationTime,etag"},
            timeout=60,
        )

        if response.status_code == 404:
            return None

        response.raise_for_status()
        return response.json()

    def patch_labels(self, catalog: dict, labels: dict, etag: str) -> None:
        response = self.session.patch(
            self._url(catalog),
            headers={"If-Match": etag},
            json={"labels": labels},
            timeout=60,
        )
        response.raise_for_status()


def expected_labels(catalog_id: str) -> dict:
    return {MANAGED_BY_LABEL: MANAGED_BY_VALUE, CATALOG_ID_LABEL: catalog_id.strip().lower()}


def classify(catalog: dict, table: dict | None, same_table_count: int) -> tuple[str, str]:
    """(estado, motivo). Nunca decide etiquetar nada que no demuestre ser de Catalog Manager."""

    catalog_id = catalog["catalogo_id"].strip().lower()

    if not LABEL_VALUE_RE.fullmatch(catalog_id):
        return NOT_ELIGIBLE, "catalogo_id no es un valor de etiqueta valido"

    if table is None:
        return MISSING, "la tabla aun no existe"

    labels = table.get("labels") or {}

    if labels.get(MANAGED_BY_LABEL) == MANAGED_BY_VALUE and labels.get(CATALOG_ID_LABEL) == catalog_id:
        return ALREADY, "tiene managed_by y catalogo_id correctos"

    if MANAGED_BY_LABEL in labels or CATALOG_ID_LABEL in labels:
        return CONFLICT, "ya tiene etiquetas de Catalog Manager de otro catalogo o incompletas"

    if same_table_count > 1:
        return CONFLICT, "mas de un catalogo apunta a esta tabla"

    if table.get("type") != "TABLE":
        return NOT_ELIGIBLE, f"no es una tabla normal (tipo {table.get('type')})"

    columns = {f["name"].lower() for f in (table.get("schema") or {}).get("fields", [])}
    missing = sorted(SYSTEM_COLUMNS - columns)

    if missing:
        return NOT_ELIGIBLE, "faltan columnas de sistema: " + ", ".join(missing)

    created = int(table["creationTime"])
    catalog_created = int(catalog["fecha_creacion_ms"])

    if created < catalog_created:
        return NOT_ELIGIBLE, "la tabla es anterior al catalogo (probable tabla preexistente)"

    return ELIGIBLE, "columnas de sistema presentes y creada despues del catalogo"


def build_plan(
    api,
    catalogs: list[dict],
    only_table: str | None = None,
    only_catalog_id: str | None = None,
) -> list[dict]:
    counts: dict[tuple, int] = {}

    for c in catalogs:
        key = (c["proyecto_bigquery"].lower(), c["dataset_bigquery"].lower(), c["tabla_bigquery"].lower())
        counts[key] = counts.get(key, 0) + 1

    plan = []

    for c in catalogs:
        # Los filtros solo REDUCEN el plan (el conteo de duplicados de arriba usa
        # todos los catalogos); no cambian ningun criterio de elegibilidad.
        if only_table and c["tabla_bigquery"] != only_table:
            continue

        if only_catalog_id and c["catalogo_id"].strip().lower() != only_catalog_id.strip().lower():
            continue

        key = (c["proyecto_bigquery"].lower(), c["dataset_bigquery"].lower(), c["tabla_bigquery"].lower())
        table = api.get_table(c)
        status, reason = classify(c, table, counts[key])

        plan.append({
            "catalog": c,
            "status": status,
            "reason": reason,
            "etag": (table or {}).get("etag"),
            "current_labels": dict((table or {}).get("labels") or {}),
            "created": (table or {}).get("creationTime"),
        })

    return plan


def apply_plan(api, plan: list[dict]) -> list[tuple[str, str]]:
    results = []

    for item in plan:
        if item["status"] != ELIGIBLE:
            continue

        c = item["catalog"]
        labels = {**item["current_labels"], **expected_labels(c["catalogo_id"])}

        try:
            api.patch_labels(c, labels, item["etag"])
            results.append((c["tabla_bigquery"], "ETIQUETADA"))
        except requests.HTTPError as error:
            code = error.response.status_code if error.response is not None else "?"
            results.append((c["tabla_bigquery"], f"ERROR {code} (no se modifico)"))

    return results


def fmt_ms(value) -> str:
    if not value:
        return "-"

    return datetime.datetime.fromtimestamp(int(value) / 1000, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="Modifica las etiquetas (sin esto es dry-run)")
    parser.add_argument("--table", help="Limitar a una tabla (prueba con una antes de aplicar el resto)")
    parser.add_argument("--catalog-id", help="Limitar a un catalogo (por su catalogo_id)")
    parser.add_argument("--environment", help="Obligatorio con --apply: production (A-21)")
    args = parser.parse_args()
    require_environment(args.environment, args.apply, "label_managed_tables.py")

    api = BigQueryApi(access_token())
    catalogs = api.catalogs()
    plan = build_plan(api, catalogs, args.table, args.catalog_id)

    if not plan:
        sys.exit("Ningun catalogo coincide con el filtro indicado. No se modifico nada.")

    print(f"Modo: {'APLICAR' if args.apply else 'DRY-RUN (no se modifica nada)'} | cuenta: {ACCOUNT}\n")

    for item in plan:
        c = item["catalog"]
        print(f"[{item['status']}] {c['org']} / {c['nombre']}")
        print(f"    tabla: {c['proyecto_bigquery']}.{c['dataset_bigquery']}.{c['tabla_bigquery']}  (creada {fmt_ms(item['created'])})")
        print(f"    motivo: {item['reason']}")

        if item["status"] == ELIGIBLE:
            print(f"    etiquetas a agregar: {expected_labels(c['catalogo_id'])}")

    eligible = [i for i in plan if i["status"] == ELIGIBLE]
    others = [i for i in plan if i["status"] not in (ELIGIBLE, ALREADY, MISSING)]
    print(f"\nElegibles: {len(eligible)} | ya etiquetadas: {sum(i['status'] == ALREADY for i in plan)} | "
          f"sin tabla: {sum(i['status'] == MISSING for i in plan)} | NO tocar: {len(others)}")

    if not args.apply:
        print("Dry-run: no se cambio nada. Revisa el plan y vuelve a ejecutar con --apply.")
        return

    for table, outcome in apply_plan(api, plan):
        print(f"{table}: {outcome}")


if __name__ == "__main__":
    main()
