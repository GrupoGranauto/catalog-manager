"""Estado real de la tabla fisica frente a la definicion de campos (table_sync_status), bloqueo del tipo una vez creada la columna y choque de tipos al recrear un campo.

Es la fuente del bloqueo de navegacion de la pantalla Campos. Sin red: BigQuery es un cliente falso.

    python -m unittest discover -s tests -v
"""

import inspect
import unittest
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException

from test_authorization import AuthzBase  # noqa: F401  (configura el entorno de pruebas antes de importar la app)

from app.services import catalog_service as cs_mod
from app.services.catalog_service import (
    INTERNAL_COLUMNS,
    MSG_TYPE_CLASH,
    MSG_TYPE_LOCKED,
    UnmanagedTableError,
    catalog_service,
)

CATALOG = {"catalogo_id": "C-1", "organizacion_id": "orgA", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t", "activo": True}
INTERNAL = list(INTERNAL_COLUMNS)

DEFAULT_TYPES = {"registro_id": "STRING", "fecha_creacion": "TIMESTAMP", "fecha_actualizacion": "TIMESTAMP", "creado_por": "STRING", "actualizado_por": "STRING"}


def field(name, tipo="STRING", campo_id=None):
    return {"campo_id": campo_id or name, "nombre_campo": name, "etiqueta": name, "tipo": tipo, "obligatorio": False, "orden": 1, "activo": True}


def table(*columns, managed=True):
    """Columnas como nombre (tipo STRING/TIMESTAMP segun corresponda) o (nombre, tipo_bigquery)."""

    schema = []

    for column in columns:
        name, kind = column if isinstance(column, tuple) else (column, DEFAULT_TYPES.get(column.lower(), "STRING"))
        schema.append(SimpleNamespace(name=name, field_type=kind))

    labels = {"managed_by": "catalog-manager", "catalogo_id": "c-1"} if managed else {}

    return SimpleNamespace(schema=schema, labels=labels)


def full(*extra):
    """registro_id + campos + columnas internas."""

    return table("registro_id", *extra, *INTERNAL)


class Client:
    def __init__(self, bq_table):
        self.bq_table = bq_table
        self.calls = 0
        self.updates = []

    def get_table(self, ref):
        from google.api_core.exceptions import NotFound

        self.calls += 1

        if self.bq_table is None:
            raise NotFound(ref)

        return self.bq_table

    def query(self, sql, job_config=None):
        self.updates.append(" ".join(sql.split()))

        return SimpleNamespace(result=lambda: [], num_dml_affected_rows=1)


class Case(unittest.TestCase):
    def run_with(self, bq_table, fields, func, catalog=CATALOG):
        self.client = Client(bq_table)

        def row_any_status(cid):        # PERF-3: table_sync_status lee la fila de la lectura cacheada (cualquier estado); 404 si no existe
            if not catalog:
                raise HTTPException(status_code=404, detail="Catalogo no encontrado")

            return dict(catalog)

        with mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: dict(catalog) if catalog else None), \
                mock.patch.object(catalog_service, "get_catalog_row_any_status", row_any_status), \
                mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(catalog)), \
                mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: [dict(f) for f in fields]), \
                mock.patch.object(cs_mod.bigquery_service, "client", self.client):
            return func()

    def status(self, bq_table, fields, catalog=CATALOG):
        return self.run_with(bq_table, fields, lambda: catalog_service.table_sync_status("C-1"), catalog)

    def update(self, bq_table, fields, campo_id, tipo, orden=1):
        return self.run_with(bq_table, fields, lambda: catalog_service.update_catalog_field("C-1", campo_id, "Etiqueta", tipo, False, orden))

    def create(self, bq_table, fields, name, tipo, orden=9):
        return self.run_with(bq_table, fields, lambda: catalog_service.create_catalog_field("C-1", name, name, tipo, False, orden, "u"))

    def code_of(self, func, *args):
        with self.assertRaises(HTTPException) as caught:
            func(*args)

        return caught.exception.status_code, caught.exception.detail


