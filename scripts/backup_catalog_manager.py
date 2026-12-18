"""A-20: respaldo y recuperacion de los datos de Catalog Manager con snapshots de BigQuery.

Respalda SOLO:
  - las tablas de control de `base-maestra-gn.catalog_manager`: 11 esperadas (CONTROL_TABLES) y 3 opcionales que
    pueden no existir todavia en produccion (OPTIONAL_CONTROL_TABLES: usuario_perfil, puestos, usuario_vista);
  - las tablas de catalogo registradas en `catalog_manager.catalogos` que ademas existen y llevan las
    etiquetas `managed_by=catalog-manager` y `catalogo_id=<id>` (A-06).
No respalda nada mas del proyecto compartido, no copia secretos y no escribe en produccion: los snapshots
van al dataset `catalog_manager_backups` (sin acceso de la cuenta de servicio de la app) con vencimiento
nativo segun la retencion. Usa UNICAMENTE bdccenter@grupogranauto.mx; con otra cuenta aborta.

    python scripts/backup_catalog_manager.py init                          # plan para crear el dataset (dry-run)
    python scripts/backup_catalog_manager.py backup                        # plan del respaldo (dry-run)
    python scripts/backup_catalog_manager.py backup --apply [--tier auto]  # crea los snapshots
    python scripts/backup_catalog_manager.py backup --apply --with-hash    # ademas guarda el hash logico de cada snapshot
    python scripts/backup_catalog_manager.py list                          # snapshots existentes
    python scripts/backup_catalog_manager.py restore-plan --snapshot-date 20261217 [--tier daily]   # orden de restauracion (solo texto)
    python scripts/backup_catalog_manager.py restore --snapshot NAME --target restore_X [--apply]
    python scripts/backup_catalog_manager.py verify --snapshot NAME --target restore_X [--manifest RUTA]
    python scripts/backup_catalog_manager.py drop-restore --target restore_X [--apply]

`restore` crea una tabla NUEVA (`restore_*`) dentro del dataset de respaldos; nunca sobrescribe ni toca
`catalog_manager` ni los datasets de catalogos. Ninguna sentencia usa `CREATE OR REPLACE`.
"""

import argparse
import hashlib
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

# Tablas de control que DEBEN existir en produccion. Si falta una, el respaldo continua con las demas, queda
# registrada como MISSING_REQUIRED en el manifiesto y el proceso termina con codigo 2 (nunca se pasa por alto).
CONTROL_TABLES = (
    "auditoria", "catalogos", "catalogos_campos", "filtros_guardados", "organizacion_dominios", "organizaciones",
    "preferencias_catalogo", "storage_config", "usuario_catalogo", "usuario_organizacion", "usuarios",
)

# Tablas de migraciones aun no aplicadas en produccion (Usuarios). Si faltan se omiten con SKIPPED_MISSING_OPTIONAL
# (codigo 0); en cuanto existan se respaldan solas, sin cambiar el script. Pasan a CONTROL_TABLES al migrarse.
OPTIONAL_CONTROL_TABLES = ("puestos", "usuario_perfil", "usuario_vista")

# Tablas con datos personales (correos, nombres, telefonos, referencias de fotografia, filtros por persona). Sus
# snapshots llevan la etiqueta backup_pii=true; el manifiesto y el log nunca contienen datos.
PII_TABLES = ("auditoria", "filtros_guardados", "preferencias_catalogo", "usuario_catalogo", "usuario_organizacion",
              "usuario_perfil", "usuario_vista", "usuarios")

# Orden recomendado de restauracion (dependencias logicas), de padres a hijos.
RESTORE_ORDER = (
    "organizaciones", "storage_config", "organizacion_dominios", "puestos", "usuarios", "catalogos", "catalogos_campos",
    "usuario_organizacion", "usuario_catalogo", "usuario_perfil", "usuario_vista", "filtros_guardados",
    "preferencias_catalogo", "auditoria",
)

