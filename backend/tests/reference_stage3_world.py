"""CAT-LOOKUP etapa 3: el SQL que genera el servicio (vistas `__ref`/`__actual`, lecturas, filtros, opciones) se EJECUTA en SQLite en memoria. NO ES BigQuery: se traducen unas pocas funciones
(NORMALIZE, CURRENT_DATE, IF, STRPOS, COUNTIF, IN UNNEST) y no se miden bytes ni latencia. Sin red, sin credenciales, datos sinteticos."""

import json
import os
import re
import sqlite3
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from google.api_core.exceptions import NotFound

from fastapi import HTTPException

from app.config import settings
from app.services import reference_guard as rg
from app.services import reference_read
from app.services.bigquery_service import bigquery_service
from app.services.catalog_dataset_service import catalog_dataset_service
from app.services.catalog_service import catalog_service
from app.services.reference_key_service import reference_key_service
from app.utils.cache import metadata_cache

TODAY = "2026-12-08"
PROJECT = "proj-sim"
DATASET = "ds_sim"
ORG = "0b5c7c3e-0000-4000-8000-00000000000a"
OTHER_ORG = "0b5c7c3e-0000-4000-8000-00000000000b"
SYSTEM = ("fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por")
TECHNICAL = ("_entidad_id", "_version", "_vigencia_desde", "_vigencia_hasta")


def cid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def fid(n: int) -> str:
    return f"11111111-0000-4000-8000-{n:012d}"


def translate(sql: str) -> str:
    text = str(sql).replace(rg.TODAY, f"'{TODAY}'").replace(", NFC)", ")").replace("AS STRING)", "AS TEXT)")
    text = re.sub(r"\bIF\(", "IIF(", text)

    return re.sub(r"IN UNNEST\((@\w+)\)", r"IN (SELECT value FROM json_each(\1))", text)


class CountIf:
    def __init__(self):
        self.n = 0

    def step(self, value):
        self.n += 1 if value else 0

    def finalize(self):
        return self.n


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.create_function("NORMALIZE", 1, lambda value: value)
    db.create_function("UPPER", 1, lambda value: None if value is None else str(value).upper())
    db.create_function("LOWER", 1, lambda value: None if value is None else str(value).lower())
    db.create_function("STRPOS", 2, lambda text, part: None if text is None or part is None else str(text).find(str(part)) + 1)
    db.create_aggregate("COUNTIF", 1, CountIf)

    return db