EMPTY = {"missing_columns": [], "type_mismatches": [], "physical_fields": []}


class TableSync(Case):
    def test_tabla_inexistente_con_campos_esta_pendiente(self):
        self.assertEqual(self.status(None, [field("GERENTE"), field("EDAD")]), {"exists": False, "synchronized": False, "pending": True, **EMPTY})

    def test_tabla_inexistente_sin_campos_no_esta_pendiente(self):
        # Nada que crear: no se bloquea al usuario por visitar Campos de un catalogo vacio.
        self.assertEqual(self.status(None, []), {"exists": False, "synchronized": False, "pending": False, **EMPTY})

    def test_columnas_y_tipos_coinciden_esta_sincronizada(self):
        result = self.status(full("GERENTE", ("EDAD", "INTEGER")), [field("GERENTE"), field("EDAD", "INT64")])

        self.assertEqual(result, {"exists": True, "synchronized": True, "pending": False, "missing_columns": [], "type_mismatches": [], "physical_fields": ["GERENTE", "EDAD"]})

    def test_los_nombres_de_tipo_heredados_de_bigquery_se_normalizan(self):
        columns = full(("A", "INTEGER"), ("B", "BOOLEAN"), ("C", "NUMERIC"), ("D", "DATE"), ("E", "TIMESTAMP"), ("F", "DATETIME"), ("G", "STRING"))
        fields = [field("A", "INT64"), field("B", "BOOL"), field("C", "NUMERIC"), field("D", "DATE"), field("E", "TIMESTAMP"), field("F", "DATETIME"), field("G", "IMAGEN")]

        self.assertTrue(self.status(columns, fields)["synchronized"])           # IMAGEN se guarda como STRING

    def test_un_campo_nuevo_sin_columna_deja_la_tabla_pendiente(self):
        result = self.status(full("GERENTE"), [field("GERENTE"), field("FECHA_NACIMIENTO", "DATE")])

        self.assertEqual((result["synchronized"], result["pending"], result["missing_columns"], result["type_mismatches"]), (False, True, ["FECHA_NACIMIENTO"], []))

    def test_mismo_nombre_y_tipo_diferente_deja_la_tabla_pendiente(self):
        result = self.status(full(("EDAD", "STRING")), [field("EDAD", "INT64")])

        self.assertEqual(result["type_mismatches"], [{"field": "EDAD", "expected": "INT64", "actual": "STRING"}])
        self.assertEqual((result["synchronized"], result["pending"], result["missing_columns"]), (False, True, []))

    def test_varios_desajustes_y_columnas_faltantes_a_la_vez(self):
        result = self.status(full(("A", "STRING"), ("B", "BOOLEAN")), [field("A", "DATE"), field("B", "BOOL"), field("C", "INT64")])

        self.assertEqual(result["type_mismatches"], [{"field": "A", "expected": "DATE", "actual": "STRING"}])
        self.assertEqual(result["missing_columns"], ["C"])
        self.assertTrue(result["pending"])

    def test_la_comparacion_de_nombres_no_distingue_mayusculas(self):
        result = self.status(table("REGISTRO_ID", "gerente", *[name.upper() for name in INTERNAL]), [field("GERENTE")])

        self.assertTrue(result["synchronized"])
        self.assertEqual(result["physical_fields"], ["GERENTE"])

    def test_faltan_las_columnas_internas(self):
        result = self.status(table("registro_id", "GERENTE"), [field("GERENTE")])

        self.assertEqual(result["missing_columns"], INTERNAL)
        self.assertTrue(result["pending"])

    def test_etiqueta_orden_y_obligatoriedad_son_metadata_logica_y_no_dejan_pendiente(self):
        # No forman parte de la estructura fisica: las columnas se crean nullable y la obligatoriedad se valida en la aplicacion.
        physical = full("GERENTE", ("EDAD", "INTEGER"))
        changed = [dict(field("GERENTE"), etiqueta="Gerente general", orden=7, obligatorio=True), dict(field("EDAD", "INT64"), obligatorio=True)]

        self.assertTrue(self.status(physical, changed)["synchronized"])

    def test_un_campo_desactivado_no_cuenta_aunque_su_columna_siga_en_la_tabla(self):
        self.assertTrue(self.status(full("GERENTE", "VIEJO"), [field("GERENTE")])["synchronized"])

    def test_tabla_que_no_es_del_catalogo_es_409(self):
        with self.assertRaises(UnmanagedTableError):
            self.status(table("registro_id", managed=False), [field("GERENTE")])

        with self.assertRaises(UnmanagedTableError):
            self.status(SimpleNamespace(schema=[], labels={"managed_by": "catalog-manager", "catalogo_id": "otro"}), [field("GERENTE")])

    def test_funciona_para_catalogos_inactivos_y_falla_si_no_existe(self):
        self.assertFalse(self.status(None, [field("A")], catalog=dict(CATALOG, activo=False))["exists"])

        status, _ = self.code_of(self.status, None, [], None)

        self.assertEqual(status, 404)

    def test_siempre_consulta_bigquery_sin_cache(self):
        self.status(None, [field("A")])

        self.assertNotIn("cached_metadata", inspect.getsource(catalog_service.table_sync_status))
        self.assertEqual(self.client.calls, 1)

    def test_las_columnas_internas_son_las_que_crea_create_physical_table(self):
        # create_physical_table delega en _create_or_update_table (y luego sincroniza la vista de campos calculados): las columnas se definen en esta ultima.
        source = inspect.getsource(catalog_service._create_or_update_table)

        for name in INTERNAL_COLUMNS:
            self.assertIn(f'("{name}"', source)

        self.assertIn('("registro_id", "STRING")', source)

    def test_la_respuesta_no_incluye_rutas_ni_identificadores_de_infraestructura(self):
        result = self.status(full("GERENTE"), [field("GERENTE")])

        for forbidden in ("p.d.t", "proyecto", "dataset", "tabla_bigquery"):
            self.assertNotIn(forbidden, str(result))

    def test_nunca_marca_sincronizada_una_tabla_con_tipos_distintos(self):
        for physical, logical in (("STRING", "INT64"), ("INTEGER", "STRING"), ("DATE", "TIMESTAMP"), ("BOOLEAN", "INT64"), ("NUMERIC", "INT64")):
            with self.subTest(physical=physical, logical=logical):
                result = self.status(full(("X", physical)), [field("X", logical)])

                self.assertFalse(result["synchronized"])
                self.assertTrue(result["pending"])


