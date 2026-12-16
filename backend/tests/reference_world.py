"""Ayuda de pruebas: BigQuery SIMULADO, con estado, para CAT-LOOKUP etapa 1 (llave de referencia y tablas de control). Sin red.

ES UNA SIMULACION: no ejecuta SQL ni demuestra el comportamiento real de BigQuery (eso es CL-11 / CL-17, validacion DEV pendiente de autorizacion). Modela de forma explicita lo medido en el
spike de DEV (§25) y el contrato de las transacciones del servicio:

  * Tablas de control `ref_ctl_c_*` / `ref_ctl_o_*` con UNA fila y una version. `CREATE TABLE IF NOT EXISTS ... AS SELECT` crea la tabla con una fila o no hace nada (informa CREATE / SKIP).
  * Transaccion (script con BEGIN): toma los controles en el orden del script; tabla ausente -> NotFound; fila ausente -> RAISE REFERENCE_CONTROL_MISSING. Instantanea en BEGIN: si otra
    transaccion CONFIRMO sobre alguno de esos controles antes del COMMIT, esta aborta («concurrent update»): gana la primera que confirma. Todo se aplica solo en el COMMIT.
  * Las comprobaciones de la transaccion repiten la semantica del SQL del servicio (catalogo, campo, reserva, conteos de datos con `normalize_key`, referencias entrantes).
  * Ganchos de un solo uso (`hooks["before_commit"]`) simulan otra operacion que confirma en medio; `abort_next` fuerza abortos por concurrencia.
"""

import copy
import json
import os
import re
import uuid
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from google.api_core.exceptions import BadRequest, NotFound

    from app.services import reference_keys as rk

ORG = "0f0e0d0c-0b0a-4909-8807-060504030201"
CAT = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
OTHER_CAT = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
F_CODE = "f0000000-0000-4000-8000-000000000001"     # STRING candidato a llave
F_NUM = "f0000000-0000-4000-8000-000000000002"      # INT64 candidato a llave
F_NAME = "f0000000-0000-4000-8000-000000000003"     # STRING de presentacion
F_DATE = "f0000000-0000-4000-8000-000000000004"     # DATE: tipo no soportado
F_CALC = "f0000000-0000-4000-8000-000000000005"     # calculado
F_OLD = "f0000000-0000-4000-8000-000000000006"      # inactivo

CONCURRENT = "Transaction is aborted due to concurrent update against table base-maestra-gn.catalog_manager.ref_ctl_c_x"

CONTROL_NAME = re.compile(r"ref_ctl_[co]_[0-9a-f]{32}")
LOCK_RE = re.compile(r"UPDATE `[^`]+\.(ref_ctl_[co]_[0-9a-f]{32})` SET version = version \+ 1, updated_at = CURRENT_TIMESTAMP\(\) WHERE scope_id = '([0-9a-f-]{36})';")


def control_name(scope: str, identifier: str) -> str:
    return ("ref_ctl_c_" if scope == "catalog" else "ref_ctl_o_") + uuid.UUID(identifier).hex


def field(campo_id, nombre, tipo, activo=True, clave_negocio=False, clave_referencia=None, calculo=None):
    return {"campo_id": campo_id, "nombre_campo": nombre, "tipo": tipo, "activo": activo, "clave_negocio": clave_negocio, "clave_referencia": clave_referencia, "calculo": calculo}


def base_fields():
    return [
        field(F_CODE, "CODIGO", "STRING"),
        field(F_NUM, "NUMERO", "INT64"),
        field(F_NAME, "NOMBRE", "STRING"),
        field(F_DATE, "FECHA", "DATE"),
        field(F_CALC, "TOTAL", "INT64", calculo={"op": "add"}),
        field(F_OLD, "VIEJO", "STRING", activo=False),
    ]


def base_rows():
    return [
        {"registro_id": "r1", "CODIGO": "A-01", "NUMERO": 1, "NOMBRE": "Uno"},
        {"registro_id": "r2", "CODIGO": "a-02", "NUMERO": 2, "NOMBRE": "Dos"},
        {"registro_id": "r3", "CODIGO": " B-03 ", "NUMERO": 3, "NOMBRE": "Tres"},
    ]


class Job:
    def __init__(self, rows=None, ddl=None):
        self.rows = rows or []
        self.ddl_operation_performed = ddl

    def result(self):
        return self.rows


class Row(dict):
    def items(self):
        return super().items()


