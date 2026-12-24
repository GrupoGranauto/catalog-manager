"""A-20: respaldo y recuperacion de los datos de Catalog Manager con snapshots de BigQuery.

Respalda SOLO:
  - las tablas de control de `base-maestra-gn.catalog_manager`: 15 esperadas (CONTROL_TABLES) y 5 opcionales que
    pueden no existir todavia en produccion (OPTIONAL_CONTROL_TABLES);
  - las tablas de control de llaves de referencia `ref_ctl_[co]_<32 hex>` que existan en `catalog_manager`
    (descubrimiento dinamico, D1.2; patron exacto, nunca por prefijo);
  - las tablas de catalogo registradas en `catalog_manager.catalogos` que ademas existen y llevan las
    etiquetas `managed_by=catalog-manager` y `catalogo_id=<id>` (A-06).
No respalda nada mas del proyecto compartido, no copia secretos y no escribe en produccion: los snapshots
van al dataset `catalog_manager_backups` (sin acceso de la cuenta de servicio de la app) con vencimiento
nativo segun la retencion. Usa UNICAMENTE bdccenter@grupogranauto.mx; con otra cuenta aborta.

    python scripts/backup_catalog_manager.py init                          # plan para crear el dataset (dry-run)
    python scripts/backup_catalog_manager.py backup                        # plan del respaldo (dry-run)
    python scripts/backup_catalog_manager.py backup --apply [--tier auto]  # crea los snapshots
    python scripts/backup_catalog_manager.py backup --apply --with-hash    # ademas guarda el hash logico de cada snapshot
    python scripts/backup_catalog_manager.py backup --require operaciones_registro_imagen   # la opcional pasa a esperada
    python scripts/backup_catalog_manager.py list                          # snapshots existentes
    python scripts/backup_catalog_manager.py restore-plan --snapshot-date 20261217 [--tier daily] [--snapshot-list RUTA]
    python scripts/backup_catalog_manager.py restore --snapshot NAME --target restore_X [--apply]
    python scripts/backup_catalog_manager.py verify --snapshot NAME --target restore_X [--manifest RUTA]
    python scripts/backup_catalog_manager.py drop-restore --target restore_X [--apply]

`restore` crea una tabla NUEVA (`restore_*`) dentro del dataset de respaldos; nunca sobrescribe ni toca
`catalog_manager` ni los datasets de catalogos. Ninguna sentencia usa `CREATE OR REPLACE`.

`--test-dataset catalog_manager_recovery_test_<sufijo>` (prueba aislada con datos sinteticos): origen, snapshots y
restauraciones viven en ese dataset; no se respaldan tablas de catalogo. Cualquier otro nombre se rechaza.

Codigos de salida de `backup`: 0 = completo (las opcionales ausentes no cuentan); 2 = incompleto (falta una esperada,
permisos insuficientes, fallo de una tabla, descubrimiento incompleto, tope de dinamicas superado, catalogo protegido
sin su tabla de control o respaldo interrumpido). `verify` sale con 1 si no coincide. Un error de uso aborta con mensaje.
"""

import argparse
import hashlib
import json
import os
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
    "auditoria", "catalog_field_structure_control", "catalog_identity_control", "catalogos", "catalogos_campos",
    "filtros_guardados", "imagenes_pendientes", "organizacion_dominios", "organization_catalog_datasets", "organizaciones",
    "preferencias_catalogo", "storage_config", "usuario_catalogo", "usuario_organizacion", "usuarios",
)

# Tablas de funcionalidades aun no activadas en produccion. Si faltan se omiten con SKIPPED_MISSING_OPTIONAL (codigo 0);
# si existen se respaldan SIEMPRE, sin cambiar el script. `--require <tabla>` las vuelve esperadas en una ejecucion y,
# tras activar la funcionalidad, un commit las mueve a CONTROL_TABLES (regla de dos capas, docs/backups-recuperacion.md).
OPTIONAL_CONTROL_TABLES = ("puestos", "usuario_perfil", "usuario_vista", "catalog_reference_reservations", "operaciones_registro_imagen")

# Condicion de activacion que convierte cada opcional en esperada (solo informativa; el script no lee flags de produccion).
ACTIVATION_CONDITIONS = {
    "puestos": "migracion de Usuarios aplicada",
    "usuario_perfil": "migracion de Usuarios aplicada",
    "usuario_vista": "migracion de Usuarios aplicada",
    "catalog_reference_reservations": "migracion CAT-LOOKUP aplicada y llaves de referencia habilitadas",
    "operaciones_registro_imagen": "IMAGE_OPERATIONS distinto de off",
}

# Tablas con datos personales (correos, nombres, telefonos, referencias de fotografia, filtros por persona). Sus
# snapshots llevan la etiqueta backup_pii=true; el manifiesto y el log nunca contienen datos.
# operaciones_registro_imagen: con E3.2 la columna `datos` guarda el JSON del registro recibido (hasta 24 h), que puede
# contener datos personales; por eso va aqui ADEMAS de FILE_SENSITIVE_TABLES (rutas de archivo). Sigue siendo opcional.
PII_TABLES = ("auditoria", "filtros_guardados", "operaciones_registro_imagen", "preferencias_catalogo", "usuario_catalogo",
              "usuario_organizacion", "usuario_perfil", "usuario_vista", "usuarios")

# Tablas con rutas/identificadores de archivos (dato de negocio sensible): etiqueta backup_sensitivity=files. Es independiente de
# backup_pii: una tabla puede llevar las dos (operaciones_registro_imagen).
FILE_SENSITIVE_TABLES = ("imagenes_pendientes", "operaciones_registro_imagen")

# Tablas de control de llaves de referencia (CAT-LOOKUP). MISMO patron que REFERENCE_CONTROL_NAME de
# backend/app/utils/sql_identifiers.py (lo usa backend/app/services/reference_control.py); siempre con fullmatch.
REFERENCE_CONTROL_NAME = re.compile(r"ref_ctl_[co]_[0-9a-f]{32}", re.ASCII)
DEFAULT_MAX_DYNAMIC = 200
DISCOVERY_PAGE_SIZE = 500

# Orden recomendado de restauracion (dependencias logicas), de padres a hijos. Las dinamicas `ref_ctl_o_*` y
# `ref_ctl_c_*` van justo despues de DYNAMIC_AFTER (tras los controles de catalogo); auditoria siempre al final.
RESTORE_ORDER = (
    "organizaciones", "storage_config", "organizacion_dominios", "organization_catalog_datasets", "puestos", "usuarios",
    "catalogos", "catalogos_campos", "catalog_identity_control", "catalog_field_structure_control",
    "catalog_reference_reservations", "usuario_organizacion", "usuario_catalogo", "usuario_perfil", "usuario_vista",
    "filtros_guardados", "preferencias_catalogo", "imagenes_pendientes", "operaciones_registro_imagen", "auditoria",
)
DYNAMIC_AFTER = "catalog_reference_reservations"

ALL_CONTROL_TABLES = CONTROL_TABLES + OPTIONAL_CONTROL_TABLES

RETENTION_DAYS = {"daily": 30, "weekly": 84, "monthly": 365, "manual": 30}
TIERS = ("auto", "daily", "weekly", "monthly", "manual")

