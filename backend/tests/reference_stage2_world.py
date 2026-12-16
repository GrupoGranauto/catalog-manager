"""CAT-LOOKUP etapa 2: BigQuery SIMULADO con estado para las escrituras protegidas. Sin red, sin credenciales, datos sinteticos.

ES UNA SIMULACION. No ejecuta SQL: interpreta la ESTRUCTURA que cada script protegido declara en su primera linea (`-- cm_ref_plan {...}`) y, para los scripts de estructura (campos),
reconoce sus pasos por los marcadores y parametros que usan. Modela lo que el diseno supone de BigQuery y que la validacion DEV debe confirmar:
  * una transaccion (BEGIN ... COMMIT) confirma todo o nada: cualquier RAISE o aborto revierte el estado completo;
  * tomar una tabla de control que otra transaccion EN CURSO ya modifico aborta con un error de serializacion (`could not serialize access to table`);
  * una tabla de control ausente -> REFERENCE_CONTROL_MISSING.
Las interleavings concurrentes se programan con ganchos (`during_write`) y abortos programados (`aborts`).
"""

import copy
import json
import os
import re
import unicodedata
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from google.api_core.exceptions import BadRequest, NotFound

from fastapi import HTTPException

from app.config import settings
from app.services import reference_control as rc
from app.services import reference_guard as rg
from app.services import reference_import as ri_import
from app.services import reference_keys as rk
from app.services.bigquery_service import bigquery_service
from app.services.catalog_service import catalog_service
from app.utils.cache import metadata_cache

ORG = "0b5c7c3e-0000-4000-8000-00000000000a"
OTHER_ORG = "0b5c7c3e-0000-4000-8000-00000000000b"
PROJECT = "proj-sim"
DATASET = "ds_sim"
ABORT_MESSAGE = "Transaction is aborted due to concurrent update against table ref_ctl (could not serialize access to table)"


def cid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def fid(n: int) -> str:
    return f"11111111-0000-4000-8000-{n:012d}"


def business_today() -> date:
    """Fecha de negocio (America/Hermosillo: UTC-7 fijo, sin horario de verano)."""

    return datetime.now(timezone(timedelta(hours=-7))).date()


def _day(value) -> date | None:
    return date.fromisoformat(value) if isinstance(value, str) else value


def historic_open(row: dict) -> bool:
    """Version no cerrada (en vigor o programada)."""

    end = _day(row.get("_vigencia_hasta"))

    return end is None or business_today() < end


def historic_in_force(row: dict) -> bool:
    """Version EN VIGOR HOY. Una fila sembrada sin `_vigencia_desde` se da por iniciada."""

    start = _day(row.get("_vigencia_desde"))

    return (start is None or start <= business_today()) and historic_open(row)


def norm(value, tipo="STRING"):
    """Forma de comparacion (equivalente Python de rk.sql_reservation_key)."""

    if value is None:
        return None

    if str(tipo).upper() == "INT64":
        return str(value)

    cleaned = unicodedata.normalize("NFC", str(value)).strip(" ")

    return cleaned.upper() or None


class Job:
    def __init__(self, rows=None, affected=None, statement_type="SCRIPT", labels=None, error=None):
        self.rows, self.num_dml_affected_rows, self.statement_type = rows or [], affected, statement_type
        self.labels, self.state, self.error_result, self._error = labels or {}, "DONE", None, error

    def result(self, *args, **kwargs):
        if self._error is not None:
            raise self._error

        return self.rows


class Row(dict):
    def items(self):
        return dict.items(self)


def selected(sql: str, source: dict) -> Row:
    """Fila con SOLO las columnas que la consulta selecciona (como BigQuery): una lectura que no pide una columna no la recibe (R15)."""

    select_list = re.search(r"SELECT(.*?)\bFROM `", sql, re.S).group(1)
    items, depth, current = [], 0, ""

    for char in select_list:
        depth += {"(": 1, ")": -1}.get(char, 0)

        if char == "," and depth == 0:
            items.append(current)
            current = ""
        else:
            current += char

    row = Row()

    for item in (part.strip() for part in items + [current]):
        alias = re.search(r"\bAS\s+(\w+)$", item)
        name = alias.group(1) if alias else item.split(".")[-1]
        value = source.get(name)

        if item.startswith("COALESCE(") and value is None:
            default = re.search(r",\s*([^,()]+)\)", item).group(1).strip()
            value = {"FALSE": False, "TRUE": True}.get(default, default.strip("'"))
        elif item.startswith("TO_JSON_STRING("):
            value = json.dumps(value)

        row[name] = value

    return row