class Stage3World:
    """Catalogos, campos, tablas y vistas sinteticas sobre una base SQLite."""

    def __init__(self):
        self.db = connect()
        # El servicio puede leer desde dos hilos a la vez (PERF-3): una conexion SQLite compartida con funciones Python se bloquea si no se serializa.
        self.lock = threading.RLock()
        self.catalogs, self.fields, self.types, self.labels = {}, [], {}, {}
        self.queries, self.ddl = [], []
        self.batch_calls = []

    # --- construccion ---------------------------------------------------------------------------------------------------------

    def ref(self, catalog_id: str, suffix: str = "") -> str:
        catalog = self.catalogs[catalog_id]

        return f"{catalog['proyecto_bigquery']}.{catalog['dataset_bigquery']}.{catalog['tabla_bigquery']}{suffix}"

    def catalog(self, n: int, fields, *, historic=False, retention=False, org=ORG, **overrides) -> str:
        """`fields`: [(nombre, tipo)] o [(nombre, tipo, {"key": True})]."""

        catalog_id = cid(n)
        self.catalogs[catalog_id] = {
            "catalogo_id": catalog_id, "organizacion_id": org, "proyecto_bigquery": PROJECT, "dataset_bigquery": DATASET, "tabla_bigquery": f"t_{n}",
            "nombre": f"Catalogo {n}", "activo": True, "modo_vigencia": "historico" if historic else "actual", "tipo_catalogo": "general", "conserva_bajas": retention,
            "borrado_solicitado": False, "borrado_estado": None, "proteccion_estado": rg.PROTECTED, **overrides,
        }
        columns = [("registro_id", "STRING")]

        if historic:
            columns += [(name, "INT64" if name == "_version" else "STRING") for name in TECHNICAL]

        for order, spec in enumerate(fields, start=1):
            name, tipo = spec[0], spec[1]
            options = spec[2] if len(spec) > 2 else {}
            self.fields.append(self._field(catalog_id, fid(n * 100 + order), name, tipo, order, **options))
            columns.append((name, "INT64" if tipo == "INT64" else "STRING"))

        if retention:
            columns += [("_activo", "BOOL"), ("_fecha_baja", "STRING")]

        columns += [(name, "STRING") for name in SYSTEM]
        self.create_table(self.ref(catalog_id), columns)

        return catalog_id

    def _field(self, catalog_id, campo_id, name, tipo, order, *, key=False, reference=None, physical=True):
        return {
            "catalogo_id": catalog_id, "campo_id": campo_id, "nombre_campo": name, "etiqueta": name, "tipo": tipo, "obligatorio": False, "orden": order, "activo": True,
            "clave_negocio": False, "versionado": False, "clave_referencia": True if key else None, "referencia": reference, "calculo": None,
        }

    def reference(self, destination: str, name: str, origin: str, *, shown: str, tipo="STRING") -> str:
        """Campo REFERENCIA `name` en `destination` que apunta a la llave de `origin` y muestra el campo `shown`."""

        key = next(f for f in self.fields if f["catalogo_id"] == origin and f["clave_referencia"] is True)
        presentation = next(f for f in self.fields if f["catalogo_id"] == origin and f["nombre_campo"] == shown)
        order = 1 + max((f["orden"] for f in self.fields if f["catalogo_id"] == destination), default=0)
        campo_id = fid(int(destination[-12:]) * 100 + order)
        contract = {"v": 1, "catalogo_id": origin, "campo_llave_id": key["campo_id"], "campo_presentacion_id": presentation["campo_id"]}
        self.fields.append(self._field(destination, campo_id, name, tipo, order, reference=json.dumps(contract)))
        self.add_column(self.ref(destination), name, "INT64" if tipo == "INT64" else "STRING")

        return campo_id

    def field(self, catalog_id: str, name: str) -> dict:
        return next(f for f in self.fields if f["catalogo_id"] == catalog_id and f["nombre_campo"] == name)

    def create_table(self, ref: str, columns) -> None:
        self.types[ref] = dict(columns)
        self.db.execute(f"CREATE TABLE `{ref}` ({', '.join(f'`{name}`' for name, _ in columns)})")

    def add_column(self, ref: str, name: str, tipo: str) -> None:
        self.types[ref][name] = tipo
        self.db.execute(f"ALTER TABLE `{ref}` ADD COLUMN `{name}`")

    def add(self, catalog_id: str, registro_id: str, **values) -> None:
        row = {"registro_id": registro_id, "fecha_creacion": f"2026-01-01T00:00:{len(self.rows(catalog_id)):02d}", **values}

        if self.catalogs[catalog_id]["modo_vigencia"] == "historico":
            row.setdefault("_entidad_id", registro_id)
            row.setdefault("_version", 1)
            row.setdefault("_vigencia_desde", "2026-01-01")

        columns = ", ".join(f"`{name}`" for name in row)
        self.db.execute(f"INSERT INTO `{self.ref(catalog_id)}` ({columns}) VALUES ({', '.join('?' for _ in row)})", list(row.values()))

    def rows(self, catalog_id: str, suffix: str = "") -> list[dict]:
        cursor = self.db.execute(f"SELECT * FROM `{self.ref(catalog_id, suffix)}`")
        names = [item[0] for item in cursor.description]

        return [dict(zip(names, values)) for values in cursor.fetchall()]

    # --- BigQuery sustituido ---------------------------------------------------------------------------------------------------

    def fetch_table(self, ref: str):
        with self.lock:
            return self._fetch_table(ref)

    def _fetch_table(self, ref: str):
        found = self.db.execute("SELECT type FROM sqlite_master WHERE name = ?", (ref,)).fetchone()

        if found is None:
            return None

        names = [row[1] for row in self.db.execute(f"PRAGMA table_info(`{ref}`)")]
        kinds = self.types.get(ref, {})

        return SimpleNamespace(
            schema=[SimpleNamespace(name=name, field_type=kinds.get(name, "STRING")) for name in names], labels=self.labels.get(ref, {}),
            table_type="VIEW" if found[0] == "view" else "TABLE", num_rows=None,
        )

    def execute_ddl(self, sql: str, *args, **kwargs):
        self.ddl.append(sql)
        target = re.search(r"CREATE OR REPLACE VIEW `([^`]+)`", sql).group(1)
        self.labels[target] = dict(re.findall(r'\("([^"]+)", "([^"]+)"\)', sql.split("\nAS\n", 1)[0]))
        self.db.execute(f"DROP VIEW IF EXISTS `{target}`")
        self.db.execute(f"CREATE VIEW `{target}` AS {translate(sql.split(chr(10) + 'AS' + chr(10), 1)[1])}")

    def delete_table(self, ref: str, not_found_ok=False):
        found = self.db.execute("SELECT type FROM sqlite_master WHERE name = ?", (ref,)).fetchone()

        if found is None:
            if not_found_ok:
                return

            raise NotFound(ref)

        self.db.execute(f"DROP {'VIEW' if found[0] == 'view' else 'TABLE'} `{ref}`")
        self.labels.pop(ref, None)

    def run(self, sql: str, job_config=None):
        params = {}

        for parameter in list(getattr(job_config, "query_parameters", None) or []):
            params[parameter.name] = json.dumps(list(parameter.values)) if hasattr(parameter, "values") else parameter.value

        with self.lock:
            self.queries.append((str(sql), params))
            cursor = self.db.execute(translate(sql), params)
            names = [item[0] for item in cursor.description]

            return [dict(zip(names, values)) for values in cursor.fetchall()]

    # --- metadata -------------------------------------------------------------------------------------------------------------

    def get_catalog(self, catalog_id: str) -> dict:
        row = self.catalogs.get(catalog_id)

        if row is None or not row.get("activo"):
            raise HTTPException(status_code=404, detail="Catalogo no encontrado")

        return dict(row)

    def catalog_state(self, catalog_id: str) -> dict:
        if catalog_id not in self.catalogs:
            raise HTTPException(status_code=404, detail="Catalogo no encontrado")

        return dict(self.catalogs[catalog_id])

    def active_fields(self, catalog_id: str) -> list[dict]:
        rows = [f for f in self.fields if f["catalogo_id"] == catalog_id and f["activo"]]

        return [{k: v for k, v in f.items() if k not in ("clave_referencia", "referencia", "calculo")} for f in sorted(rows, key=lambda f: f["orden"])]

    def all_fields(self, catalog_id: str) -> list[dict]:
        return [dict(f) for f in self.fields if f["catalogo_id"] == catalog_id]

    # Lecturas por lote (CL-10, M2): cada llamada cuenta como UNA consulta de metadata.
    def catalog_states(self, catalog_ids) -> dict:
        self.batch_calls.append("states")

        return {i: dict(self.catalogs[i]) for i in set(catalog_ids) if i in self.catalogs}

    def fields_many(self, catalog_ids) -> dict:
        self.batch_calls.append("fields")

        return {i: self.all_fields(i) for i in set(catalog_ids)}

    def allowlist(self, organization_id: str) -> list:
        self.batch_calls.append("allowlist")

        return []

    def metadata_query(self, sql: str, parameters: list, *args, **kwargs) -> list[dict]:
        """Las dos consultas propias de reference_read: campos REFERENCIA de un catalogo y referencias entrantes."""

        params = {p.name: p.value for p in parameters}
        self.queries.append((sql, params))
        # Las columnas de metadata citadas deben existir de verdad (la simulacion no ejecuta estas consultas).
        known = set(re.findall(r"c\.(\w+)", catalog_service._CATALOG_COLUMNS))
        unknown = set(re.findall(r"\bc\.(\w+)", sql)) - known
        unknown |= set(re.findall(r"\bf\.(\w+)", sql)) - set(re.findall(r"(\w+),?\s*$", catalog_service._field_columns(False), re.M)) - {"referencia", "clave_referencia"}
        assert not unknown, unknown

        if "SELECT campo_id, clave_referencia" in sql:
            return [{"campo_id": f["campo_id"], "clave_referencia": f["clave_referencia"]} for f in self.fields
                    if f["catalogo_id"] == params["catalogo_id"] and f["activo"] and f.get("clave_referencia") is not None]

        if "JSON_VALUE(f.referencia" in sql:
            found = []

            for f in self.fields:
                catalog = self.catalogs[f["catalogo_id"]]

                if f["referencia"] and json.loads(f["referencia"])["catalogo_id"] == params["catalogo_id"] and catalog["organizacion_id"] == params["organizacion_id"]:
                    found.append({"catalogo_id": f["catalogo_id"], "nombre": catalog["nombre"], "campo_id": f["campo_id"], "nombre_campo": f["nombre_campo"], "activo": f["activo"]})

            return found

        rows = [f for f in self.fields if f["catalogo_id"] == params["catalogo_id"] and f["referencia"]]

        return [{name: f[name] for name in ("campo_id", "nombre_campo", "tipo", "activo", "orden", "referencia")} for f in sorted(rows, key=lambda f: f["orden"])]