MANAGED_LABEL = ("managed_by", "catalog-manager")
SAFE_PART = re.compile(r"[^a-z0-9_]")
SNAPSHOT_NAME = re.compile(r"(daily|weekly|monthly|manual)_\d{8}_(ctl|cat)_[a-z0-9_]+")

# Prueba aislada: unico patron aceptado para --test-dataset (jamas produccion, respaldos ni datasets de catalogos).
TEST_DATASET_NAME = re.compile(r"catalog_manager_recovery_test_[0-9a-z_]{1,64}", re.ASCII)
TEST_DATASET_EXPIRATION_MS = 24 * 3600 * 1000
# Mayor --expire-days que no alarga ese vencimiento (1 dia).
TEST_DATASET_MAX_EXPIRE_DAYS = TEST_DATASET_EXPIRATION_MS // (24 * 3600 * 1000)
# Retencion efectiva maxima de CUALQUIER tabla nueva de la prueba aislada (snapshots y restauraciones), contada desde `now`:
# manda sobre el nivel (daily/weekly/monthly/manual), --pii-retention-days y --expire-days. El vencimiento por defecto del
# dataset NO basta: un `expiration_timestamp` explicito lo sustituye.
TEST_DATASET_MAX_RETENTION = timedelta(milliseconds=TEST_DATASET_EXPIRATION_MS)

# Trazabilidad de consumo (K04): con una actividad QA, cada trabajo de BigQuery de este script lleva la etiqueta de trabajo
# qa=<actividad>. Sin actividad, no se envia configuracion de trabajo (comportamiento anterior). Solo [a-z0-9_-], 1 a 63
# caracteres y letra o digito inicial: nunca correos, nombres, tokens ni rutas.
QA_LABEL_KEY = "qa"
QA_ACTIVITY = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}", re.ASCII)
QA_ENV_VAR = "CATALOG_BACKUP_QA_ACTIVITY"

SCHEMA_VERSION = 2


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


def days_guard(option, value, maximum):
    """Dias opcionales de retencion: None (sin cambio) o un entero entre 1 y `maximum`."""

    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum):
        raise Abort(f"{option} debe estar entre 1 y {maximum} dias.")

    return value


def timestamp_text(moment):
    """Instante UTC con el formato de los literales TIMESTAMP del SQL y del manifiesto."""

    return moment.strftime("%Y-%m-%d %H:%M:%S UTC")


def parse_timestamp(text):
    """Inverso de `timestamp_text` (instante UTC con zona)."""

    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)


def part(value):
    return SAFE_PART.sub("_", value.lower())


def snapshot_name(tier, day, kind, ident):
    """Nombre determinista, sin correos ni datos de negocio: <tier>_<YYYYMMDD>_<ctl|cat>_<tabla|catalogo_id>."""

    return f"{tier}_{day:%Y%m%d}_{kind}_{part(ident)}"


def is_reference_control(name):
    return bool(REFERENCE_CONTROL_NAME.fullmatch(name or ""))


def table_class(table):
    """Clase de una tabla de control POR NOMBRE (no por etiqueta: los snapshots historicos no llevan las nuevas)."""

    if table in CONTROL_TABLES:
        return "E"
    if table in OPTIONAL_CONTROL_TABLES:
        return "O"

    return "D" if is_reference_control(table) else None


def sensitivity(table):
    return "files" if table in FILE_SENSITIVE_TABLES else None


def reference_control_for_catalog(catalogo_id):
    """`ref_ctl_c_<32 hex>` del catalogo (UUID canonico sin guiones); None si el identificador no es un UUID."""

    try:
        return f"ref_ctl_c_{uuid.UUID(str(catalogo_id)).hex}"
    except (ValueError, AttributeError, TypeError):
        return None


def reference_control_for_organization(organizacion_id):
    """`ref_ctl_o_<32 hex>` de la organizacion; None si el identificador no es un UUID."""

    try:
        return f"ref_ctl_o_{uuid.UUID(str(organizacion_id)).hex}"
    except (ValueError, AttributeError, TypeError):
        return None


def restore_order(dynamic=()):
    """RESTORE_ORDER con las tablas dinamicas validas (primero `ref_ctl_o_*`, luego `ref_ctl_c_*`) tras DYNAMIC_AFTER."""

    valid = sorted({name for name in dynamic if is_reference_control(name)})
    organization = [name for name in valid if name.startswith("ref_ctl_o_")]
    catalog = [name for name in valid if name.startswith("ref_ctl_c_")]
    at = RESTORE_ORDER.index(DYNAMIC_AFTER) + 1

    return RESTORE_ORDER[:at] + tuple(organization + catalog) + RESTORE_ORDER[at:]


def validate_require(require):
    """`--require` solo acepta opcionales conocidas (devuelve la lista ordenada y sin repetidos)."""

    unknown = sorted({name for name in require or () if name not in OPTIONAL_CONTROL_TABLES})

    if unknown:
        raise Abort(f"--require no acepta {unknown}: solo tablas opcionales conocidas {list(OPTIONAL_CONTROL_TABLES)}.")

    return sorted(set(require or ()))


def qa_activity_guard(value):
    """Actividad QA valida para la etiqueta de trabajo, o None. El mensaje NO repite el valor recibido."""

    if value is None:
        return None
    if not isinstance(value, str) or not QA_ACTIVITY.fullmatch(value):
        raise Abort("La actividad QA no es valida: use 1 a 63 caracteres [a-z0-9_-] que empiecen con letra o digito "
                    "(sin correos, nombres, rutas ni credenciales).")

    return value


def test_dataset_guard(name):
    """Dataset de la prueba aislada: `catalog_manager_recovery_test_<sufijo>`; nunca produccion, respaldos ni catalogos."""

    if (not isinstance(name, str) or name in (CONTROL_DATASET, BACKUP_DATASET) or name.startswith("raw_catalogos")
            or not TEST_DATASET_NAME.fullmatch(name)):
        raise Abort(f"--test-dataset '{name}' no valido: debe cumplir catalog_manager_recovery_test_[0-9a-z_]+ "
                    f"(nunca {CONTROL_DATASET}, {BACKUP_DATASET} ni datasets de catalogos).")

    return name


def backup_dataset_guard(dataset):
    """Donde se pueden crear snapshots y restauraciones: el dataset de respaldos o un dataset de prueba aislada valido."""

    return dataset if dataset == BACKUP_DATASET else test_dataset_guard(dataset)


def test_retention_limit(now):
    """Ultimo instante permitido para el vencimiento de una tabla NUEVA de la prueba aislada: `now` + 24 h."""

    return now + TEST_DATASET_MAX_RETENTION