class TypeLock(Case):
    """Una vez que el campo tiene columna fisica su tipo no se puede cambiar (el backend, no solo la interfaz)."""

    def test_con_columna_fisica_el_cambio_de_tipo_es_409(self):
        physical = full(("EDAD", "STRING"))

        status, detail = self.code_of(self.update, physical, [field("EDAD", "STRING")], "EDAD", "INT64")

        self.assertEqual((status, detail), (409, MSG_TYPE_LOCKED))
        self.assertEqual(self.client.updates, [], "no se escribio nada")

    def test_cambios_entre_tipos_con_el_mismo_tipo_fisico_tambien_se_bloquean(self):
        # STRING <-> IMAGEN comparten columna STRING, pero cambian el comportamiento del campo: tras crear la tabla el tipo no cambia.
        self.assertEqual(self.code_of(self.update, full(("FOTO", "STRING")), [field("FOTO", "STRING")], "FOTO", "IMAGEN")[0], 409)

    def test_sin_tabla_fisica_el_tipo_sigue_editable(self):
        self.update(None, [field("EDAD", "STRING")], "EDAD", "INT64")

        self.assertEqual(len(self.client.updates), 1)

    def test_campo_sin_columna_fisica_aun_es_editable(self):
        self.update(full("GERENTE"), [field("GERENTE"), field("NUEVO", "STRING")], "NUEVO", "DATE", orden=2)

        self.assertEqual(len(self.client.updates), 1)

    def test_mantener_el_mismo_tipo_con_columna_fisica_si_se_puede_y_no_consulta_bigquery(self):
        self.update(full(("EDAD", "INTEGER")), [field("EDAD", "INT64")], "EDAD", "int64")

        self.assertEqual(len(self.client.updates), 1)
        self.assertEqual(self.client.calls, 0)

    def test_reparacion_un_campo_ya_desalineado_puede_volver_al_tipo_de_su_columna(self):
        physical = full(("EDAD", "STRING"))
        fields = [field("EDAD", "INT64")]                      # la definicion ya no coincide con la columna (datos anteriores)

        self.update(physical, fields, "EDAD", "STRING")

        self.assertEqual(len(self.client.updates), 1)

    def test_reparacion_no_permite_otro_tipo_distinto_al_de_la_columna(self):
        physical = full(("EDAD", "STRING"))

        self.assertEqual(self.code_of(self.update, physical, [field("EDAD", "INT64")], "EDAD", "DATE")[0], 409)

    def test_tabla_de_otro_catalogo_no_se_toca(self):
        with self.assertRaises(UnmanagedTableError):
            self.update(table("registro_id", ("EDAD", "STRING"), managed=False), [field("EDAD", "STRING")], "EDAD", "INT64")

    def test_etiqueta_orden_y_obligatoriedad_siguen_siendo_editables_con_tabla(self):
        self.run_with(full(("EDAD", "INTEGER")), [field("EDAD", "INT64")],
                      lambda: catalog_service.update_catalog_field("C-1", "EDAD", "Edad en anios", "INT64", True, 5))

        self.assertEqual(len(self.client.updates), 1)