ALL_CONTROL_TABLES = CONTROL_TABLES + OPTIONAL_CONTROL_TABLES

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
    items = [{"kind": "ctl", "table": table, "required": table in CONTROL_TABLES, "pii": table in PII_TABLES,
              "source": f"{PROJECT}.{CONTROL_DATASET}.{table}",
              "snapshot": f"{PROJECT}.{BACKUP_DATASET}.{snapshot_name(tier, day, 'ctl', table)}"} for table in ALL_CONTROL_TABLES]

    for row in catalog_rows:
        items.append({"kind": "cat", "required": False, "pii": False, "source": f"{row['proyecto']}.{row['dataset']}.{row['tabla']}",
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


def schema_signature(table):
    """Huella del esquema (nombre, tipo y modo de cada columna, en orden); no contiene datos."""

    fields = [(f.name, f.field_type, f.mode) for f in (getattr(table, "schema", None) or [])]

    return hashlib.sha256(json.dumps(fields).encode("utf-8")).hexdigest() if fields else None


def write_manifest(manifest, path):
    """Guarda el manifiesto y su huella SHA256 (`<ruta>.sha256`) para detectar alteraciones o corrupcion."""

    with open(path, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2, default=str)

    with open(path, "rb") as handle:
        digest = hashlib.sha256(handle.read()).hexdigest()

    with open(f"{path}.sha256", "w", encoding="utf-8") as handle:
        handle.write(f"{digest}  {path.replace(chr(92), '/').split('/')[-1]}\n")

    return digest


def load_manifest(path):
    """Lee un manifiesto; si existe su `.sha256` debe coincidir (si no, aborta)."""

    with open(path, "rb") as handle:
        raw = handle.read()

    try:
        with open(f"{path}.sha256", encoding="utf-8") as handle:
            expected = handle.read().split()[0]
    except FileNotFoundError:
        expected = None

    if expected and hashlib.sha256(raw).hexdigest() != expected:
        raise Abort(f"El manifiesto {path} no coincide con su huella SHA256: esta alterado o danado. No se usa.")

    return json.loads(raw.decode("utf-8"))


def restore_plan(tier, day, existing=None):
    """Orden de restauracion de las tablas de control para el respaldo de `day` (texto; no ejecuta nada).

    `existing`: nombres de snapshot disponibles (opcional). Si se da, las tablas sin snapshot se marcan como omitidas."""

    steps = []

    for position, table in enumerate(RESTORE_ORDER, start=1):
        name = snapshot_name(tier, day, "ctl", table)
        steps.append({"orden": position, "tabla": table, "snapshot": name, "opcional": table in OPTIONAL_CONTROL_TABLES,
                      "disponible": None if existing is None else name in existing, "pii": table in PII_TABLES})

    return steps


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

    def backup(self, tier, with_hash=False):
        tier = resolve_tier(tier, self.now.date())
        backup_id = f"{self.now:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"
        items = plan_items(self.catalog_rows(), tier, self.now)

        self.log(f"Respaldo {backup_id} | tier={tier} | retencion={RETENTION_DAYS[tier]} dias | {len(items)} tablas")

        for item in items:
            try:
                source = self.client.get_table(item["source"])
            except Exception as error:
                if error.__class__.__name__ != "NotFound":
                    raise

                # Tabla ausente: nunca interrumpe el resto del respaldo ni se pasa por alto en silencio.
                item["status"] = "MISSING_REQUIRED" if item["required"] else "SKIPPED_MISSING_OPTIONAL"
                self.log(f"  {'FALTA (esperada)' if item['required'] else 'omitida (aun no existe)'}: {item['source']}")
                continue

            item.update(rows=source.num_rows, bytes=source.num_bytes, schema_sha256=schema_signature(source))

            if self.exists(item["snapshot"]):
                item["status"] = "SKIPPED_EXISTS"
                self.log(f"  existe, se omite: {item['snapshot']}")
                continue

            labels = (f'[("backup_tier","{tier}"),("backup_of","catalog-manager"),("backup_kind","{item["kind"]}"),'
                      f'("backup_pii","{"true" if item["pii"] else "false"}")]')
            self.sql(f"CREATE SNAPSHOT TABLE `{item['snapshot']}` CLONE `{item['source']}` "
                     f"OPTIONS(expiration_timestamp=TIMESTAMP '{item['expires']}', labels={labels})")
            item["status"] = "CREATED" if self.apply else "PLANNED"

            if self.apply:
                created = self.client.get_table(item["snapshot"])
                item["snapshot_rows"] = created.num_rows
                item["snapshot_schema_sha256"] = schema_signature(created)

                if with_hash:
                    item["hash_logico"] = self.fingerprint(item["snapshot"])[1]

        missing_required = [i["table"] for i in items if i["status"] == "MISSING_REQUIRED"]
        missing_optional = [i["table"] for i in items if i["status"] == "SKIPPED_MISSING_OPTIONAL"]
        manifest = {"backup_id": backup_id, "timestamp": self.now.isoformat(), "tier": tier, "dry_run": not self.apply,
                    "missing_required": missing_required, "missing_optional": missing_optional, "items": items}
        self.log(f"Resumen: " + ", ".join(f"{s}={sum(1 for i in items if i['status'] == s)}"
                                           for s in sorted({i['status'] for i in items})))

        if missing_required:
            self.log(f"ATENCION: faltan tablas esperadas {missing_required}; el respaldo esta INCOMPLETO (codigo de salida 2).")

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

    def verify(self, snapshot, target, manifest=None):
        """Compara snapshot y restore (esquema, particion, filas, hash logico) y, con manifiesto, lo registrado al respaldar."""

        source, destination = snapshot_guard(snapshot), restore_target_guard(target)
        a, b = self.client.get_table(source), self.client.get_table(destination)
        schema = lambda t: [(f.name, f.field_type, f.mode) for f in t.schema]
        same_layout = (a.time_partitioning == b.time_partitioning) and (a.clustering_fields == b.clustering_fields)
        checks = {"schema": schema(a) == schema(b), "particion_y_clustering": same_layout}
        counts_a, counts_b = self.fingerprint(source), self.fingerprint(destination)
        checks["filas"] = counts_a[0] == counts_b[0]
        checks["hash_logico"] = counts_a == counts_b

        if manifest is not None:
            entry = next((i for i in manifest.get("items", []) if i.get("snapshot", "").endswith(f".{snapshot}")), None)

            if entry is None:
                raise Abort(f"El snapshot {snapshot} no figura en el manifiesto.")
            if entry.get("snapshot_schema_sha256"):
                checks["esquema_vs_manifiesto"] = schema_signature(b) == entry["snapshot_schema_sha256"]
            if entry.get("snapshot_rows") is not None:
                checks["filas_vs_manifiesto"] = counts_b[0] == entry["snapshot_rows"]
            if entry.get("hash_logico") is not None:
                checks["hash_vs_manifiesto"] = counts_b[1] == entry["hash_logico"]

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
    parser.add_argument("command", choices=("init", "backup", "list", "restore", "restore-plan", "verify", "drop-restore"))
    parser.add_argument("--apply", action="store_true", help="ejecuta (por defecto solo muestra el plan)")
    parser.add_argument("--tier", choices=TIERS, default="auto")
    parser.add_argument("--snapshot")
    parser.add_argument("--target")
    parser.add_argument("--manifest", help="backup --apply: ruta donde guardar el manifiesto JSON y su .sha256 (no versionar); verify: manifiesto contra el que comparar")
    parser.add_argument("--with-hash", action="store_true", help="backup --apply: guarda tambien el hash logico de cada snapshot (lee las tablas)")
    parser.add_argument("--snapshot-date", help="restore-plan: fecha YYYYMMDD del respaldo")
    parser.add_argument("--environment", help="obligatorio con --apply: production (A-21)")
    args = parser.parse_args(argv)

    try:
        # Estos respaldos son de PRODUCCION: escribir exige decirlo; DEV no tiene modo propio.
        if args.environment not in (None, "production"):
            raise Abort(f"Este script solo opera sobre production; no tiene modo '{args.environment}'.")
        if args.apply and args.environment != "production":
            raise Abort("Escribir exige --environment production. No se hace nada.")

        if args.command == "restore-plan":
            # Solo texto: no abre sesion ni consulta BigQuery.
            if not args.snapshot_date or not re.fullmatch(r"\d{8}", args.snapshot_date):
                raise Abort("restore-plan requiere --snapshot-date YYYYMMDD.")

            tier = "daily" if args.tier == "auto" else args.tier
            day = datetime.strptime(args.snapshot_date, "%Y%m%d").date()

            for step in restore_plan(tier, day):
                print(f"{step['orden']:>2}. {step['tabla']}{' (opcional: solo si existe el snapshot)' if step['opcional'] else ''}"
                      f"{' [datos personales]' if step['pii'] else ''}\n    restore --snapshot {step['snapshot']} "
                      f"--target restore_{step['tabla']}_1 --apply --environment production")
            return

        backups = Backups(client or build_client(), apply=args.apply)

        if args.command == "init":
            backups.init()
        elif args.command == "backup":
            manifest = backups.backup(args.tier, with_hash=args.with_hash)

            if args.manifest and args.apply:
                write_manifest(manifest, args.manifest)
                print(f"Manifiesto: {args.manifest} (+ .sha256)")
            elif not args.apply:
                print("Dry-run: no se creo ningun snapshot. Usa --apply.")

            if manifest["missing_required"]:
                sys.exit(2)
        elif args.command == "list":
            print("\n".join(backups.list()) or "Sin snapshots.")
        elif args.command in ("restore", "verify", "drop-restore"):
            if args.command != "drop-restore" and not args.snapshot or not args.target:
                raise Abort("Se requieren --snapshot (salvo drop-restore) y --target.")
            if args.command == "restore":
                backups.restore(args.snapshot, args.target)
                print("" if args.apply else "Dry-run: no se creo la tabla. Usa --apply.")
            elif args.command == "verify":
                recorded = load_manifest(args.manifest) if args.manifest else None
                sys.exit(0 if backups.verify(args.snapshot, args.target, recorded) else 1)
            else:
                backups.drop_restore(args.target)
                print("" if args.apply else "Dry-run: no se borro nada. Usa --apply.")
    except Abort as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