def plan_items(catalog_rows, tier, now, required=(), dynamic=(), source_dataset=CONTROL_DATASET, backup_dataset=BACKUP_DATASET,
               pii_retention_days=None, retention_limit=None):
    """Fuentes a respaldar. `catalog_rows` son filas de catalogos con las etiquetas ya verificadas; `dynamic`, nombres
    `ref_ctl_*` ya validados por el descubrimiento; `required`, opcionales que `--require` vuelve esperadas."""

    day = now.date()
    backup_dataset = backup_dataset_guard(backup_dataset)
    tables = list(ALL_CONTROL_TABLES) + [name for name in dynamic if is_reference_control(name)]
    items = []

    for table in tables:
        klass = table_class(table)
        by_flag = klass == "O" and table in required
        items.append({"kind": "ctl", "table": table, "class": klass, "required": klass == "E" or by_flag,
                      "required_by_flag": by_flag, "pii": table in PII_TABLES, "sensitivity": sensitivity(table),
                      "source": f"{PROJECT}.{source_dataset}.{table}",
                      "snapshot": f"{PROJECT}.{backup_dataset}.{snapshot_name(tier, day, 'ctl', table)}"})

    for row in catalog_rows:
        items.append({"kind": "cat", "class": "cat", "required": False, "required_by_flag": False, "pii": False,
                      "sensitivity": None, "source": f"{row['proyecto']}.{row['dataset']}.{row['tabla']}",
                      "snapshot": f"{PROJECT}.{backup_dataset}.{snapshot_name(tier, day, 'cat', row['catalogo_id'])}"})

    for item in items:
        expires = expiration(tier, now)

        # P13 (opcional): acorta, nunca alarga, la vida de los snapshots con datos personales.
        if pii_retention_days is not None and item["pii"]:
            expires = min(expires, now + timedelta(days=pii_retention_days))

        # Prueba aislada: ningun snapshot nuevo vive mas de 24 h, sea cual sea el nivel.
        if retention_limit is not None:
            expires = min(expires, retention_limit)

        item["expires"] = timestamp_text(expires)

    return items


def restore_target_guard(target, dataset=BACKUP_DATASET):
    """El destino de un restore es siempre una tabla NUEVA `restore_*` del dataset de respaldos (o de la prueba aislada)."""

    dataset = backup_dataset_guard(dataset)

    if not isinstance(target, str) or "." in target or "`" in target or not re.fullmatch(r"restore_[a-z0-9_]{1,100}", target):
        raise Abort(f"Destino '{target}' no valido: debe ser un nombre simple que empiece por 'restore_' "
                    f"(se crea en {PROJECT}.{dataset}; nunca en produccion).")

    return f"{PROJECT}.{dataset}.{target}"


def snapshot_guard(name, dataset=BACKUP_DATASET):
    dataset = backup_dataset_guard(dataset)

    if not isinstance(name, str) or "." in name or "`" in name or not SNAPSHOT_NAME.fullmatch(name):
        raise Abort(f"Snapshot '{name}' no valido (se esperaba <tier>_<YYYYMMDD>_<ctl|cat>_<id>).")

    return f"{PROJECT}.{dataset}.{name}"


def schema_signature(table):
    """Huella del esquema (nombre, tipo y modo de cada columna, en orden); no contiene datos."""

    fields = [(f.name, f.field_type, f.mode) for f in (getattr(table, "schema", None) or [])]

    return hashlib.sha256(json.dumps(fields).encode("utf-8")).hexdigest() if fields else None


def snapshot_time(table):
    """`snapshotDefinition.snapshotTime` del snapshot, si BigQuery lo informa (ISO 8601); None si no."""

    value = getattr(getattr(table, "snapshot_definition", None), "snapshot_time", None)

    return value.isoformat() if hasattr(value, "isoformat") else None


# Acciones de auditoria que prueban que la tabla de un catalogo llego a existir.
TABLE_EVIDENCE_ACTIONS = (
    "CREATE_OR_UPDATE_TABLE", "IMPORT_CATALOG_FROM_FILE", "IMPORT_RECORDS", "EXPORT_RECORDS", "DELETE_CATALOG_TABLE_DELETED", "UPLOAD_IMAGE",
    "CREATE_RECORD", "UPDATE_RECORD", "DELETE_RECORD", "DEACTIVATE_RECORD", "REACTIVATE_RECORD",
    "ENTITY_CREATED", "ENTITY_REACTIVATED", "VERSION_CREATED", "VERSION_CORRECTED", "VERSION_CLOSED",
)

# Marca del dataset mientras `init` no ha terminado.
INIT_MARK = "cm_init"


def is_default_project_access(entry):
    """True solo para las dos concesiones que BigQuery anade por defecto a los lectores y editores del proyecto."""

    return (entry.entity_type == "specialGroup" and (entry.entity_id, entry.role) in (("projectWriters", "WRITER"), ("projectReaders", "READER")))


def error_kind(error):
    """NOT_FOUND, FORBIDDEN (permisos: nunca se confunde con «no existe») o FAILED. Solo mira la clase y el codigo HTTP."""

    name, code = error.__class__.__name__, getattr(error, "code", None)

    if name == "NotFound" or code == 404:
        return "NOT_FOUND"
    if name == "Forbidden" or code == 403:
        return "FORBIDDEN"

    return "FAILED"


