"""A-20: respaldo y recuperacion de los datos de Catalog Manager con snapshots de BigQuery.

Respalda SOLO:
  - las 7 tablas de control de `base-maestra-gn.catalog_manager`;
  - las tablas de catalogo registradas en `catalog_manager.catalogos` que ademas existen y llevan las
    etiquetas `managed_by=catalog-manager` y `catalogo_id=<id>` (A-06).
No respalda nada mas del proyecto compartido, no copia secretos y no escribe en produccion: los snapshots
van al dataset `catalog_manager_backups` (sin acceso de la cuenta de servicio de la app) con vencimiento
nativo segun la retencion. Usa UNICAMENTE bdccenter@grupogranauto.mx; con otra cuenta aborta.

    python scripts/backup_catalog_manager.py init                          # plan para crear el dataset (dry-run)
    python scripts/backup_catalog_manager.py backup                        # plan del respaldo (dry-run)
    python scripts/backup_catalog_manager.py backup --apply [--tier auto]  # crea los snapshots
    python scripts/backup_catalog_manager.py list                          # snapshots existentes
    python scripts/backup_catalog_manager.py restore --snapshot NAME --target restore_X [--apply]
    python scripts/backup_catalog_manager.py verify --snapshot NAME --target restore_X
    python scripts/backup_catalog_manager.py drop-restore --target restore_X [--apply]

`restore` crea una tabla NUEVA (`restore_*`) dentro del dataset de respaldos; nunca sobrescribe ni toca
`catalog_manager` ni los datasets de catalogos. Ninguna sentencia usa `CREATE OR REPLACE`.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
CONTROL_DATASET = "catalog_manager"
BACKUP_DATASET = "catalog_manager_backups"
LOCATION = "US"

CONTROL_TABLES = (
    "auditoria", "catalogos", "catalogos_campos", "organizaciones",
    "storage_config", "usuario_organizacion", "usuarios",
)

# Orden recomendado de restauracion (dependencias logicas), de padres a hijos.
RESTORE_ORDER = ("organizaciones", "storage_config", "usuarios", "catalogos", "catalogos_campos", "usuario_organizacion", "auditoria")

RETENTION_DAYS = {"daily": 30, "weekly": 84, "monthly": 365, "manual": 30}
TIERS = ("auto", "daily", "weekly", "monthly", "manual")

MANAGED_LABEL = ("managed_by", "catalog-manager")
SAFE_PART = re.compile(r"[^a-z0-9_]")


class Abort(Exception):
    pass


def check_identity(run=subprocess.run, which=shutil.which):
    """Devuelve el token de bdccenter; aborta con cualquier otra cuenta o sin sesion."""

    gcloud = which("gcloud") or which("gcloud.cmd")

    if not gcloud:
        raise Abort("gcloud no esta instalado. No se hace nada.")

    active = run([gcloud, "config", "get-value", "account"], capture_output=True, text=True).stdout.strip()

    if active != ACCOUNT:
        raise Abort(f"La cuenta activa de gcloud es '{active}', se requiere {ACCOUNT}. No se hace nada.")

    result = run([gcloud, "auth", "print-access-token", f"--account={ACCOUNT}"], capture_output=True, text=True)

    if result.returncode != 0 or not result.stdout.strip():
        raise Abort(f"{ACCOUNT} no tiene una sesion valida. No se hace nada.")

    return result.stdout.strip()


def resolve_tier(tier, today):
    """`auto`: dia 1 -> monthly, domingo -> weekly, resto -> daily (un solo snapshot por dia)."""

    if tier != "auto":
        return tier
    if today.day == 1:
        return "monthly"

    return "weekly" if today.weekday() == 6 else "daily"


def expiration(tier, now):
    return now + timedelta(days=RETENTION_DAYS[tier])


def part(value):
    return SAFE_PART.sub("_", value.lower())


def snapshot_name(tier, day, kind, ident):
    """Nombre determinista, sin correos ni datos de negocio: <tier>_<YYYYMMDD>_<ctl|cat>_<tabla|catalogo_id>."""

    return f"{tier}_{day:%Y%m%d}_{kind}_{part(ident)}"


def plan_items(catalog_rows, tier, now):
    """Fuentes a respaldar. `catalog_rows` son filas de catalogos con las etiquetas ya verificadas."""

    day = now.date()
    items = [{"kind": "ctl", "source": f"{PROJECT}.{CONTROL_DATASET}.{table}",
              "snapshot": f"{PROJECT}.{BACKUP_DATASET}.{snapshot_name(tier, day, 'ctl', table)}"} for table in CONTROL_TABLES]

    for row in catalog_rows:
        items.append({"kind": "cat", "source": f"{row['proyecto']}.{row['dataset']}.{row['tabla']}",
                      "snapshot": f"{PROJECT}.{BACKUP_DATASET}.{snapshot_name(tier, day, 'cat', row['catalogo_id'])}"})

    for item in items:
        item["expires"] = expiration(tier, now).strftime("%Y-%m-%d %H:%M:%S UTC")

    return items


def restore_target_guard(target):
    """El destino de un restore es siempre una tabla NUEVA `restore_*` del dataset de respaldos."""

    if "." in target or "`" in target or not re.fullmatch(r"restore_[a-z0-9_]{1,100}", target):
        raise Abort(f"Destino '{target}' no valido: debe ser un nombre simple que empiece por 'restore_' "
                    f"(se crea en {PROJECT}.{BACKUP_DATASET}; nunca en produccion).")

    return f"{PROJECT}.{BACKUP_DATASET}.{target}"


def snapshot_guard(name):
    if "." in name or "`" in name or not re.fullmatch(r"(daily|weekly|monthly|manual)_\d{8}_(ctl|cat)_[a-z0-9_]+", name):
        raise Abort(f"Snapshot '{name}' no valido (se esperaba <tier>_<YYYYMMDD>_<ctl|cat>_<id>).")

    return f"{PROJECT}.{BACKUP_DATASET}.{name}"


class Backups:
    def __init__(self, client, apply=False, now=None, log=print):
        self.client = client
        self.apply = apply
        self.now = now or datetime.now(timezone.utc)
        self.log = log

    def sql(self, statement):
        # Los datos nunca viajan al log: solo sentencias DDL y conteos.
        if re.search(r"or\s+replace", statement, re.IGNORECASE):
            raise Abort("CREATE OR REPLACE esta prohibido en los respaldos.")

        self.log(f"  SQL: {statement}")
        if self.apply:
            self.client.query(statement, location=LOCATION).result()

    def exists(self, ref):
        try:
            self.client.get_table(ref)
            return True
        except Exception as error:
            if error.__class__.__name__ == "NotFound":
                return False
            raise

    # -- init -----------------------------------------------------------------------------------
    def init(self):
        ref = f"{PROJECT}.{BACKUP_DATASET}"

        try:
            self.client.get_dataset(ref)
            self.log(f"El dataset {ref} ya existe. Nada que hacer.")
            return
        except Exception as error:
            if error.__class__.__name__ != "NotFound":
                raise

        self.log(f"Plan: crear el dataset {ref} ({LOCATION}), sin los accesos 'projectWriters' y 'projectReaders' por defecto "
                 f"y sin dar acceso a la cuenta de servicio de la app.")

        if not self.apply:
            self.log("Dry-run: no se creo nada. Usa --apply.")
            return

        from google.cloud import bigquery

        dataset = bigquery.Dataset(ref)
        dataset.location = LOCATION
        dataset.description = "Respaldos (snapshots) de Catalog Manager - A-20. Vencen solos segun la retencion."
        dataset.labels = {"managed_by": "catalog-manager-backups"}
        created = self.client.create_dataset(dataset)
        # Los respaldos contienen usuarios y roles: solo owners del proyecto y el creador (sin lectores/editores del proyecto).
        created.access_entries = [e for e in created.access_entries if e.entity_id not in ("projectWriters", "projectReaders")]
        self.client.update_dataset(created, ["access_entries"])
        self.log(f"Creado {ref}.")

    # -- backup ---------------------------------------------------------------------------------
    def catalog_rows(self):
        rows = self.client.query(
            f"SELECT catalogo_id, proyecto_bigquery, dataset_bigquery, tabla_bigquery "
            f"FROM `{PROJECT}.{CONTROL_DATASET}.catalogos`", location=LOCATION).result()
        valid = []

        for row in rows:
            ref = f"{row['proyecto_bigquery']}.{row['dataset_bigquery']}.{row['tabla_bigquery']}"

            try:
                table = self.client.get_table(ref)
            except Exception as error:
                if error.__class__.__name__ != "NotFound":
                    raise
                self.log(f"  OMITIDO {ref}: la tabla no existe.")
                continue

            labels = table.labels or {}

            if labels.get(MANAGED_LABEL[0]) != MANAGED_LABEL[1] or labels.get("catalogo_id") != row["catalogo_id"]:
                self.log(f"  OMITIDO {ref}: sin las etiquetas managed_by/catalogo_id (A-06); no es una tabla administrada.")
                continue

            valid.append({"catalogo_id": row["catalogo_id"], "proyecto": row["proyecto_bigquery"],
                          "dataset": row["dataset_bigquery"], "tabla": row["tabla_bigquery"]})

        return valid

    def backup(self, tier):
        tier = resolve_tier(tier, self.now.date())
        backup_id = f"{self.now:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"
        items = plan_items(self.catalog_rows(), tier, self.now)

        self.log(f"Respaldo {backup_id} | tier={tier} | retencion={RETENTION_DAYS[tier]} dias | {len(items)} tablas")

        for item in items:
            source = self.client.get_table(item["source"])
            item.update(rows=source.num_rows, bytes=source.num_bytes)

            if self.exists(item["snapshot"]):
                item["status"] = "SKIPPED_EXISTS"
                self.log(f"  existe, se omite: {item['snapshot']}")
                continue

            labels = f'[("backup_tier","{tier}"),("backup_of","catalog-manager"),("backup_kind","{item["kind"]}")]'
            self.sql(f"CREATE SNAPSHOT TABLE `{item['snapshot']}` CLONE `{item['source']}` "
                     f"OPTIONS(expiration_timestamp=TIMESTAMP '{item['expires']}', labels={labels})")
            item["status"] = "CREATED" if self.apply else "PLANNED"

        manifest = {"backup_id": backup_id, "timestamp": self.now.isoformat(), "tier": tier, "dry_run": not self.apply,
                    "items": items}
        self.log(f"Resumen: " + ", ".join(f"{s}={sum(1 for i in items if i['status'] == s)}"
                                           for s in sorted({i['status'] for i in items})))

        return manifest

    # -- restore / verify / drop ----------------------------------------------------------------
    def restore(self, snapshot, target):
        source, destination = snapshot_guard(snapshot), restore_target_guard(target)

        if self.apply and not self.exists(source):
            raise Abort(f"El snapshot {source} no existe.")
        if self.apply and self.exists(destination):
            raise Abort(f"{destination} ya existe: no se sobrescribe.")

        self.sql(f"CREATE TABLE `{destination}` CLONE `{source}`")

        return destination

    def fingerprint(self, ref):
        row = list(self.client.query(
            f"SELECT COUNT(*) AS n, BIT_XOR(FARM_FINGERPRINT(TO_JSON_STRING(t))) AS h FROM `{ref}` AS t",
            location=LOCATION).result())[0]

        return row["n"], row["h"]

    def verify(self, snapshot, target):
        source, destination = snapshot_guard(snapshot), restore_target_guard(target)
        a, b = self.client.get_table(source), self.client.get_table(destination)
        schema = lambda t: [(f.name, f.field_type, f.mode) for f in t.schema]
        same_layout = (a.time_partitioning == b.time_partitioning) and (a.clustering_fields == b.clustering_fields)
        checks = {"schema": schema(a) == schema(b), "particion_y_clustering": same_layout}
        counts_a, counts_b = self.fingerprint(source), self.fingerprint(destination)
        checks["filas"] = counts_a[0] == counts_b[0]
        checks["hash_logico"] = counts_a == counts_b
        self.log(f"  filas snapshot={counts_a[0]} restore={counts_b[0]} | " + ", ".join(f"{k}={v}" for k, v in checks.items()))

        return all(checks.values())

    def drop_restore(self, target):
        destination = restore_target_guard(target)
        self.sql(f"DROP TABLE `{destination}`")

    def list(self):
        rows = self.client.query(
            f"SELECT table_name, creation_time, ddl FROM `{PROJECT}.{BACKUP_DATASET}.INFORMATION_SCHEMA.TABLES` "
            f"WHERE table_type = 'SNAPSHOT' ORDER BY table_name", location=LOCATION).result()

        return [r["table_name"] for r in rows]


def build_client():
    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    return bigquery.Client(project=PROJECT, credentials=Credentials(check_identity()), location=LOCATION)


def main(argv=None, client=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("init", "backup", "list", "restore", "verify", "drop-restore"))
    parser.add_argument("--apply", action="store_true", help="ejecuta (por defecto solo muestra el plan)")
    parser.add_argument("--tier", choices=TIERS, default="auto")
    parser.add_argument("--snapshot")
    parser.add_argument("--target")
    parser.add_argument("--manifest", help="ruta donde guardar el manifiesto JSON (no versionar)")
    parser.add_argument("--environment", help="obligatorio con --apply: production (A-21)")
    args = parser.parse_args(argv)

    try:
        # Estos respaldos son de PRODUCCION: escribir exige decirlo; DEV no tiene modo propio.
        if args.environment not in (None, "production"):
            raise Abort(f"Este script solo opera sobre production; no tiene modo '{args.environment}'.")
        if args.apply and args.environment != "production":
            raise Abort("Escribir exige --environment production. No se hace nada.")

        backups = Backups(client or build_client(), apply=args.apply)

        if args.command == "init":
            backups.init()
        elif args.command == "backup":
            manifest = backups.backup(args.tier)

            if args.manifest and args.apply:
                with open(args.manifest, "w", encoding="utf-8") as handle:
                    json.dump(manifest, handle, indent=2, default=str)
                print(f"Manifiesto: {args.manifest}")
            elif not args.apply:
                print("Dry-run: no se creo ningun snapshot. Usa --apply.")
        elif args.command == "list":
            print("\n".join(backups.list()) or "Sin snapshots.")
        elif args.command in ("restore", "verify", "drop-restore"):
            if args.command != "drop-restore" and not args.snapshot or not args.target:
                raise Abort("Se requieren --snapshot (salvo drop-restore) y --target.")
            if args.command == "restore":
                backups.restore(args.snapshot, args.target)
                print("" if args.apply else "Dry-run: no se creo la tabla. Usa --apply.")
            elif args.command == "verify":
                sys.exit(0 if backups.verify(args.snapshot, args.target) else 1)
            else:
                backups.drop_restore(args.target)
                print("" if args.apply else "Dry-run: no se borro nada. Usa --apply.")
    except Abort as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