class World:
    """Estado: catalogos, campos, tablas de datos, reservas y tablas de control."""

    def __init__(self):
        self.catalogs, self.fields, self.tables, self.reservations, self.controls = {}, [], {}, [], set()
        self.lock_log, self.scripts, self.aborts, self.during_write, self.held = [], [], 0, None, set()
        self.commits = 0
        self.staging, self.staging_log = {}, []          # tablas de staging vivas e historial de (accion, tabla)
        self.load_error = self.transaction_error = None  # fallos programados
        self.unsynced = set()                            # (catalogo_id, columna) de campos cuya columna fisica aun no existe
        self.dataset_locations = {}                      # "proyecto.dataset" -> region (o una excepcion); por omision US
        self.base = rc.metadata_base()

    # --- construccion -------------------------------------------------------------------------------------------------------

    def catalog(self, n, *, historic=False, org=ORG, key=None, key_tipo="STRING", declared=True, extra=(), control=True, protected=False, **overrides):
        catalog_id = cid(n)
        catalog = {
            "catalogo_id": catalog_id, "organizacion_id": org, "proyecto_bigquery": PROJECT, "dataset_bigquery": DATASET, "tabla_bigquery": f"t_{n}", "activo": True,
            "nombre_catalogo": f"Catalogo {n}", "modo_vigencia": "historico" if historic else "actual", "borrado_solicitado": False, "borrado_estado": None, "tipo_catalogo": "general",
            "conserva_bajas": False, "proteccion_estado": rg.PROTECTED if protected else None,
        }
        catalog.update(overrides)
        self.catalogs[catalog_id] = catalog
        self.tables[self.table(catalog_id)] = []
        order = 1

        if key is not None:
            self.fields.append(self._field(catalog_id, fid(n * 100 + 1), key, key_tipo, order, clave=True if declared else False))
            order += 1

        for name, tipo in extra:
            self.fields.append(self._field(catalog_id, fid(n * 100 + order), name, tipo, order))
            order += 1

        if control:
            self.controls.add(rc.control_for(rc.SCOPE_CATALOG, catalog_id).name)
            self.controls.add(rc.control_for(rc.SCOPE_ORGANIZATION, org).name)

        return catalog_id

    @staticmethod
    def _field(catalog_id, campo_id, name, tipo, orden, clave=None, referencia=None):
        return {
            "catalogo_id": catalog_id, "campo_id": campo_id, "nombre_campo": name, "etiqueta": name, "tipo": tipo, "obligatorio": False, "orden": orden, "activo": True,
            "clave_referencia": clave, "referencia": referencia, "calculado": False, "calculo": None, "clave_negocio": clave is not None, "versionado": False,
        }

    def reference(self, destination, origin, name, *, presentation=None, active=True):
        """Campo REFERENCIA `name` en `destination` que apunta a la llave declarada de `origin`."""

        key = self.key_field(origin)
        shown = presentation or next(f for f in self.fields if f["catalogo_id"] == origin and f["campo_id"] != key["campo_id"])["campo_id"]
        contract = {"v": 1, "catalogo_id": origin, "campo_llave_id": key["campo_id"], "campo_presentacion_id": shown}
        order = 1 + max([f["orden"] for f in self.fields if f["catalogo_id"] == destination] or [0])
        field = self._field(destination, fid(9000 + len(self.fields)), name, key["tipo"], order, referencia=json.dumps(contract, sort_keys=True, separators=(",", ":")))
        field["activo"] = active
        self.fields.append(field)

        return field

    def key_field(self, catalog_id):
        return next(f for f in self.fields if f["catalogo_id"] == catalog_id and f["clave_referencia"] is not None)

    def table(self, catalog_id) -> str:
        catalog = self.catalogs[catalog_id]

        return f"{catalog['proyecto_bigquery']}.{catalog['dataset_bigquery']}.{catalog['tabla_bigquery']}"

    def rows(self, catalog_id):
        return self.tables[self.table(catalog_id)]

    def add(self, catalog_id, registro_id, **values):
        row = {"registro_id": registro_id, **values}

        if self.catalogs[catalog_id]["modo_vigencia"] == "historico":
            row.setdefault("_entidad_id", registro_id)
            row.setdefault("_version", 1)
            row.setdefault("_vigencia_hasta", None)

        self.rows(catalog_id).append(row)

        return row

    def reserve(self, catalog_id, value, entity):
        key = self.key_field(catalog_id)
        self.reservations.append({"catalogo_id": catalog_id, "campo_id": key["campo_id"], "llave_normalizada": value, "entidad": entity})

    def state(self):
        return copy.deepcopy((self.catalogs, self.fields, self.tables, self.reservations, self.controls))

    # --- derivados ------------------------------------------------------------------------------------------------------------

    @staticmethod
    def _contract(field):
        return json.loads(field["referencia"]) if field.get("referencia") else None

    def _plan_rows(self, catalog_id):
        origins = {self._contract(f)["catalogo_id"] for f in self.fields if f["catalogo_id"] == catalog_id and f.get("referencia")}
        rows = []

        for f in self.fields:
            contract = self._contract(f)

            if (
                (f["catalogo_id"] == catalog_id and (f["clave_referencia"] is not None or contract is not None))
                or (contract is not None and contract["catalogo_id"] == catalog_id)
                or (f["clave_referencia"] is not None and f["catalogo_id"] in origins)
            ):
                rows.append(f)

        return sorted(rows, key=lambda f: (f["catalogo_id"], f["campo_id"]))

    def catalog_state(self, catalog_id) -> dict:
        return {name: self.catalogs[catalog_id].get(name) for name in rg._STATE_COLUMNS} if catalog_id in self.catalogs else {}

    def fingerprint(self, catalog_id) -> str:
        return json.dumps(self.catalog_state(catalog_id), sort_keys=True) + json.dumps([[f["catalogo_id"], f["campo_id"], f["nombre_campo"], f["tipo"], f["activo"], f["clave_referencia"], f["referencia"]] for f in self._plan_rows(catalog_id)])

    def catalog_of_table(self, table):
        return next(c for c in self.catalogs.values() if self.table(c["catalogo_id"]) == table)

    def _key_tipo(self, catalog_id):
        key = next((f for f in self.fields if f["catalogo_id"] == catalog_id and f["clave_referencia"] is not None), None)

        return key["tipo"] if key else "STRING"

    def _key_values(self, catalog_id, column):
        """[(forma de comparacion, entidad, activo)] de la columna llave de un catalogo."""

        historic = self.catalogs[catalog_id]["modo_vigencia"] == "historico"
        tipo = self._key_tipo(catalog_id)
        out = []

        for row in self.rows(catalog_id):
            entity = row["_entidad_id"] if historic else row["registro_id"]
            active = historic_in_force(row) if historic else row.get("_activo") is not False
            out.append((norm(row.get(column), tipo), entity, active))

        return out

    def open_entities(self, catalog_id) -> int:
        """Entidades que ocupan cupo: en un Historico las no cerradas (incluidas las programadas), en un Normal las activas."""

        historic = self.catalogs[catalog_id]["modo_vigencia"] == "historico"

        return len({row["_entidad_id"] if historic else row["registro_id"] for row in self.rows(catalog_id)
                    if (historic_open(row) if historic else row.get("_activo") is not False)})

    def incoming_uses(self, catalog_id, value) -> int:
        total = 0

        for f in self.fields:
            contract = self._contract(f)

            if contract is not None and contract["catalogo_id"] == catalog_id:
                total += sum(1 for row in self.rows(f["catalogo_id"]) if norm(row.get(f["nombre_campo"]), f["tipo"]) == value)

        return total

    def unprotect_blockers(self, catalog_id):
        """(llaves declaradas, referencias salientes, referencias entrantes, registros dados de baja)."""

        own = [f for f in self.fields if f["catalogo_id"] == catalog_id]
        incoming = [f for f in self.fields if f.get("referencia") and self._contract(f)["catalogo_id"] == catalog_id]

        return (
            sum(1 for f in own if f["clave_referencia"] is True), sum(1 for f in own if f.get("referencia")), len(incoming),
            sum(1 for r in self.rows(catalog_id) if r.get("_activo") is False),
        )

    # --- cliente -------------------------------------------------------------------------------------------------------------

    def client(self):
        return FakeClient(self)