class TypeClash(Case):
    """Recrear un campo con el nombre de una columna fisica existente exige el mismo tipo (si no, metadata != BigQuery)."""

    def test_nombre_de_columna_fisica_con_otro_tipo_es_409(self):
        # EDAD (STRING) se desactivo y ahora se quiere crear de nuevo como INT64: la columna no cambiaria.
        status, detail = self.code_of(self.create, full(("EDAD", "STRING")), [field("GERENTE")], "EDAD", "INT64")

        self.assertEqual((status, detail), (409, MSG_TYPE_CLASH))
        self.assertEqual(self.client.updates, [])

    def test_mismo_tipo_que_la_columna_se_acepta(self):
        self.create(full(("EDAD", "INTEGER")), [field("GERENTE")], "EDAD", "INT64")

        self.assertEqual(len(self.client.updates), 1)

    def test_sin_columna_o_sin_tabla_se_acepta(self):
        self.create(full("GERENTE"), [field("GERENTE")], "NUEVO", "DATE")
        self.create(None, [field("GERENTE")], "OTRO", "DATE")

    def test_la_creacion_interna_de_un_catalogo_nuevo_no_consulta_bigquery(self):
        self.client = Client(None)

        with mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(CATALOG)), \
                mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: []), \
                mock.patch.object(cs_mod.bigquery_service, "client", self.client):
            catalog_service.create_catalog_field("C-1", "A", "A", "STRING", False, 1, "u", check_physical=False)

        self.assertEqual(self.client.calls, 0)
        self.assertIn("check_physical=False", inspect.getsource(catalog_service.create_catalog))


class Sources(unittest.TestCase):
    def test_la_documentacion_explica_la_metadata_logica_y_el_bloqueo_de_tipo(self):
        from pathlib import Path

        text = (Path(__file__).resolve().parents[2] / "docs" / "campos-tabla-pendiente.md").read_text(encoding="utf-8")

        for needle in ("type_mismatches", "obligatoriedad", "metadata lógica", "no puede modificarse después de crear la tabla física", "popstate"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