def params_of(job_config) -> dict:
    return {p.name: p.value for p in (getattr(job_config, "query_parameters", None) or [])}


class ReferenceWorld:
    """BigQuery simulado. `calls` registra (clase, sql). `controls` = {nombre: {"rows": n, "version": v}}."""

    def __init__(self, *, historic=False, conserva_bajas=True, tipo_catalogo="normal", activo=True):
        self.catalogs = {
            CAT: {
                "catalogo_id": CAT, "organizacion_id": ORG, "activo": activo, "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t",
                "tipo_catalogo": tipo_catalogo, "modo_vigencia": "historico" if historic else "actual", "conserva_bajas": conserva_bajas,
                "borrado_solicitado": False, "borrado_estado": None, "proteccion_estado": "PROTEGIDO",
            },
            OTHER_CAT: {
                "catalogo_id": OTHER_CAT, "organizacion_id": ORG, "activo": True, "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t2",
                "tipo_catalogo": "normal", "modo_vigencia": "actual", "conserva_bajas": True, "borrado_solicitado": False, "borrado_estado": None, "proteccion_estado": "PROTEGIDO",
            },
        }
        self.fields = {CAT: base_fields(), OTHER_CAT: [field("f9000000-0000-4000-8000-000000000009", "CLAVE", "STRING")]}
        self.origin = {CAT: base_rows(), OTHER_CAT: [{"registro_id": "o1", "CLAVE": "X"}]}
        self.references = []                 # contratos v1 de campos REFERENCIA de otros catalogos (etapas 2+): solo se cuentan
        self.reservations = []               # filas de catalog_reference_reservations
        self.controls: dict = {}
        self.calls: list = []
        self.scripts: list = []
        self.lock_orders: list = []
        self.hooks: dict = {}
        self.abort_next = 0
        self.commits = 0
        self.skip_create = set()             # nombres cuya creacion informa SKIP (otro proceso la creo primero)

    # --- utilidades -----------------------------------------------------------------------------------------------------

    def catalog_of_table(self, table: str) -> str:
        name = table.split(".")[-1]

        for catalog_id, row in self.catalogs.items():
            if row["tabla_bigquery"] == name:
                return catalog_id

        raise AssertionError(f"tabla desconocida {table}")

    def key_field(self, catalog_id: str, column: str) -> dict:
        return next(f for f in self.fields[catalog_id] if f["nombre_campo"] == column)

    def stats(self, catalog_id: str, column: str) -> dict:
        """Misma definicion que `_stats_sql`, evaluada con la normalizacion del backend (simulacion)."""

        key_field = self.key_field(catalog_id, column)
        key_type = key_field["tipo"].upper()
        historic = self.catalogs[catalog_id]["modo_vigencia"] == "historico"
        groups: dict = {}
        n_null = n_invalid = 0
        entities = set()
        reserved_hits = 0
        reserved: dict = {}

        for reservation in self.reservations:
            if reservation["catalogo_id"] == catalog_id:
                reserved.setdefault(reservation["llave_normalizada"], []).append(reservation["entidad"])

        for row in self.origin[catalog_id]:
            raw = row.get(column)
            entity = None if raw is None else (str(raw) if historic else row["registro_id"])

            if historic and raw is None:
                entity = None
            elif not historic:
                entity = row["registro_id"]

            try:
                key = rk.normalize_key(raw, key_type)
            except ValueError:
                n_invalid += 1
                key = "\x00invalid"

            if entity is not None:
                entities.add(entity)

            if key is None:
                n_null += 1
                continue

            groups.setdefault(key, {"entities": set(), "shown": str(raw)})["entities"].add(entity)
            rkey = str(key) if key_type == "INT64" else key

            reserved_hits += sum(1 for owner in reserved.get(rkey, ()) if owner != entity)

        dups = sorted(group["shown"] for key, group in groups.items() if len(group["entities"]) > 1)

        return {"n_rows": len(entities), "n_null": n_null, "n_invalid": n_invalid, "n_dup": len(dups), "n_reserved": reserved_hits, "dup_examples": dups[:rk.MAX_EXAMPLES]}

    def incoming(self, catalog_id: str) -> int:
        from app.services import reference_dimensions

        # Los consumidores con expresion SQL se evaluan dentro de la misma consulta que las referencias entrantes: aqui su conteo en Python hace de resultado de esa expresion.
        external = sum(consumer.counter(catalog_id) for consumer in reference_dimensions.consumers().values() if consumer.sql)

        return sum(1 for contract in self.references if contract.get("catalogo_id") == catalog_id) + external

    def reserve(self, catalog_id: str, campo_id: str, column: str) -> None:
        key_type = self.key_field(catalog_id, column)["tipo"].upper()
        historic = self.catalogs[catalog_id]["modo_vigencia"] == "historico"

        present = {(r["catalogo_id"], r["llave_normalizada"], r["entidad"]) for r in self.reservations}

        for row in self.origin[catalog_id]:
            key = rk.normalize_key(row.get(column), key_type)

            if key is None:
                continue

            entry = {"catalogo_id": catalog_id, "campo_id": campo_id, "llave_normalizada": str(key), "entidad": str(row[column]) if historic else row["registro_id"]}
            identity = (catalog_id, entry["llave_normalizada"], entry["entidad"])

            if identity not in present:
                present.add(identity)
                self.reservations.append(entry)

    # --- cliente ---------------------------------------------------------------------------------------------------------

    def get_table(self, ref):
        raise AssertionError(f"get_table inesperado: {ref}")

    def query(self, sql, job_config=None, **_):
        text = " ".join(sql.split())
        params = params_of(job_config)

        if "BEGIN TRANSACTION" in text:
            self.calls.append(("transaction", text))
            self.scripts.append(sql)
            return self.transaction(sql, text, params)

        if text.startswith("CREATE TABLE IF NOT EXISTS"):
            name = CONTROL_NAME.search(text).group(0)
            self.calls.append(("create_control", name))

            if name in self.controls or name in self.skip_create:
                self.controls.setdefault(name, {"rows": 1, "version": 0})
                return Job(ddl="SKIP")

            self.controls[name] = {"rows": 1, "version": 0}
            return Job(ddl="CREATE")

        if text.startswith("DROP TABLE IF EXISTS"):
            name = CONTROL_NAME.search(text).group(0)
            self.calls.append(("drop_control", name))
            self.controls.pop(name, None)
            return Job()

        if text.startswith("DELETE FROM") and "catalog_reference_reservations" in text:
            self.calls.append(("delete_reservations", params["catalogo_id"]))
            self.reservations = [r for r in self.reservations if r["catalogo_id"] != params["catalogo_id"]]
            return Job()

        if text.startswith("INSERT INTO") and CONTROL_NAME.search(text):
            name = CONTROL_NAME.search(text).group(0)
            self.calls.append(("repair_row", name))

            if self.controls[name]["rows"] == 0:
                self.controls[name]["rows"] = 1

            return Job()

        if text.startswith("SELECT COUNT(*) AS n FROM `") and CONTROL_NAME.search(text):
            name = CONTROL_NAME.search(text).group(0)
            self.calls.append(("control_count", name))

            if name not in self.controls:
                raise NotFound(f"Not found: Table base-maestra-gn:catalog_manager.{name}")

            return Job([Row(n=self.controls[name]["rows"])])

        if "FROM `" in text and ".catalogos` WHERE catalogo_id = @catalogo_id LIMIT 1" in text:
            self.calls.append(("catalog_state", params["catalogo_id"]))
            row = self.catalogs.get(params["catalogo_id"])
            return Job([Row(copy.deepcopy(row))] if row else [])

        if "clave_referencia," in text and ".catalogos_campos` WHERE catalogo_id = @catalogo_id" in text:
            self.calls.append(("fields", params["catalogo_id"]))
            rows = []

            for item in self.fields.get(params["catalogo_id"], []):
                row = dict(item)
                row["calculo"] = json.dumps(row["calculo"]) if row["calculo"] is not None else None
                rows.append(Row(row))

            return Job(rows)

        if "c.organizacion_id = @organizacion_id AND f.clave_referencia IS NOT NULL" in text:
            self.calls.append(("org_reserved", params["organizacion_id"]))
            count = sum(
                1 for catalog_id, row in self.catalogs.items() if row["organizacion_id"] == params["organizacion_id"]
                for item in self.fields[catalog_id] if item["clave_referencia"] is not None
            )
            return Job([Row(n=count)])

        if text.startswith("SELECT (SELECT") and "JSON_VALUE(f.referencia, '$.catalogo_id')" in text:
            self.calls.append(("incoming", params["catalogo_id"]))
            return Job([Row(n=self.incoming(params["catalogo_id"]))])

        if text.startswith("WITH res AS"):
            table = next(name for name in re.findall(r"FROM `([^`]+)`", text) if not name.endswith(".catalog_reference_reservations"))
            column = re.search(r"NORMALIZE\(`([^`]+)`|SELECT `([^`]+)` AS k", text)
            catalog_id = self.catalog_of_table(table)
            name = column.group(1) or column.group(2)
            self.calls.append(("precheck", catalog_id))
            return Job([Row(self.stats(catalog_id, name))])

        raise AssertionError(f"sentencia inesperada: {text[:120]}")

    # --- transaccion -------------------------------------------------------------------------------------------------------

    def transaction(self, sql: str, text: str, params: dict):
        if self.abort_next > 0:
            self.abort_next -= 1
            raise BadRequest(CONCURRENT)

        locks = LOCK_RE.findall(text)
        self.lock_orders.append([name for name, _ in locks])
        snapshot = {name: self.controls.get(name, {}).get("version") for name, _ in locks}

        for name, _identifier in locks:
            if name not in self.controls:
                raise NotFound(f"Not found: Table base-maestra-gn:catalog_manager.{name} was not found")

            if self.controls[name]["rows"] != 1:
                raise BadRequest(rk.REFERENCE_CONTROL_MISSING)

        catalog_id = params["catalogo_id"]
        campo_id = params["campo_id"]
        fields = self.fields[catalog_id]
        target = next((f for f in fields if f["campo_id"] == campo_id), None)
        declaring = "SET clave_referencia = TRUE" in text
        staged = None

        if declaring:
            catalog = self.catalogs.get(catalog_id)

            if not catalog or not catalog["activo"] or catalog["borrado_solicitado"] or catalog["tipo_catalogo"] != "normal" or \
                    (catalog["proyecto_bigquery"], catalog["dataset_bigquery"], catalog["tabla_bigquery"]) != (params["proyecto"], params["dataset"], params["tabla"]):
                raise BadRequest(rk.REFERENCE_TARGET_INVALID)

            if catalog["modo_vigencia"] != "historico" and not catalog["conserva_bajas"]:
                raise BadRequest(rk.REFERENCE_KEY_REQUIRES_RETENTION)

            if rk.REFERENCE_PROTECTION_REQUIRED in text and catalog.get("proteccion_estado") != "PROTEGIDO":
                raise BadRequest(rk.REFERENCE_PROTECTION_REQUIRED)

            historic_ok = True

            if "COALESCE(k.clave_negocio, FALSE) = TRUE) = 1" in text:
                keys = [f for f in fields if f["activo"] and f["clave_negocio"]]
                historic_ok = len(keys) == 1 and target is not None and target["clave_negocio"]

            if target is None or not target["activo"] or target["tipo"] != params["tipo"] or target["nombre_campo"] != params["nombre_campo"] or not historic_ok:
                raise BadRequest(rk.REFERENCE_TARGET_INVALID)

            if any(f["clave_referencia"] is not None and f["campo_id"] != campo_id for f in fields):
                raise BadRequest(rk.REFERENCE_KEY_RESERVED)

            stats = self.stats(catalog_id, target["nombre_campo"])

            for mark, value in ((rk.REFERENCE_KEY_VALUE_INVALID, stats["n_invalid"]), (rk.REFERENCE_KEY_NULL, stats["n_null"]), (rk.REFERENCE_KEY_NOT_UNIQUE, stats["n_dup"]),
                                (rk.REFERENCE_KEY_RESERVED, stats["n_reserved"])):
                if value:
                    raise BadRequest(mark)

            if stats["n_rows"] > rk.MAX_ORIGIN_ROWS:
                raise BadRequest(rk.REFERENCE_ORIGIN_TOO_LARGE)

            staged = True
        else:
            if target is None or target["clave_referencia"] is not True:
                raise BadRequest(rk.REFERENCE_KEY_NOT_DECLARED)

            if self.incoming(catalog_id) > 0:
                raise BadRequest(rk.REFERENCE_IN_USE)

            staged = False

        hook = self.hooks.pop("before_commit", None)

        if hook is not None:
            hook(self)

        if any(self.controls.get(name, {}).get("version") != version for name, version in snapshot.items()):
            raise BadRequest(CONCURRENT)                     # otra transaccion confirmo sobre un control despues de la instantanea

        # COMMIT: se aplica todo junto.
        self.reserve(catalog_id, campo_id, target["nombre_campo"])
        target["clave_referencia"] = staged

        for name, _ in locks:
            self.controls[name]["version"] += 1

        self.commits += 1

        return Job()