class StageThreeBase(unittest.TestCase):
    """Conecta el mundo SQLite al servicio real: funcion encendida y metadata migrada salvo que la prueba lo cambie."""

    switch = True
    migrated = True

    def setUp(self):
        metadata_cache.clear()
        self.addCleanup(metadata_cache.clear)
        self.w = Stage3World()
        self.addCleanup(self.w.db.close)
        world = self.w
        client = mock.MagicMock()
        client.delete_table.side_effect = world.delete_table
        client.query.side_effect = lambda sql, job_config=None, **kwargs: SimpleNamespace(result=lambda: world.run(sql, job_config))
        patchers = [
            mock.patch.object(settings, "reference_keys_enabled", self.switch),
            mock.patch.object(settings, "calculated_fields_enabled", False),
            mock.patch.object(reference_read, "schema_present", lambda: self.migrated),
            mock.patch.object(reference_read, "_query", world.metadata_query),
            mock.patch.object(rg, "guards_active", lambda: self.switch or self.migrated),
            mock.patch.object(rg, "_dataset_allowed", lambda destination, origin, entries=None: True),
            mock.patch.object(catalog_dataset_service, "load_allowlist", world.allowlist),
            mock.patch.object(reference_key_service, "_catalog_state", world.catalog_state),
            mock.patch.object(reference_key_service, "_catalog_states", world.catalog_states),
            mock.patch.object(reference_key_service, "_fields_many", world.fields_many),
            mock.patch.object(reference_key_service, "_fields", world.all_fields),
            mock.patch.object(catalog_service, "get_catalog", world.get_catalog),
            mock.patch.object(catalog_service, "get_catalog_row_any_status", world.catalog_state),
            mock.patch.object(catalog_service, "get_catalog_fields", world.active_fields),
            mock.patch.object(catalog_service, "_fields_fresh", world.active_fields),
            mock.patch.object(catalog_service, "_fetch_table", world.fetch_table),
            mock.patch.object(catalog_service, "_is_managed", lambda table, catalog: True),
            mock.patch.object(catalog_service, "_run_data_query", world.run),
            mock.patch.object(bigquery_service, "client", client),
            mock.patch.object(bigquery_service, "execute_query", world.execute_ddl),
        ]

        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    # --- escenario comun: destino con dos referencias --------------------------------------------------------------------------

    def scenario(self, *, historic_destination=False):
        """Origen Normal `clientes` (llave STRING, con retencion), origen Historico `sucursales` (llave INT64) y destino con ambas referencias."""

        w = self.w
        clients = w.catalog(1, [("codigo", "STRING", {"key": True}), ("nombre", "STRING"), ("secreto", "STRING")], retention=True)
        branches = w.catalog(2, [("numero", "INT64", {"key": True}), ("sucursal", "STRING")], historic=True)
        target = w.catalog(3, [("folio", "STRING")], historic=historic_destination)
        w.reference(target, "cliente", clients, shown="nombre")
        w.reference(target, "plaza", branches, shown="sucursal", tipo="INT64")

        w.add(clients, "c1", codigo="A1", nombre="Acme", secreto="oculto")
        w.add(clients, "c2", codigo="b2 ", nombre="Beta", secreto="oculto")
        w.add(clients, "c3", codigo="Z9", nombre="Zeta baja", secreto="oculto", _activo=False)
        w.add(clients, "c4", codigo="D1", nombre="Duplicada uno", secreto="oculto")
        w.add(clients, "c5", codigo="d1", nombre="Duplicada dos", secreto="oculto")          # duplicado heredado (misma forma de comparacion)

        w.add(branches, "s1", numero=10, sucursal="Centro")
        w.add(branches, "s2", numero=20, sucursal="Cerrada", _vigencia_hasta=TODAY)
        w.add(branches, "s3", numero=30, sucursal="Futura", _vigencia_desde="2026-12-09")

        for number, (client, branch) in enumerate((("A1", 10), ("B2", 20), ("Z9", 30), ("D1", 99), (None, None), ("NO", 10)), start=1):
            w.add(target, f"r{number}", folio=f"F{number}", cliente=client, plaza=branch)

        return clients, branches, target

    def sync(self, catalog_id: str) -> None:
        catalog_service.sync_reference_view(catalog_id)

        if self.w.catalogs[catalog_id]["modo_vigencia"] == "historico":
            catalog_service.sync_actual_view(catalog_id)

        metadata_cache.clear()

    def assertRejected(self, code, call):
        with self.assertRaises(HTTPException) as context:
            call()

        self.assertEqual(context.exception.detail["code"], code)

        return context.exception