def _params(config) -> dict:
    out = {}

    for parameter in list(getattr(config, "query_parameters", None) or []):
        out[parameter.name] = list(parameter.values) if hasattr(parameter, "values") else getattr(parameter, "value", None)

    return out


def _column(quoted: str) -> str:
    return quoted.strip().strip("`")


class Rollback(Exception):
    pass


class FakeClient:
    def __init__(self, world: World):
        self.world = world
        self.queries = []

    def get_table(self, ref, *args, **kwargs):
        if str(ref).endswith(".catalogos_campos"):
            return SimpleNamespace(schema=[SimpleNamespace(name="clave_referencia"), SimpleNamespace(name="referencia")])

        raise NotFound(ref)

    def get_dataset(self, ref, *args, **kwargs):
        location = self.world.dataset_locations.get(str(ref), "US")

        if isinstance(location, Exception):
            raise location

        return SimpleNamespace(location=location)

    def query(self, sql, job_config=None, job_id=None, location=None, project=None, job_retry=None, **kwargs):
        params = _params(job_config)
        labels = dict(getattr(job_config, "labels", None) or {})
        self.queries.append((sql, params, labels))
        text = str(sql).lstrip()

        if text.startswith(rg.PLAN_MARK):
            return self._script(text, params, labels)

        if text.startswith(ri_import.PRECHECK_MARK):
            return self._staging_precheck(text)

        if "ref_ctl_" in text and "BEGIN TRANSACTION" in text:
            return self._structure(text, params, labels)

        if text.startswith("SELECT COUNT(*) AS n FROM (SELECT 1 FROM") and "UPPER(n.nombre_campo)" in text:
            return Job([Row({"n": self._names_used(params)})], statement_type="SELECT")

        if "AS conserva_bajas, COALESCE(borrado_solicitado" in text:          # lectura fresca de estado del servicio de llave
            found = self.world.catalogs.get(params["catalogo_id"])

            return Job([selected(text, found)] if found else [], statement_type="SELECT")

        if re.search(r"FROM `[^`]+\.catalogos` c\s+WHERE c\.catalogo_id = @catalog_id", text):     # fila del catalogo (lector general)
            found = self.world.catalogs.get(params["catalog_id"])

            return Job([selected(text, found)] if found else [], statement_type="SELECT")

        if re.search(r"FROM `[^`]+\.catalogos_campos`\s+WHERE catalogo_id = @catalog_id\s+AND activo = TRUE", text):     # campos (lector general)
            rows = sorted((f for f in self.world.fields if f["catalogo_id"] == params["catalog_id"] and f["activo"]), key=lambda f: f["orden"])

            return Job([selected(text, f) for f in rows], statement_type="SELECT")

        if re.search(r"clave_referencia, [^`]*FROM `[^`]+\.catalogos_campos` WHERE catalogo_id = @catalogo_id\s*$", text):     # campos del servicio de llave
            return Job([selected(text, f) for f in self.world.fields if f["catalogo_id"] == params["catalogo_id"]], statement_type="SELECT")

        if " AS llaves, " in text:
            counts = self.world.unprotect_blockers(params["catalogo_id"])

            return Job([Row(dict(zip(("llaves", "salientes", "entrantes", "inactivos"), counts)))], statement_type="SELECT")

        if "@ref_registro" in text:
            table = re.search(r"FROM `([^`]+)` t WHERE", text).group(1)

            return Job([Row({"n": sum(1 for r in self.world.tables[table] if r["registro_id"] == params["ref_registro"] and r.get("_activo") is False)})], statement_type="SELECT")

        if text.startswith("SELECT CONCAT((SELECT IFNULL(TO_JSON_STRING"):
            catalog_id = params["ref_catalogo_id"]
            rows = [Row({**{k: f[k] for k in ("catalogo_id", "campo_id", "nombre_campo", "tipo", "activo", "clave_referencia")}, "referencia": f["referencia"]})
                    for f in self.world._plan_rows(catalog_id)]

            return Job([Row({"fp": self.world.fingerprint(catalog_id), "campos": rows, "state": self.world.catalog_state(catalog_id)})], statement_type="SELECT")

        if "AS taken" in text:
            return Job(self._pairs_precheck(text, params), statement_type="SELECT")

        if "FROM UNNEST(@ref_values) AS v" in text:
            return Job(self._values_precheck(text, params), statement_type="SELECT")

        return Job([], affected=0, statement_type="SELECT")

    def _names_used(self, params) -> int:
        return sum(1 for f in self.world.fields if f["catalogo_id"] == params["catalogo_id"] and f["nombre_campo"].upper() == params["nombre_campo"].upper())

    # --- staging de importacion ------------------------------------------------------------------------------------------------

    def create_table(self, table, *args, **kwargs):
        ref = f"{table.project}.{table.dataset_id}.{table.table_id}"
        self.world.staging[ref] = {"schema": [f.name for f in table.schema], "expires": table.expires, "rows": []}
        self.world.staging_log.append(("create", ref))

        return table

    def load_table_from_file(self, file_obj, destination, job_config=None, **kwargs):
        if self.world.load_error is not None:
            return Job(error=self.world.load_error)

        staged = self.world.staging[str(destination)]
        staged["rows"] = [json.loads(line) for line in file_obj.read().decode("utf-8").splitlines() if line]
        self.world.staging_log.append(("load", str(destination)))

        return Job([], statement_type="LOAD")

    def delete_table(self, table, *args, **kwargs):
        self.world.staging.pop(str(table), None)
        self.world.staging_log.append(("delete", str(table)))

    def _staging_failures(self, check, data, catalog_id, staging) -> list:
        """Filas (`_fila`) de staging que cumplen la condicion: equivalente Python de cada SELECT de reference_import._conditions."""

        world = self.world
        rows = world.staging[staging]["rows"]
        target = {r["registro_id"]: r for r in world.rows(catalog_id)}
        key = next((f for f in world.fields if f["catalogo_id"] == catalog_id and f["clave_referencia"] is not None), None)

        def repeated(column, only=None):
            values = [r[column] for r in rows if r.get(column) is not None and (only is None or r["_op"] == only)]

            return [r["_fila"] for r in rows if r.get(column) is not None and values.count(r[column]) > 1]

        if check == "repeated_target":
            return repeated("registro_id", ri_import.UPDATE_OP)

        if check == "missing_target":
            return [r["_fila"] for r in rows if r["_op"] == "U" and r["registro_id"] not in target]

        if check == "inactive_target":
            return [r["_fila"] for r in rows if r["_op"] == "U" and target.get(r["registro_id"], {}).get("_activo") is False]

        if check == "repeated_key":
            return [r["_fila"] for r in rows if r["_llave"] is not None and any(x["_llave"] == r["_llave"] and x["_fila"] < r["_fila"] for x in rows)]

        if check in ("key_change", "key_taken", "key_reserved"):
            values = world._key_values(catalog_id, key["nombre_campo"])
            out = []

            for r in rows:
                k, e = r["_llave"], r["registro_id"]

                if k is None:
                    continue

                if check == "key_change" and any(entity == e and v is not None and v != k for v, entity, _ in values):
                    out.append(r["_fila"])
                elif check == "key_taken" and any(v == k and entity != e for v, entity, _ in values):
                    out.append(r["_fila"])
                elif check == "key_reserved" and any(x["catalogo_id"] == catalog_id and x["llave_normalizada"] == k and x["entidad"] != e for x in world.reservations):
                    out.append(r["_fila"])

            return out

        origin = data["origin"]
        values = world._key_values(origin, world.key_field(origin)["nombre_campo"])
        out = []

        for r in rows:
            value = r.get(data["column"])

            if value is None:
                continue

            hits = [(e, a) for v, e, a in values if v == value]
            count = len({e for e, _ in hits})

            if (check == "ref_found" and count == 0) or (check == "ref_unique" and count > 1) or (check == "ref_active" and count and not any(a for _, a in hits)):
                out.append(r["_fila"])

        return out

    def _staging_precheck(self, text):
        spec = json.loads(text.split("\n", 1)[0][len(ri_import.PRECHECK_MARK):])
        rows = []

        for index, check in enumerate(spec["checks"]):
            rows += [Row({"c": index, "fila": fila}) for fila in self._staging_failures(check["kind"], check, spec["catalog"], spec["staging"])]

        return Job(sorted(rows, key=lambda r: (r["fila"], r["c"])), statement_type="SELECT")

    # --- comprobaciones previas de importacion ---------------------------------------------------------------------------------

    def _pairs_precheck(self, text, params):
        table = re.search(r"FROM `([^`]+)` t WHERE", text).group(1)
        catalog = self.world.catalog_of_table(table)
        column = self.world.key_field(catalog["catalogo_id"])["nombre_campo"]
        values = self.world._key_values(catalog["catalogo_id"], column)
        out = []

        for k, e in zip(params["ref_keys"], params["ref_entities"]):
            out.append(Row({
                "k": k, "e": e,
                "taken": sum(1 for v, entity, _ in values if v == k and entity != e),
                "reserved": sum(1 for r in self.world.reservations if r["catalogo_id"] == catalog["catalogo_id"] and r["llave_normalizada"] == k and r["entidad"] != e),
                "changed": sum(1 for v, entity, _ in values if entity == e and v is not None and v != k),
            }))

        return out

    def _values_precheck(self, text, params):
        table = re.search(r"FROM `([^`]+)` o", text).group(1)
        catalog = self.world.catalog_of_table(table)
        column = self.world.key_field(catalog["catalogo_id"])["nombre_campo"]
        values = self.world._key_values(catalog["catalogo_id"], column)

        return [Row({"v": v, "n": len({e for k, e, _ in values if k == v}), "active": sum(1 for k, _, a in values if k == v and a)}) for v in params["ref_values"]]

    # --- transacciones ----------------------------------------------------------------------------------------------------

    def _transaction(self, run, labels):
        world = self.world
        snapshot = world.state()
        held_before = set(world.held)

        try:
            run()
            world.commits += 1
        except Rollback as rollback:
            world.catalogs, world.fields, world.tables, world.reservations, world.controls = snapshot
            raise BadRequest(str(rollback.args[0])) from None
        finally:
            world.held = held_before

        return Job([], affected=None, statement_type="SCRIPT", labels=labels)

    def _lock(self, name):
        world = self.world

        if name not in world.controls:
            # Mensaje REAL medido en DEV: BigQuery responde 400 invalidQuery (no NotFound) y no ejecuta nuestro RAISE.
            raise Rollback(f"Not found: Table {PROJECT}:{DATASET}.{name} was not found in location US at [5:1]")

        if name in world.held:                              # otra transaccion EN CURSO ya modifico este control
            raise Rollback(ABORT_MESSAGE)

        if world.aborts > 0:                                # abortos programados (conflicto con un escritor no modelado)
            world.aborts -= 1
            raise Rollback(ABORT_MESSAGE)

        world.held.add(name)
        world.lock_log.append(name)

    # --- scripts con estructura declarada ----------------------------------------------------------------------------------------

    def _script(self, text, params, labels):
        plan = rg.plan_comment(text)
        self.world.scripts.append(plan)

        if self.world.transaction_error is not None:
            raise self.world.transaction_error

        return self._transaction(lambda: self._run(plan, text, params), labels)

    def _writes(self, text, table):
        pattern = re.compile(r"^\s*((?:INSERT INTO|UPDATE|DELETE FROM) `" + re.escape(table) + r"`.*?);\s*$", re.M | re.S)

        return [m.group(1) for m in pattern.finditer(text)]

    def _run(self, plan, text, params):
        world = self.world
        catalog_id = plan["catalog"]
        state = {"n": None, "old": None, "affected": None}
        writes = self._writes(text, plan["target"]) if plan.get("target") else []
        key = next((f for f in world.fields if f["catalogo_id"] == catalog_id and f["clave_referencia"] is not None), None)

        def fail(code):
            raise Rollback(code)

        for step in plan["steps"]:
            kind = step["kind"]

            if kind == "lock":
                self._lock(step["control"])
            elif kind == "config":
                if world.fingerprint(params["ref_catalogo_id"]) != params["ref_fp"]:
                    fail(rk.REFERENCE_CONFIG_CHANGED)
            elif kind in ("origin_unique", "origin_reserved", "origin_size") and "check" in step:
                if state["n"] == step["check"]:
                    fail({"origin_unique": rk.REFERENCE_KEY_NOT_UNIQUE, "origin_reserved": rk.REFERENCE_KEY_RESERVED, "origin_size": rk.REFERENCE_ORIGIN_TOO_LARGE}[kind])
            elif kind in ("origin_unique",):
                values = world._key_values(catalog_id, key["nombre_campo"])
                entity = params.get(step["entity"]) if step.get("entity") else None

                if any(v == params[step["value"]] and (entity is None or e != entity) for v, e, _ in values):
                    fail(rk.REFERENCE_KEY_NOT_UNIQUE)
            elif kind == "origin_reserved":
                if any(r["catalogo_id"] == catalog_id and r["llave_normalizada"] == params[step["value"]] and r["entidad"] != params[step["entity"]] for r in world.reservations):
                    fail(rk.REFERENCE_KEY_RESERVED)
            elif kind == "origin_size":
                active = world.open_entities(catalog_id)

                if (active + step["adding"] > rk.MAX_ORIGIN_ROWS) if "adding" in step else active >= rk.MAX_ORIGIN_ROWS:
                    fail(rk.REFERENCE_ORIGIN_TOO_LARGE)
            elif kind == "read_old":
                row = next((r for r in world.rows(catalog_id) if r["registro_id"] == params[step["entity"]]), None)
                column = _column(step["column"])
                state["old"] = norm(row.get(column), step.get("tipo") or key["tipo"]) if row else None
            elif kind == "record_active":
                if any(r["registro_id"] == params[step["entity"]] and r.get("_activo") is False for r in world.rows(catalog_id)):
                    fail(rk.REFERENCE_RECORD_INACTIVE)
            elif kind == "old_not_declared":
                if state["old"] is not None:
                    fail(rk.REFERENCE_KEY_NOT_DECLARED)
            elif kind in ("old_ref_found", "old_ref_active"):
                if state["old"] is not None:
                    origin = step["origin"]
                    hits = [(e, a) for v, e, a in world._key_values(origin, world.key_field(origin)["nombre_campo"]) if v == state["old"]]

                    if kind == "old_ref_found" and len({e for e, _ in hits}) != 1:
                        fail(rk.REFERENCE_KEY_NOT_FOUND)

                    if kind == "old_ref_active" and not any(a for _, a in hits):
                        fail(rk.REFERENCE_KEY_INACTIVE)
            elif kind == "key_change":
                if state["old"] is not None and state["old"] != params[step["value"]] and world.incoming_uses(catalog_id, state["old"]) > 0:
                    fail(rk.REFERENCE_IN_USE)
            elif kind == "destination_pending":
                if state["old"] is not None and (step.get("value") is None or state["old"] != params[step["value"]]):
                    fail(rk.REFERENCE_DESTINATION_PENDING)
            elif kind == "unprotect_state":
                row = world.catalogs[catalog_id]

                if not (row["activo"] and not row.get("borrado_solicitado") and not row.get("borrado_estado") and row.get("proteccion_estado") == rg.PROTECTED):
                    fail(rk.REFERENCE_TARGET_INVALID)
            elif kind == "unprotect_references":
                if any(world.unprotect_blockers(catalog_id)[:3]):
                    fail(rk.REFERENCE_UNPROTECT_BLOCKED)
            elif kind == "unprotect_inactive":
                if any(r.get("_activo") is False for r in world.tables[step["table"]]):
                    fail(rk.REFERENCE_UNPROTECT_BLOCKED)
            elif kind == "unprotect_write":
                world.catalogs[catalog_id]["proteccion_estado"] = None
                state["affected"] = 1
            elif kind == "read_old_entity":
                row = next((r for r in world.rows(catalog_id) if r.get("_entidad_id") == params[step["entity"]]), None)
                state["old"] = norm(row.get(key["nombre_campo"]), key["tipo"]) if row else None
            elif kind == "close_in_use":
                if state["old"] is not None and world.incoming_uses(catalog_id, state["old"]) > 0:
                    fail(rk.REFERENCE_IN_USE)
            elif kind == "origin_read":
                values = world._key_values(catalog_id, key["nombre_campo"])
                value, entity = params[step["value"]], params[step["entity"]]
                taken = any(v == value and e != entity for v, e, _ in values)
                reserved = any(r["catalogo_id"] == catalog_id and r["llave_normalizada"] == value and r["entidad"] != entity for r in world.reservations)
                full = step["sized"] and world.open_entities(catalog_id) >= rk.MAX_ORIGIN_ROWS
                state["n"] = 1 if taken else 2 if reserved else 3 if full else None
            elif kind == "ref_read":
                state["n"] = None

                for item in step["items"]:
                    values = world._key_values(item["origin"], world.key_field(item["origin"])["nombre_campo"])
                    hits = [(e, a) for v, e, a in values if v == params[item["value"]]]
                    count = len({e for e, _ in hits})
                    offset = 0 if count == 0 else 1 if count > 1 else 2 if not any(a for _, a in hits) else None

                    if offset is not None and state["n"] is None:
                        state["n"] = item["first"] + offset
            elif kind in ("ref_found", "ref_unique", "ref_active"):
                if state["n"] == step["check"]:
                    fail({"ref_found": rk.REFERENCE_KEY_NOT_FOUND, "ref_unique": rk.REFERENCE_KEY_CONFLICT, "ref_active": rk.REFERENCE_KEY_INACTIVE}[kind])
            elif kind in ("import_ref_found", "import_ref_unique", "import_ref_active"):
                origin = step["origin"]
                values = world._key_values(origin, world.key_field(origin)["nombre_campo"])

                for value in params[step["values"]]:
                    count = len({e for v, e, _ in values if v == value})

                    if kind == "import_ref_found" and count == 0:
                        fail(rk.REFERENCE_KEY_NOT_FOUND)

                    if kind == "import_ref_unique" and count > 1:
                        fail(rk.REFERENCE_KEY_CONFLICT)

                    if kind == "import_ref_active" and not any(a for v, _, a in values if v == value):
                        fail(rk.REFERENCE_KEY_INACTIVE)
            elif kind in ("import_key_change", "import_unique", "import_reserved", "import_unique_new"):
                values = world._key_values(catalog_id, key["nombre_campo"])
                pairs = list(zip(params["ref_keys"], params.get("ref_entities") or [None] * len(params["ref_keys"])))

                for k, e in pairs:
                    if kind == "import_key_change" and any(entity == e and v is not None and v != k for v, entity, _ in values):
                        fail(rk.REFERENCE_KEY_CHANGE_FORBIDDEN)

                    if kind == "import_unique" and any(v == k and entity != e for v, entity, _ in values):
                        fail(rk.REFERENCE_KEY_NOT_UNIQUE)

                    if kind == "import_unique_new" and any(v == k for v, _, _ in values):
                        fail(rk.REFERENCE_KEY_NOT_UNIQUE)

                    if kind == "import_reserved" and any(r["catalogo_id"] == catalog_id and r["llave_normalizada"] == k and r["entidad"] != e for r in world.reservations):
                        fail(rk.REFERENCE_KEY_RESERVED)
            elif kind == "staging_count":
                if len(world.staging.get(step["staging"], {}).get("rows", ())) != step["expected"]:
                    fail(rk.REFERENCE_TARGET_INVALID)
            elif kind == "staging_read":
                state["n"] = next((number for number, check in enumerate(step["checks"]) if self._staging_failures(check["check"], check, catalog_id, step["staging"])), None)
            elif kind == "staging_check":
                if state["n"] == step["number"]:
                    fail(step["code"])
            elif kind in ("staging_update", "staging_insert"):
                if world.during_write is not None:
                    hook, world.during_write = world.during_write, None
                    hook()

                state["affected"] = self._apply_staging(kind, step, catalog_id)
            elif kind == "staging_reserve":
                for r in world.staging[step["staging"]]["rows"]:
                    k, e = r["_llave"], r["registro_id"]

                    if k is not None and not any(x["catalogo_id"] == catalog_id and x["llave_normalizada"] == k and x["entidad"] == e for x in world.reservations):
                        world.reservations.append({"catalogo_id": catalog_id, "campo_id": params["ref_key_campo"], "llave_normalizada": k, "entidad": e})
            elif kind == "write" and step["write"] == "set_status":
                hit = [r for r in world.rows(catalog_id) if r["registro_id"] == params["registro_id"] and (r.get("_activo") is False) is step["active"]]

                for r in hit:
                    r["_activo"] = step["active"]
                    r["_fecha_baja"] = None if step["active"] else "ahora"

                state["affected"] = len(hit)
            elif kind == "write":
                if world.during_write is not None:
                    hook, world.during_write = world.during_write, None
                    hook()

                state["affected"] = self._apply_write(writes.pop(0), params, catalog_id) if step["write"] != "catalog_state" else self._catalog_state(text, params)
            elif kind == "engine":
                state["affected"] = self._engine(text, params, catalog_id)
            elif kind == "row_count":
                if state["affected"] != step["expected"]:
                    fail(step["code"])
            elif kind == "reserve":
                value, entity = params[step["value"]], params[step["entity"]]

                if not any(r["catalogo_id"] == catalog_id and r["llave_normalizada"] == value and r["entidad"] == entity for r in world.reservations):
                    world.reservations.append({"catalogo_id": catalog_id, "campo_id": params["ref_key_campo"], "llave_normalizada": value, "entidad": entity})
            elif kind == "import_reserve":
                for k, e in zip(params["ref_keys"], params["ref_entities"]):
                    if not any(r["catalogo_id"] == catalog_id and r["llave_normalizada"] == k and r["entidad"] == e for r in world.reservations):
                        world.reservations.append({"catalogo_id": catalog_id, "campo_id": params["ref_key_campo"], "llave_normalizada": k, "entidad": e})
            elif kind == "incoming_active":
                if any(
                    world._contract(f) is not None and world._contract(f)["catalogo_id"] == catalog_id and f["catalogo_id"] != catalog_id and (step.get("all") or f["activo"])
                    for f in world.fields
                ):
                    fail(rk.REFERENCE_IN_USE)
            else:
                raise AssertionError(f"paso desconocido: {kind}")

    # --- escrituras ---------------------------------------------------------------------------------------------------------

    def _apply_staging(self, kind, step, catalog_id) -> int:
        rows = self.world.rows(catalog_id)
        staged = self.world.staging[step["staging"]]["rows"]
        affected = 0

        for item in staged:
            if kind == "staging_insert" and item["_op"] == "I":
                row = {"registro_id": item["registro_id"], **{column: item[source] for column, source in step["columns"].items()}}

                if step.get("active"):
                    row["_activo"] = True

                rows.append(row)
                affected += 1
            elif kind == "staging_update" and item["_op"] == "U":
                for row in rows:
                    if row["registro_id"] == item["registro_id"]:
                        row.update({column: item[source] for column, source in step["columns"].items() if item[source] is not None})
                        affected += 1

        return affected

    @staticmethod
    def _value(token, params):
        token = token.strip()

        if token.startswith("@"):
            return params[token[1:]]

        return None if token == "NULL" else True if token == "TRUE" else token

    def _apply_write(self, sql, params, catalog_id):
        rows = self.world.rows(catalog_id)

        if sql.startswith("INSERT INTO"):
            columns = [_column(c) for c in re.search(r"\(\s*(.*?)\s*\)\s*VALUES", sql, re.S).group(1).replace("\n", " ").split(",")]
            tuples = re.findall(r"\(([^()]*(?:\([^()]*\)[^()]*)*)\)", sql.split("VALUES", 1)[1])

            for item in tuples:
                values = [self._value(token, params) for token in re.split(r",(?![^()]*\))", item)]
                rows.append(dict(zip([c.strip() for c in columns], values)))

            return len(tuples)

        if sql.startswith("UPDATE"):
            sets = dict(re.findall(r"`([^`]+)`\s*=\s*@(\w+)", sql.split("WHERE", 1)[0]))
            target = params[re.search(r"registro_id = @(\w+)", sql).group(1)]
            hit = [row for row in rows if row["registro_id"] == target]

            for row in hit:
                row.update({column: params[name] for column, name in sets.items() if column != "actualizado_por"})

            return len(hit)

        if sql.startswith("DELETE FROM"):
            target = params[re.search(r"registro_id = @(\w+)", sql).group(1)]
            before = len(rows)
            rows[:] = [row for row in rows if row["registro_id"] != target]

            return before - len(rows)

        raise AssertionError(sql)

    def _catalog_state(self, text, params):
        catalog = self.world.catalogs.get(params["ref_catalogo_id"])

        if catalog is None:
            return 0

        if "SET activo = FALSE" in text.replace("\n", " ").replace("  ", " ") or re.search(r"SET\s+activo = FALSE", text):
            if catalog["activo"] is not True:
                return 0

            catalog["activo"] = False

            return 1

        if catalog.get("borrado_solicitado") is not True:
            return 0

        catalog["borrado_estado"] = params["state"]

        return 1

    def _engine(self, text, params, catalog_id):
        """Motor historico: solo el CIERRE de vigencia se modela (las altas se prueban por estructura)."""

        if "@hasta_date" in text:
            hit = [r for r in self.world.rows(catalog_id) if r.get("_entidad_id") == params["entidad_id"] and r.get("_vigencia_hasta") is None
                   and r.get("_version") == params["expected_version"]]

            for row in hit:
                row["_vigencia_hasta"] = params["hasta_date"]

            if len(hit) != 1:
                raise Rollback(rg.CLOSE_CONFLICT_MARK)

            return len(hit)

        return None

    # --- scripts de estructura (campos) -----------------------------------------------------------------------------------------

    def _structure(self, text, params, labels):
        return self._transaction(lambda: self._run_structure(text, params), labels)

    def _run_structure(self, text, params):
        world = self.world
        statements = [s.strip() for s in re.split(r";\s*\n", text) if s.strip()]

        for statement in statements:
            flat = " ".join(statement.split())
            lock = re.match(r"UPDATE `[^`]*\.(ref_ctl_[a-z]_[0-9a-f]{32})`", flat)

            if lock:
                self._lock(lock.group(1))
            elif "UPPER(n.nombre_campo)" in flat:
                if self._names_used(params):
                    raise Rollback(rk.REFERENCE_FIELD_NAME_USED)
            elif "@ref_fp" in flat:
                if world.fingerprint(params["ref_catalogo_id"]) != params["ref_fp"]:
                    raise Rollback(rk.REFERENCE_CONFIG_CHANGED)
            elif rk.REFERENCE_KEY_RESERVED in flat and "@ref_campo_id" not in flat and "k.clave_referencia IS NOT NULL" in flat:
                if any(f["catalogo_id"] == params["ref_catalogo_id"] and f["clave_referencia"] is not None for f in world.fields):
                    raise Rollback(rk.REFERENCE_KEY_RESERVED)
            elif flat.startswith("UPDATE") and "SET clave_negocio" in flat:
                for f in world.fields:
                    if f["catalogo_id"] == params["catalogo_id"] and f["activo"]:
                        f["clave_negocio"], f["versionado"] = f["campo_id"] in params["key_ids"], f["campo_id"] in params["versioned_ids"]
            elif rk.REFERENCE_KEY_RESERVED in flat and "@ref_campo_id" in flat:
                if any(f["catalogo_id"] == params["ref_catalogo_id"] and f["campo_id"] == params["ref_campo_id"] and f["clave_referencia"] is not None for f in world.fields):
                    raise Rollback(rk.REFERENCE_KEY_RESERVED)
            elif rk.REFERENCE_IN_USE in flat and "@ref_campo_id" in flat:
                for f in world.fields:
                    contract = world._contract(f)

                    if contract and contract["catalogo_id"] == params["ref_catalogo_id"] and params["ref_campo_id"] in (contract["campo_llave_id"], contract["campo_presentacion_id"]):
                        raise Rollback(rk.REFERENCE_IN_USE)
            elif "c.catalogo_id = @ref_origen" in flat:
                origin = world.catalogs.get(params["ref_origen"])

                if not origin or origin["activo"] is not True or origin.get("borrado_solicitado") or origin.get("borrado_estado"):
                    raise Rollback(rk.REFERENCE_CONFIG_CHANGED)
            elif "k.campo_id = @ref_llave" in flat:
                if not any(f["catalogo_id"] == params["ref_origen"] and f["campo_id"] == params["ref_llave"] and f["clave_referencia"] is True and f["activo"]
                           and f["tipo"].upper() == params["ref_tipo"] for f in world.fields):
                    raise Rollback(rk.REFERENCE_CONFIG_CHANGED)
            elif "p.campo_id = @ref_presentacion" in flat:
                if not any(f["catalogo_id"] == params["ref_origen"] and f["campo_id"] == params["ref_presentacion"] and f["activo"] for f in world.fields):
                    raise Rollback(rk.REFERENCE_CONFIG_CHANGED)
            elif "WITH RECURSIVE" in flat:
                if self._reaches(params["ref_origen"], params["catalogo_id"]):
                    raise Rollback(rk.REFERENCE_CYCLE)
            elif flat.startswith("INSERT INTO") and "catalogos_campos" in flat:
                if world.during_write is not None:
                    hook, world.during_write = world.during_write, None
                    hook()

                field = World._field(params["catalogo_id"], params["campo_id"], params["nombre_campo"], params["tipo"], params["orden"], referencia=params.get("referencia"))
                world.fields.append(field)
                world.last_affected = 1
            elif flat.startswith("UPDATE") and "catalogos_campos" in flat:
                hit = [f for f in world.fields if f["campo_id"] == params["campo_id"] and f["catalogo_id"] == params["catalogo_id"]]

                for f in hit:
                    if "activo = FALSE" in flat:
                        f["activo"] = False
                    elif "tipo = @tipo" in flat:
                        f["tipo"] = params["tipo"]

                world.last_affected = len(hit)
            elif flat.startswith("IF @@row_count != 1") and "catalog_field_structure_control" not in flat:
                if getattr(world, "last_affected", 1) != 1 and "ref_ctl_" not in flat:
                    raise Rollback("FIELD_PUT_MISSING")

    def _reaches(self, start, target) -> bool:
        edges = {}

        for f in self.world.fields:
            contract = self.world._contract(f)

            if contract:
                edges.setdefault(f["catalogo_id"], set()).add(contract["catalogo_id"])

        seen, frontier = set(), [start]

        while frontier:
            node = frontier.pop()

            if node == target:
                return True

            if node in seen:
                continue

            seen.add(node)
            frontier.extend(edges.get(node, ()))

        return False