def write_manifest(manifest, path):
    """Guarda el manifiesto y su huella SHA256 (`<ruta>.sha256`) para detectar alteraciones o corrupcion."""

    # Cada archivo se escribe aparte y se renombra: un corte a mitad nunca deja un JSON ni una huella truncados.
    with open(f"{path}.tmp", "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2, default=str)

    with open(f"{path}.tmp", "rb") as handle:
        digest = hashlib.sha256(handle.read()).hexdigest()

    with open(f"{path}.sha256.tmp", "w", encoding="utf-8") as handle:
        handle.write(f"{digest}  {path.replace(chr(92), '/').split('/')[-1]}\n")

    os.replace(f"{path}.tmp", path)
    os.replace(f"{path}.sha256.tmp", f"{path}.sha256")

    return digest


def load_manifest(path):
    """Lee un manifiesto (v1 o v2); si existe su `.sha256` debe coincidir (si no, aborta)."""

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


def restore_plan(tier, day, existing=None, dataset=BACKUP_DATASET):
    """Orden de restauracion de las tablas de control para el respaldo de `day` (texto; no ejecuta nada).

    `existing`: nombres de snapshot disponibles (opcional). Si se da, las tablas sin snapshot se marcan como no
    disponibles (no falla) y las dinamicas `ref_ctl_*` de ese tier y dia se incorporan en su lugar del orden."""

    backup_dataset_guard(dataset)
    prefix = f"{tier}_{day:%Y%m%d}_ctl_"
    available = set(existing) if existing is not None else None
    dynamic = [name[len(prefix):] for name in available or () if name.startswith(prefix)]
    steps = []

    for position, table in enumerate(restore_order(dynamic), start=1):
        name = snapshot_name(tier, day, "ctl", table)
        klass = table_class(table)
        steps.append({"orden": position, "tabla": table, "snapshot": name, "clase": klass, "opcional": klass in ("O", "D"),
                      "disponible": None if available is None else name in available, "pii": table in PII_TABLES,
                      "sensibilidad": sensitivity(table), "destino": f"restore_{table}_1"})

    return steps


class Backups:
    def __init__(self, client, apply=False, now=None, log=print, test_dataset=None, qa_activity=None):
        self.client = client
        self.qa_activity = qa_activity_guard(qa_activity)
        self.apply = apply
        self.now = now or datetime.now(timezone.utc)
        self.log = log
        self.test_dataset = test_dataset_guard(test_dataset) if test_dataset else None
        # Prueba aislada: origen, snapshots y restauraciones en el mismo dataset sintetico.
        self.source_dataset = self.test_dataset or CONTROL_DATASET
        self.backup_dataset = self.test_dataset or BACKUP_DATASET
        self.protected_catalogs = []
        self.catalog_errors = []
        self.catalogs_skipped = []
        self.uninitialized = frozenset()

    def _query(self, statement):
        """Unico punto de envio de consultas: con actividad QA anade solo la etiqueta qa; sin ella, igual que antes."""

        if self.qa_activity is None:
            return self.client.query(statement, location=LOCATION)

        from google.cloud import bigquery

        config = bigquery.QueryJobConfig(labels={QA_LABEL_KEY: self.qa_activity})

        return self.client.query(statement, location=LOCATION, job_config=config)

    def sql(self, statement):
        # Los datos nunca viajan al log: solo sentencias DDL y conteos.
        if re.search(r"or\s+replace", statement, re.IGNORECASE):
            raise Abort("CREATE OR REPLACE esta prohibido en los respaldos.")

        self.log(f"  SQL: {statement}")
        if self.apply:
            self._query(statement).result()

    def lookup(self, ref):
        """La tabla si existe; None si no existe. Permisos u otros errores se propagan (nunca equivalen a «no existe»)."""

        try:
            return self.client.get_table(ref)
        except Exception as error:
            if error_kind(error) == "NOT_FOUND":
                return None
            raise

    def exists(self, ref):
        return self.lookup(ref) is not None

    @staticmethod
    def within_limit(expires, limit):
        """Sin vencimiento (None) nunca cumple el limite; con vencimiento, debe ser <= limite."""

        return expires is not None and expires <= limit

    # -- init -----------------------------------------------------------------------------------
    def init(self):
        ref = f"{PROJECT}.{self.backup_dataset}"

        try:
            existing = self.client.get_dataset(ref)
        except Exception as error:
            if error_kind(error) != "NOT_FOUND":
                raise
        else:
            self._review_existing_dataset(ref, existing)
            return

        self.log(f"Plan: crear el dataset {ref} ({LOCATION}), sin los accesos 'projectWriters' y 'projectReaders' por defecto "
                 f"y sin dar acceso a la cuenta de servicio de la app"
                 f"{'; prueba aislada: las tablas vencen a las 24 h' if self.test_dataset else ''}.")

        if not self.apply:
            self.log("Dry-run: no se creo nada. Usa --apply.")
            return

        from google.cloud import bigquery

        dataset = bigquery.Dataset(ref)
        dataset.location = LOCATION

        if self.test_dataset:
            dataset.description = "Prueba aislada de recuperacion de Catalog Manager (datos sinteticos). Se elimina al terminar."
            dataset.labels = {"managed_by": "catalog-manager-recovery-test"}
            dataset.default_table_expiration_ms = TEST_DATASET_EXPIRATION_MS
        else:
            dataset.description = "Respaldos (snapshots) de Catalog Manager - A-20. Vencen solos segun la retencion."
            dataset.labels = {"managed_by": "catalog-manager-backups"}

        # Los respaldos contienen usuarios y roles: solo owners del proyecto y el creador. Los accesos van EN el alta, asi no hay un instante (ni un corte posible) con lectores o
        # editores del proyecto. La marca `INIT_MARK` se pone en la misma peticion: es la evidencia de que lo que quede pendiente lo creo este script.
        dataset.access_entries = [bigquery.AccessEntry("OWNER", "specialGroup", "projectOwners"), bigquery.AccessEntry("OWNER", "userByEmail", ACCOUNT)]
        dataset.labels = {**dataset.labels, INIT_MARK: "pending"}
        self._finish_init(self.client.create_dataset(dataset))
        self.log(f"Creado {ref}.")

    def _finish_init(self, dataset):
        """Quita los accesos por defecto del proyecto que hubiera y la marca, en UNA sola actualizacion. No toca ningun otro acceso. Se puede repetir."""

        dataset.access_entries = [e for e in dataset.access_entries if not is_default_project_access(e)]
        dataset.labels = {**(dataset.labels or {}), INIT_MARK: None}
        self.client.update_dataset(dataset, ["access_entries", "labels"])

    def _review_existing_dataset(self, ref, dataset):
        """Dataset que ya existe: solo se toca si conserva la marca de un `init` sin terminar. Sin ella, unos accesos por defecto no se sabe de quien son y no se modifican."""

        if (getattr(dataset, "labels", None) or {}).get(INIT_MARK) == "pending":
            self.log(f"El dataset {ref} quedo a medio inicializar: se retiran solo 'projectWriters' y 'projectReaders' por defecto y la marca.")

            if not self.apply:
                self.log("Dry-run: no se cambio nada. Usa --apply.")
                return

            self._finish_init(dataset)
            self.log(f"Inicializacion de {ref} terminada.")
            return

        if any(is_default_project_access(e) for e in (getattr(dataset, "access_entries", None) or [])):
            raise Abort(f"El dataset {ref} ya existe y da acceso a lectores o editores del proyecto, sin marca de un init propio: no se modifica. Revise sus accesos a mano.")

        self.log(f"El dataset {ref} ya existe. Nada que hacer.")

    # -- backup ---------------------------------------------------------------------------------
    def table_events(self, catalogo_id):
        """Operaciones correctas en auditoria que solo son posibles si la tabla del catalogo existio."""

        actions = ", ".join(f"'{action}'" for action in TABLE_EVIDENCE_ACTIONS)
        statement = (f"SELECT COUNT(1) AS eventos FROM `{PROJECT}.{self.source_dataset}.auditoria` "
                     f"WHERE catalogo_id = '{uuid.UUID(str(catalogo_id))}' AND accion IN ({actions}) AND IFNULL(resultado, 'SUCCESS') = 'SUCCESS'")

        return int(list(self._query(statement).result())[0]["eventos"])

    def missing_table(self, catalogo_id, table_ref):
        """Por que no esta la tabla de un catalogo registrado: NOT_INITIALIZED (exento), EXPECTED (deberia existir) o UNDETERMINED."""

        entry = {"source": table_ref, "catalogo_id": catalogo_id, "declared_uninitialized": str(catalogo_id).lower() in self.uninitialized,
                 "table_events": None, "reason": "UNDETERMINED"}

        try:
            entry["table_events"] = self.table_events(catalogo_id)
        except Exception as error:
            entry["error"] = error.__class__.__name__
            return entry

        if entry["table_events"]:
            entry["reason"] = "EXPECTED"
        elif entry["declared_uninitialized"]:
            entry["reason"] = "NOT_INITIALIZED"

        return entry

    def catalog_rows(self):
        """Catalogos administrados a respaldar. Ademas anota en `protected_catalogs` los catalogos con `proteccion_estado`
        no nulo (si la columna existe) y en `catalog_errors` las tablas que no se pudieron comprobar."""

        ref = f"{PROJECT}.{self.source_dataset}.catalogos"
        self.protected_catalogs, self.catalog_errors, self.catalogs_skipped = [], [], []
        self.protected_organizations = []

        try:
            columns = {f.name for f in (getattr(self.lookup(ref), "schema", None) or [])}
        except Exception as error:
            # Sin esquema legible no se sabe que catalogos exigen control: la consulta sigue, pero el respaldo NO se declara completo.
            columns = set()
            self.catalog_errors.append({"source": "catalogos (esquema)", "status": error_kind(error), "error": error.__class__.__name__})
            self.log(f"  ERROR ({error_kind(error)}) al leer el esquema de {ref}; el respaldo queda INCOMPLETO.")

        protection = ", organizacion_id, proteccion_estado" if "proteccion_estado" in columns else ""
        rows = self._query(
            f"SELECT catalogo_id, proyecto_bigquery, dataset_bigquery, tabla_bigquery{protection} "
            f"FROM `{ref}`").result()
        valid = []

        for row in rows:
            try:
                state = row["proteccion_estado"]
            except (KeyError, IndexError):
                state = None             # la columna no existe en estas filas: no cuenta como fallo

            if state is not None:
                self.protected_catalogs.append(row["catalogo_id"])

                try:
                    self.protected_organizations.append(row["organizacion_id"])
                except (KeyError, IndexError):
                    pass

            if self.test_dataset:
                continue                 # prueba aislada: nunca se tocan tablas de catalogo reales

            table_ref = f"{row['proyecto_bigquery']}.{row['dataset_bigquery']}.{row['tabla_bigquery']}"

            try:
                table = self.client.get_table(table_ref)
            except Exception as error:
                kind = error_kind(error)

                if kind != "NOT_FOUND":
                    self.catalog_errors.append({"source": table_ref, "status": kind, "error": error.__class__.__name__})
                    self.log(f"  ERROR ({kind}) al comprobar {table_ref}; el respaldo queda INCOMPLETO.")
                    continue

                # Solo se exime un catalogo declarado sin inicializar y sin rastro de que la tabla haya existido; cualquier otra ausencia deja el respaldo incompleto.
                entry = self.missing_table(row["catalogo_id"], table_ref)
                self.catalogs_skipped.append(entry)
                self.log(f"  OMITIDO {table_ref}: la tabla no existe ({entry['reason']}).")
                continue

            labels = table.labels or {}

            if labels.get(MANAGED_LABEL[0]) != MANAGED_LABEL[1] or labels.get("catalogo_id") != row["catalogo_id"]:
                # La tabla existe y tiene datos que NO se copian: el respaldo queda incompleto.
                self.catalogs_skipped.append({"source": table_ref, "catalogo_id": row["catalogo_id"], "reason": "UNMANAGED"})
                self.log(f"  OMITIDO {table_ref}: sin las etiquetas managed_by/catalogo_id (A-06); no es una tabla administrada. El respaldo queda INCOMPLETO.")
                continue

            valid.append({"catalogo_id": row["catalogo_id"], "proyecto": row["proyecto_bigquery"],
                          "dataset": row["dataset_bigquery"], "tabla": row["tabla_bigquery"]})

        return valid

    def discover(self):
        """Lista (paginado, sin SQL) SOLO el dataset de control de origen y clasifica los nombres:
        `ref_ctl_[co]_<32 hex>` exacto -> dinamica; tabla conocida -> nada; cualquier otro -> no clasificada (aviso)."""

        found = {"dynamic": [], "unclassified": [], "complete": False, "pages": 0, "error": None}

        try:
            iterator = self.client.list_tables(f"{PROJECT}.{self.source_dataset}", page_size=DISCOVERY_PAGE_SIZE)
            pages = getattr(iterator, "pages", None)

            for page in (pages if pages is not None else [iterator]):
                found["pages"] += 1

                for entry in page:
                    name = entry.table_id

                    if name in ALL_CONTROL_TABLES:
                        continue
                    if is_reference_control(name):
                        found["dynamic"].append(name)
                    elif self.test_dataset and (SNAPSHOT_NAME.fullmatch(name) or name.startswith("restore_")):
                        continue         # en la prueba aislada los snapshots/restores conviven con el origen
                    else:
                        found["unclassified"].append(name)

            found["complete"] = True
        except Exception as error:
            found["error"] = {"status": error_kind(error), "error": error.__class__.__name__}

        found["dynamic"] = sorted(set(found["dynamic"]))
        found["unclassified"] = sorted(set(found["unclassified"]))

        return found

    def backup(self, tier, with_hash=False, require=(), max_dynamic=DEFAULT_MAX_DYNAMIC, manifest_path=None,
               pii_retention_days=None, uninitialized=()):
        """Crea (o planifica) los snapshots. Devuelve el manifiesto v2; `manifest["exit_code"]` es 0 o 2.
        Con `manifest_path`, el manifiesto se guarda tras cada tabla y, pase lo que pase, en un `finally`
        (`interrupted=true` si una excepcion corto el respaldo)."""

        require = validate_require(require)
        days_guard("--pii-retention-days", pii_retention_days, max(RETENTION_DAYS.values()))

        if not isinstance(max_dynamic, int) or max_dynamic < 0:
            raise Abort("--max-dynamic debe ser un entero mayor o igual que 0.")

        try:
            self.uninitialized = frozenset(str(uuid.UUID(str(value))) for value in uninitialized)
        except (ValueError, AttributeError, TypeError):
            raise Abort("--uninitialized solo admite identificadores de catalogo (UUID).") from None

        tier = resolve_tier(tier, self.now.date())
        backup_id = f"{self.now:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"
        manifest = {
            "schema_version": SCHEMA_VERSION, "backup_id": backup_id, "timestamp": self.now.isoformat(), "tier": tier,
            "dry_run": not self.apply, "source_dataset": self.source_dataset, "backup_dataset": self.backup_dataset,
            "test_mode": bool(self.test_dataset), "test_retention_limit": None, "required_by_flag": require, "max_dynamic": max_dynamic,
            "dynamic_discovered": [], "dynamic_over_limit": False, "unclassified_tables": [], "discovery_complete": False,
            "discovery_pages": 0, "discovery_error": None, "catalogs_read_complete": False, "catalog_errors": [],
            "catalogs_skipped": [], "uninitialized_declared": sorted(self.uninitialized),
            "missing_reference_controls": [], "missing_required": [], "missing_optional": [], "forbidden": [], "failed": [],
            "interrupted": True, "completed_items": 0, "complete": False, "exit_code": 2, "items": [],
        }
        finished = False

        if pii_retention_days is not None:
            manifest["pii_retention_days"] = pii_retention_days

        retention_limit = test_retention_limit(self.now) if self.test_dataset else None

        if retention_limit is not None:
            manifest["test_retention_limit"] = timestamp_text(retention_limit)

        try:
            catalogs = []

            try:
                catalogs = self.catalog_rows()
                manifest["catalogs_read_complete"] = True
            except Abort:
                raise
            except Exception as error:
                manifest["catalog_errors"].append({"source": "catalogos", "status": error_kind(error), "error": error.__class__.__name__})
                self.log(f"  ERROR ({error_kind(error)}) al leer catalogos: sin tablas de catalogo; el respaldo queda INCOMPLETO.")

            manifest["catalog_errors"] += self.catalog_errors
            manifest["catalogs_skipped"] += self.catalogs_skipped
            found = self.discover()
            manifest.update(dynamic_discovered=found["dynamic"], unclassified_tables=found["unclassified"],
                            discovery_complete=found["complete"], discovery_pages=found["pages"], discovery_error=found["error"])
            dynamic = found["dynamic"]

            if len(dynamic) > max_dynamic:
                manifest["dynamic_over_limit"] = True
                self.log(f"ATENCION: {len(dynamic)} tablas ref_ctl_* superan --max-dynamic={max_dynamic}; no se crea ningun snapshot dinamico.")
                dynamic = []

            if found["error"]:
                self.log(f"ATENCION: descubrimiento de {self.source_dataset} INCOMPLETO ({found['error']['status']}, "
                         f"{found['error']['error']}, tras {found['pages']} paginas); el respaldo no se declara completo.")
            if found["unclassified"]:
                self.log(f"  Aviso: {len(found['unclassified'])} tablas no clasificadas en {self.source_dataset} (no se respaldan): "
                         f"{', '.join(found['unclassified'])}")

            if self.protected_catalogs:
                discovered = set(found["dynamic"])
                missing = {reference_control_for_catalog(c) or f"catalogo_id_invalido_{i}"
                           for i, c in enumerate(self.protected_catalogs) if reference_control_for_catalog(c) not in discovered}
                # Un catalogo protegido tiene ademas el control de su organizacion (las operaciones de estructura y estado lo toman primero).
                missing |= {reference_control_for_organization(o) or "organizacion_id_invalido"
                            for o in self.protected_organizations if reference_control_for_organization(o) not in discovered}
                manifest["missing_reference_controls"] = sorted(missing)

                if manifest["missing_reference_controls"]:
                    self.log(f"ATENCION: catalogos protegidos sin su tabla de control: {manifest['missing_reference_controls']}.")

            items = plan_items(catalogs, tier, self.now, required=require, dynamic=dynamic,
                               source_dataset=self.source_dataset, backup_dataset=self.backup_dataset,
                               pii_retention_days=pii_retention_days, retention_limit=retention_limit)
            manifest["items"] = items
            retention = f"retencion={RETENTION_DAYS[tier]} dias"

            if retention_limit is not None:
                retention = f"retencion={RETENTION_DAYS[tier]} dias del nivel, limitada a 24 h por la prueba aislada (hasta {timestamp_text(retention_limit)})"

            if retention_limit is None and pii_retention_days is not None and pii_retention_days < RETENTION_DAYS[tier]:
                retention += f" (datos personales: {pii_retention_days} dias, solo en snapshots nuevos)"

            self.log(f"Respaldo {backup_id} | tier={tier} | {retention} | {len(items)} tablas "
                     f"({len(dynamic)} dinamicas){' | PRUEBA AISLADA ' + self.backup_dataset if self.test_dataset else ''}")

            for item in items:
                self.backup_item(item, tier, with_hash, pii_retention_days, retention_limit)
                manifest["completed_items"] += 1

                if manifest_path:
                    write_manifest(manifest, manifest_path)      # incremental: un corte duro deja interrupted=true

            finished = True
        finally:
            self.finalize(manifest, interrupted=not finished)

            if manifest_path:
                write_manifest(manifest, manifest_path)

        return manifest

    def backup_item(self, item, tier, with_hash, pii_retention_days=None, retention_limit=None):
        """Respalda una tabla. Un fallo de esta tabla queda en su estado (FORBIDDEN / FAILED) y no detiene las demas."""

        try:
            source = self.client.get_table(item["source"])
        except Exception as error:
            kind = error_kind(error)

            if kind == "NOT_FOUND":
                # Tabla ausente: nunca interrumpe el resto del respaldo ni se pasa por alto en silencio.
                item["status"] = "MISSING_REQUIRED" if item["required"] else "SKIPPED_MISSING_OPTIONAL"
                condition = ACTIVATION_CONDITIONS.get(item.get("table"))
                self.log(f"  {'FALTA (esperada)' if item['required'] else 'omitida (aun no existe)'}: {item['source']}"
                         f"{f' [pasa a esperada cuando: {condition}]' if condition and not item['required'] else ''}")
            else:
                item.update(status=kind, stage="source", error=error.__class__.__name__)
                self.log(f"  {kind} al leer {item['source']} ({error.__class__.__name__}); no se trata como ausente.")
            return

        try:
            item["stage"] = "metadata"
            item.update(rows=source.num_rows, bytes=source.num_bytes, schema_sha256=schema_signature(source))
            existing = self.lookup(item["snapshot"])

            if existing is not None:
                item.pop("stage", None)
                item["status"] = "SKIPPED_EXISTS"
                item["snapshot_time"] = snapshot_time(existing)
                item["snapshot_rows"] = getattr(existing, "num_rows", None)          # las del snapshot; `rows` son las del origen AHORA
                note = ""
                # El snapshot no se modifica: se anota su vencimiento REAL (metadatos), nunca el planificado ni el solicitado.
                current = getattr(existing, "expires", None)
                item["expires"] = timestamp_text(current) if current else None

                if pii_retention_days is not None and item["pii"]:
                    note = (f" (sin cambios: --pii-retention-days no modifica snapshots ya creados; "
                            f"vence: {item['expires'] or 'no comprobado'})")
                elif retention_limit is not None:
                    note = f" (vence: {item['expires'] or 'no comprobado'})"

                if retention_limit is not None and not self.within_limit(current, retention_limit):
                    # Incumplimiento de la prueba aislada: se informa, no se oculta ni se corrige (el snapshot no se toca).
                    item["retention_exceeds_limit"] = True
                    note += (f" (INCUMPLE la retencion de 24 h de la prueba aislada: vence {item['expires'] or 'nunca/no comprobado'}; "
                             f"no se modifica; espere su vencimiento o retirelo a mano con una autorizacion especifica)")

                self.log(f"  existe, se omite: {item['snapshot']}{note}")
                return

            pairs = [("backup_tier", tier), ("backup_of", "catalog-manager"), ("backup_kind", item["kind"]),
                     ("backup_pii", "true" if item["pii"] else "false")]

            if item["sensitivity"]:
                pairs.append(("backup_sensitivity", item["sensitivity"]))

            labels = "[" + ",".join(f'("{key}","{value}")' for key, value in pairs) + "]"

            if retention_limit is not None and not self.within_limit(parse_timestamp(item["expires"]), retention_limit):
                raise Abort(f"Prueba aislada: el vencimiento {item['expires']} de {item['snapshot']} supera el limite de 24 h. No se crea.")

            item["stage"] = "snapshot"
            self.sql(f"CREATE SNAPSHOT TABLE `{item['snapshot']}` CLONE `{item['source']}` "
                     f"OPTIONS(expiration_timestamp=TIMESTAMP '{item['expires']}', labels={labels})")
            item["status"] = "CREATED" if self.apply else "PLANNED"

            if self.apply:
                item["stage"] = "post_create"
                created = self.client.get_table(item["snapshot"])
                item["snapshot_rows"] = created.num_rows
                item["snapshot_schema_sha256"] = schema_signature(created)
                item["snapshot_time"] = snapshot_time(created)

                if retention_limit is not None:
                    real = getattr(created, "expires", None)
                    item["expires_real"] = timestamp_text(real) if real else None

                    if not self.within_limit(real, retention_limit):
                        item["retention_exceeds_limit"] = True
                        self.log(f"  ATENCION: {item['snapshot']} vence {item['expires_real'] or 'nunca'}, mas alla de las 24 h de la prueba aislada.")

                if with_hash:
                    item["hash_logico"] = self.fingerprint(item["snapshot"])[1]

            item.pop("stage", None)
        except Abort:
            raise
        except Exception as error:
            kind = error_kind(error)
            item.update(status="FORBIDDEN" if kind == "FORBIDDEN" else "FAILED", error=error.__class__.__name__,
                        snapshot_created=item.get("status") == "CREATED")
            self.log(f"  {item['status']} en {item['source']} ({error.__class__.__name__}, etapa {item.get('stage')}).")

    def finalize(self, manifest, interrupted):
        """Resume estados, decide si el respaldo es completo y fija el codigo de salida (0 o 2)."""

        items = manifest["items"]

        for item in items:
            item.setdefault("status", "PENDING")             # no procesada (respaldo interrumpido)

            # Con --pii-retention-days solo se afirma un vencimiento planificado, creado o leido de los metadatos.
            if ("pii_retention_days" in manifest and item["status"] not in ("PLANNED", "CREATED", "SKIPPED_EXISTS")
                    and not item.get("snapshot_created")):
                item["expires"] = None

        name = lambda item: item.get("table") or item["source"]
        by_status = lambda status: sorted(name(i) for i in items if i["status"] == status)
        manifest.update(interrupted=interrupted, missing_required=by_status("MISSING_REQUIRED"),
                        missing_optional=by_status("SKIPPED_MISSING_OPTIONAL"), forbidden=by_status("FORBIDDEN"),
                        failed=by_status("FAILED"))
        problems = {
            "interrumpido": interrupted, "faltan_esperadas": bool(manifest["missing_required"]),
            "permisos_insuficientes": bool(manifest["forbidden"]), "tablas_fallidas": bool(manifest["failed"]),
            "descubrimiento_incompleto": not manifest["discovery_complete"], "tope_dinamicas": manifest["dynamic_over_limit"],
            "controles_de_referencia_faltantes": bool(manifest["missing_reference_controls"]),
            "retencion_de_prueba_excedida": any(i.get("retention_exceeds_limit") for i in items),
            "catalogos_incompletos": not manifest["catalogs_read_complete"] or bool(manifest["catalog_errors"]),
            "catalogos_sin_administrar": any(c["reason"] == "UNMANAGED" for c in manifest["catalogs_skipped"]),
            "catalogos_sin_tabla": any(c["reason"] in ("EXPECTED", "UNDETERMINED") for c in manifest["catalogs_skipped"]),
        }
        manifest["problems"] = sorted(k for k, v in problems.items() if v)
        manifest["complete"] = not manifest["problems"]
        manifest["exit_code"] = 0 if manifest["complete"] else 2

        if items:
            self.log(f"Resumen: " + ", ".join(f"{s}={sum(1 for i in items if i['status'] == s)}"
                                               for s in sorted({i['status'] for i in items})))
        repeated = sum(1 for i in items if i["status"] == "SKIPPED_EXISTS")

        if manifest["tier"] == "manual" and repeated:
            self.log(f"ATENCION: {repeated} tablas ya tenian un snapshot manual de hoy y NO se volvieron a copiar; no reflejan el estado "
                     f"actual (revise snapshot_time en el manifiesto antes de una operacion destructiva o una reversa).")
        if manifest["missing_required"]:
            self.log(f"ATENCION: faltan tablas esperadas {manifest['missing_required']}; el respaldo esta INCOMPLETO (codigo de salida 2).")
        if not manifest["complete"]:
            self.log(f"Respaldo INCOMPLETO (codigo de salida 2): {', '.join(manifest['problems'])}.")

    # -- restore / verify / drop ----------------------------------------------------------------
    def restore(self, snapshot, target, expire_days=None):
        source = snapshot_guard(snapshot, self.backup_dataset)
        destination = restore_target_guard(target, self.backup_dataset)
        days_guard("--expire-days", expire_days, 30)      # tambien al usar la clase directamente (sin pasar por la CLI)

        if expire_days is not None and self.test_dataset and expire_days > TEST_DATASET_MAX_EXPIRE_DAYS:
            raise Abort(f"--expire-days {expire_days} alargaria la retencion: en la prueba aislada las tablas vencen a las "
                        f"24 h (maximo {TEST_DATASET_MAX_EXPIRE_DAYS}).")

        existing = self.lookup(source) if self.apply else None

        if self.apply and existing is None:
            raise Abort(f"El snapshot {source} no existe.")
        if self.apply and self.exists(destination):
            raise Abort(f"{destination} ya existe: no se sobrescribe.")

        options = ""
        # Un clon no hereda el vencimiento del snapshot: sin esta opcion la copia restaurada vive hasta `drop-restore`.
        # En la prueba aislada el vencimiento es SIEMPRE explicito y nunca pasa de 24 h (con o sin --expire-days).
        days = expire_days if expire_days is not None else (TEST_DATASET_MAX_EXPIRE_DAYS if self.test_dataset else None)

        if days is not None:
            expires = self.now + timedelta(days=days)

            if self.test_dataset:
                expires = min(expires, test_retention_limit(self.now))

            # La copia tampoco vive mas que su snapshot (vencimiento del nivel o acortado por datos personales).
            limit = getattr(existing, "expires", None)

            if limit is not None and limit < expires:
                expires = limit
                origin = f"--expire-days {expire_days}" if expire_days is not None else "Vencimiento de 24 h de la prueba"
                self.log(f"  {origin} recortado: el snapshot vence antes; la copia vence con el, "
                         f"el {timestamp_text(limit)}.")
            elif not self.apply:
                self.log("  Dry-run: no se consulto el snapshot; con --apply la copia no vencera despues que el.")

            options = f" OPTIONS(expiration_timestamp=TIMESTAMP '{timestamp_text(expires)}')"

        self.sql(f"CREATE TABLE `{destination}` CLONE `{source}`{options}")

        return destination

    def fingerprint(self, ref):
        row = list(self._query(
            f"SELECT COUNT(*) AS n, BIT_XOR(FARM_FINGERPRINT(TO_JSON_STRING(t))) AS h FROM `{ref}` AS t").result())[0]

        return row["n"], row["h"]

    def verify(self, snapshot, target, manifest=None):
        """Compara snapshot y restore (esquema, particion, filas, hash logico) y, con manifiesto, lo registrado al respaldar."""

        source = snapshot_guard(snapshot, self.backup_dataset)
        destination = restore_target_guard(target, self.backup_dataset)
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
        destination = restore_target_guard(target, self.backup_dataset)
        self.sql(f"DROP TABLE `{destination}`")

    def list(self):
        rows = self._query(
            f"SELECT table_name, creation_time, ddl FROM `{PROJECT}.{self.backup_dataset}.INFORMATION_SCHEMA.TABLES` "
            f"WHERE table_type = 'SNAPSHOT' ORDER BY table_name").result()

        return [r["table_name"] for r in rows]


def build_client():
    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    return bigquery.Client(project=PROJECT, credentials=Credentials(check_identity()), location=LOCATION)


def read_snapshot_list(path):
    """Nombres de snapshot de un archivo local (uno por linea, p. ej. la salida de `list`); ignora lo que no cumple el patron."""

    with open(path, encoding="utf-8") as handle:
        return {line.strip() for line in handle if SNAPSHOT_NAME.fullmatch(line.strip())}


def main(argv=None, client=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("init", "backup", "list", "restore", "restore-plan", "verify", "drop-restore"))
    parser.add_argument("--apply", action="store_true", help="ejecuta (por defecto solo muestra el plan)")
    parser.add_argument("--tier", choices=TIERS, default="auto")
    parser.add_argument("--snapshot")
    parser.add_argument("--target")
    parser.add_argument("--manifest", help="backup --apply: ruta donde guardar el manifiesto JSON y su .sha256 (no versionar); verify: manifiesto contra el que comparar")
    parser.add_argument("--with-hash", action="store_true", help="backup --apply: guarda tambien el hash logico de cada snapshot (lee las tablas)")
    parser.add_argument("--uninitialized", action="append", default=[], metavar="CATALOGO_ID",
                        help="backup: declara que este catalogo registrado todavia no tiene tabla porque nunca se inicializo (repetible)")
    parser.add_argument("--require", action="append", default=[], metavar="TABLA",
                        help=f"backup: vuelve esperada una opcional en esta ejecucion (repetible): {', '.join(OPTIONAL_CONTROL_TABLES)}")
    parser.add_argument("--max-dynamic", type=int, default=DEFAULT_MAX_DYNAMIC,
                        help=f"backup: tope de tablas ref_ctl_* descubiertas (por defecto {DEFAULT_MAX_DYNAMIC}); si se supera, codigo 2 y ningun snapshot dinamico")
    parser.add_argument("--test-dataset", help="prueba aislada: dataset catalog_manager_recovery_test_<sufijo> (origen, snapshots y restauraciones)")
    parser.add_argument("--qa-activity", help=f"etiqueta de trabajo qa=<actividad> en cada consulta (K04); tambien {QA_ENV_VAR}. "
                                              "Solo [a-z0-9_-], hasta 63 caracteres. Sin ella no se etiqueta")
    parser.add_argument("--snapshot-date", help="restore-plan: fecha YYYYMMDD del respaldo")
    parser.add_argument("--snapshot-list", help="restore-plan: archivo local con los snapshots existentes (salida de `list`); marca los no disponibles")
    parser.add_argument("--pii-retention-days", type=int, help="backup: acorta el vencimiento de los snapshots con datos personales (por defecto no cambia)")
    parser.add_argument("--expire-days", type=int, help="restore: la copia restaurada vence sola en N dias (1-30; por defecto no vence). Nunca despues "
                                                          "que su snapshot; con --test-dataset solo 1")
    parser.add_argument("--environment", help="obligatorio con --apply: production (A-21)")
    args = parser.parse_args(argv)

    try:
        # Estos respaldos son de PRODUCCION: escribir exige decirlo; DEV no tiene modo propio.
        if args.environment not in (None, "production"):
            raise Abort(f"Este script solo opera sobre production; no tiene modo '{args.environment}'.")
        if args.apply and args.environment != "production":
            raise Abort("Escribir exige --environment production. No se hace nada.")

        test_dataset = test_dataset_guard(args.test_dataset) if args.test_dataset is not None else None
        qa_activity = qa_activity_guard(args.qa_activity if args.qa_activity is not None else (os.environ.get(QA_ENV_VAR) or None))
        require = validate_require(args.require)
        pii_retention_days = days_guard("--pii-retention-days", args.pii_retention_days, max(RETENTION_DAYS.values()))
        expire_days = days_guard("--expire-days", args.expire_days, 30)

        if pii_retention_days and args.command != "backup":
            raise Abort("--pii-retention-days solo aplica a backup.")
        if expire_days and args.command != "restore":
            raise Abort("--expire-days solo aplica a restore.")

        if require and args.command != "backup":
            raise Abort("--require solo aplica a backup.")
        if args.max_dynamic < 0:
            raise Abort("--max-dynamic debe ser un entero mayor o igual que 0.")

        if args.command == "restore-plan":
            # Solo texto: no abre sesion ni consulta BigQuery.
            if not args.snapshot_date or not re.fullmatch(r"\d{8}", args.snapshot_date):
                raise Abort("restore-plan requiere --snapshot-date YYYYMMDD.")

            tier = "daily" if args.tier == "auto" else args.tier
            day = datetime.strptime(args.snapshot_date, "%Y%m%d").date()
            existing = read_snapshot_list(args.snapshot_list) if args.snapshot_list else None
            extra = f" --test-dataset {test_dataset}" if test_dataset else ""

            for step in restore_plan(tier, day, existing, dataset=test_dataset or BACKUP_DATASET):
                note = {"O": " (opcional: solo si existe el snapshot)", "D": " (dinamica: control de llaves de referencia)"}.get(step["clase"], "")
                flags = (" [datos personales]" if step["pii"] else "") + (" [rutas de archivo]" if step["sensibilidad"] else "")

                if step["disponible"] is False:
                    print(f"{step['orden']:>2}. {step['tabla']}{note}{flags}\n    NO DISPONIBLE: no existe el snapshot {step['snapshot']}")
                    continue

                print(f"{step['orden']:>2}. {step['tabla']}{note}{flags}\n    restore --snapshot {step['snapshot']} "
                      f"--target {step['destino']} --apply --environment production{extra}")
            return

        backups = Backups(client or build_client(), apply=args.apply, test_dataset=test_dataset, qa_activity=qa_activity)

        if args.command == "init":
            backups.init()
        elif args.command == "backup":
            try:
                manifest = backups.backup(args.tier, with_hash=args.with_hash, require=require, max_dynamic=args.max_dynamic, uninitialized=args.uninitialized,
                                          manifest_path=args.manifest if args.apply else None,
                                          pii_retention_days=pii_retention_days)
            except Abort:
                raise
            except Exception as error:
                # Solo la clase del error: los mensajes de la API pueden incluir cuentas o rutas.
                print(f"Respaldo INTERRUMPIDO ({error.__class__.__name__}); el manifiesto (si se pidio) queda con interrupted=true.",
                      file=sys.stderr)
                sys.exit(2)

            if args.manifest and args.apply:
                print(f"Manifiesto: {args.manifest} (+ .sha256)")
            elif not args.apply:
                print("Dry-run: no se creo ningun snapshot. Usa --apply.")

            if manifest["exit_code"]:
                sys.exit(2)
        elif args.command == "list":
            print("\n".join(backups.list()) or "Sin snapshots.")
        elif args.command in ("restore", "verify", "drop-restore"):
            if args.command != "drop-restore" and not args.snapshot or not args.target:
                raise Abort("Se requieren --snapshot (salvo drop-restore) y --target.")
            if args.command == "restore":
                backups.restore(args.snapshot, args.target, expire_days=expire_days)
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