class StageTwoBase(unittest.TestCase):
    """Conecta el mundo simulado al servicio: metadata migrada (protecciones activas), interruptor APAGADO salvo que la prueba lo encienda, sin espera real entre reintentos."""

    switch = False
    real_readers = False   # True: catalogo y campos se leen con el servicio real contra el cliente simulado (no se sustituyen los lectores)

    def setUp(self):
        metadata_cache.clear()
        self.addCleanup(metadata_cache.clear)
        self.w = World()
        self.client = self.w.client()
        self.pauses = []
        world = self.w

        def any_status(catalog_id):
            if catalog_id not in world.catalogs:
                raise HTTPException(status_code=404, detail="Catalogo no encontrado")

            return dict(world.catalogs[catalog_id])

        def get_catalog(catalog_id):
            # Como el servicio real: un catalogo desactivado responde 404.
            row = any_status(catalog_id)

            if not row.get("activo"):
                raise HTTPException(status_code=404, detail="Catalogo no encontrado")

            return row

        def fields(catalog_id):
            return [dict(f) for f in world.fields if f["catalogo_id"] == catalog_id and f["activo"]]

        readers = [] if self.real_readers else [
            mock.patch.object(catalog_service, "get_catalog", get_catalog),
            mock.patch.object(catalog_service, "get_catalog_row_any_status", any_status),
            mock.patch.object(catalog_service, "get_catalog_fields", fields),
            mock.patch.object(catalog_service, "_fields_fresh", fields),
        ]
        patchers = readers + [
            mock.patch.object(bigquery_service, "client", self.client),
            mock.patch.object(settings, "reference_keys_enabled", self.switch),
            mock.patch.object(catalog_service, "assert_managed_table", lambda *a, **k: None),
            mock.patch.object(catalog_service, "assert_physical_columns", lambda *a, **k: None),
            mock.patch.object(catalog_service, "_fetch_table", lambda *a, **k: None),
            mock.patch.object(rg, "_incoming_present", lambda item: (item.catalogo_id, item.name) not in world.unsynced),
            mock.patch("app.services.keyed_audit.assure_before_delete", lambda *a, **k: None),
            mock.patch.object(rc, "pause_before_retry", lambda attempt: self.pauses.append(attempt)),
            # DDL de controles FUERA de la transaccion: existencia y creacion idempotente sobre el estado simulado.
            mock.patch.object(rc, "exists", lambda control: control.name in world.controls),
            mock.patch.object(rc, "ensure", lambda control, **kwargs: (control.name not in world.controls, world.controls.add(control.name))[0]),
        ]

        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def assertRejected(self, code, call):
        with self.assertRaises(HTTPException) as caught:
            call()

        detail = caught.exception.detail
        self.assertEqual(detail.get("code") if isinstance(detail, dict) else detail, code, detail)

        return caught.exception
