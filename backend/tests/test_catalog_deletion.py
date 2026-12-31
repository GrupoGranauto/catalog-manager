"""A-28: eliminacion definitiva de catalogos: orden seguro, reintentos e idempotencia.

BigQuery es un doble con estado (fila de `catalogos`, campos, tablas con etiquetas) y con inyeccion de fallos; registra el
orden exacto de las operaciones. Nada toca GCP real ni borra datos reales.
"""

import importlib.util
import identity_script
import inspect
import sys
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from google.api_core.exceptions import NotFound

from app.routes import catalogs as routes
from app.services import catalog_identity
from app.services import catalog_service as mod
from app.services.bq_policy import GovernedClient
from app.services.catalog_service import (
    DELETE_STATE_DELETING,
    DELETE_STATE_TABLE_DELETED,
    DeleteInProgressError,
    TableMissingError,
    UnmanagedTableError,
    catalog_service,
    deletion_plan,
)
from app.utils.auth import require_super_admin
from app.utils.cache import metadata_cache

CAT = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
OTHER = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
REF = "p.d.t"
GOOD = {"managed_by": "catalog-manager", "catalogo_id": CAT}
SUPER = {"usuario_id": "u-super", "email": "root@example.invalid", "is_super_admin": True, "roles": []}
ROOT = Path(__file__).resolve().parents[2]


class Row:
    def __init__(self, data):
        self.data = dict(data)

    def items(self):
        return self.data.items()


class Job:
    def __init__(self, affected=1, rows=None):
        self.num_dml_affected_rows = affected
        self.rows = rows or []

    def result(self):
        return self.rows


class Table:
    def __init__(self, labels=None):
        self.labels = dict(labels or {})


class World:
    """Estado + doble de BigQuery con registro de operaciones e inyeccion de fallos."""

    def __init__(self):
        self.row = {"catalogo_id": CAT, "organizacion_id": "orgA", "nombre": "Cat", "proyecto_bigquery": "p", "dataset_bigquery": "d",
                    "tabla_bigquery": "t", "activo": False, "borrado_solicitado": True, "borrado_solicitado_por": "user@example.com", "borrado_estado": None}
        self.campos = [{"campo_id": "1"}, {"campo_id": "2"}]
        self.tables = {REF: Table(GOOD)}
        self.calls = []
        self.fail = {}
        self.users = {}              # usuario_id -> email (tabla `usuarios`)
        self.requests = []           # sentencias de solicitud de borrado ejecutadas
        self.hooks = {}              # callbacks de un solo uso para intercalar otra accion en mitad de una operacion (carreras)

    def display(self, row, text):
        """La fila tal como la devuelve el SQL de lectura: con el JOIN a `usuarios` y COALESCE(u.email, c.borrado_solicitado_por), el email si hay usuario y, si no, el valor almacenado."""

        shown = dict(row)

        if "LEFT JOIN `" in text and "usuarios` u ON u.usuario_id = c.borrado_solicitado_por" in text and "COALESCE(u.email, c.borrado_solicitado_por) AS borrado_solicitado_por" in text:
            stored = row.get("borrado_solicitado_por")
            shown["borrado_solicitado_por"] = self.users.get(stored, stored)
        else:
            shown["borrado_solicitado_por"] = row.get("borrado_solicitado_por")

        return shown

    def maybe_fail(self, name):
        if self.fail.get(name, 0):
            self.fail[name] -= 1
            raise RuntimeError("boom con detalles internos: SELECT secreto")

    # --- cliente BigQuery ---
    def get_table(self, ref):
        self.calls.append("get_table")

        if ref not in self.tables:
            raise NotFound(ref)

        return self.tables[ref]

    def delete_table(self, ref, not_found_ok=False):
        self.calls.append("delete_table")
        self.maybe_fail("delete_table")

        hook = self.hooks.pop("delete_table", None)

        if hook:
            hook()                                    # otra accion ocurre mientras la aprobacion esta borrando la tabla

        if ref not in self.tables:
            raise NotFound(ref)

        del self.tables[ref]

    def query(self, sql, job_config=None):
        scripted = identity_script.execute(self.query, sql, job_config)

        if scripted is not identity_script.NOT_SCRIPT:
            return scripted
        text = " ".join(sql.split())
        params = {p.name: p.value for p in (job_config.query_parameters if job_config else [])}

        if text.startswith("UPDATE") and "borrado_estado = @state" in text:
            state = params["state"]
            self.calls.append(f"set_state:{state}")
            self.maybe_fail(f"set_state:{state}")

            if self.row and self.row["borrado_solicitado"]:
                self.row["borrado_estado"] = state
                return Job(1)

            return Job(0)

        if text.startswith("DELETE FROM") and "catalog_field_structure_control" in text:
            return Job()                                  # la fila de control se retira con el catalogo (no forma parte de la secuencia observada)

        if text.startswith("DELETE FROM") and "catalogos_campos" in text:
            self.calls.append("delete_children")
            self.maybe_fail("delete_children")
            self.campos.clear()
            return Job()

        if text.startswith("DELETE FROM") and ".catalogos`" in text:
            self.calls.append("delete_parent")
            self.maybe_fail("delete_parent")
            self.row = None
            return Job()

        # Reactivar (SET activo = TRUE ... WHERE activo = FALSE): con borrado_solicitado = FALSE en la MISMA sentencia limpia la solicitud pendiente.
        if text.startswith("UPDATE") and "SET activo = TRUE" in text:
            if self.row["activo"]:
                return Job(0)

            if "borrado_estado IS NULL" in text and self.row.get("borrado_estado"):
                return Job(0)                                     # el doble respeta el predicado de estado si la sentencia lo declara

            self.calls.append("reactivate")
            self.row["activo"] = True

            if "borrado_solicitado = FALSE" in text:
                self.row["borrado_solicitado"] = False
                self.row["borrado_solicitado_por"] = None

            return Job(1)

        # Desactivar (SET activo = FALSE ... WHERE activo = TRUE): no toca las columnas de borrado.
        if text.startswith("UPDATE") and "SET activo = FALSE" in text:
            if not self.row["activo"]:
                return Job(0)

            self.calls.append("deactivate")
            self.row["activo"] = False

            return Job(1)

        if text.startswith("UPDATE") and "borrado_solicitado = FALSE," in text:
            if "borrado_solicitado = TRUE" in text and not self.row.get("borrado_solicitado"):
                return Job(0)                                     # WHERE borrado_solicitado = TRUE: sin solicitud no hay filas afectadas

            if "borrado_estado IS NULL" in text and self.row.get("borrado_estado"):
                return Job(0)                                     # el doble respeta el predicado de estado si la sentencia lo declara

            self.calls.append("reject")
            self.row["borrado_solicitado"] = False
            self.row["borrado_solicitado_por"] = None
            return Job(1)

        if text.startswith("UPDATE") and "borrado_solicitado = TRUE," in text:
            if self.row["activo"]:
                return Job(0)                                     # WHERE activo = FALSE: solo se solicita el borrado de un catalogo inactivo

            if "borrado_solicitado IS NOT TRUE" in text and self.row["borrado_solicitado"]:
                return Job(0)                                     # una solicitud pendiente no se reemplaza

            self.calls.append("request")
            self.row["borrado_solicitado"] = True
            self.requests.append(text)
            self.row["borrado_solicitado_por"] = params.get("actor_id")
            return Job(1)

        # Solicitudes pendientes (WHERE c.activo = FALSE AND c.borrado_solicitado = TRUE): el doble aplica el mismo predicado a la fila.
        if text.startswith("SELECT") and "c.activo = FALSE" in text and "c.borrado_solicitado = TRUE" in text:
            self.calls.append("list_requests")
            pending = bool(self.row) and not self.row["activo"] and bool(self.row["borrado_solicitado"])

            return Job(rows=[Row(self.display(self.row, text))] if pending else [])

        # Listado de catalogos de una organizacion (get_catalogs): el doble filtra por organizacion y `activo` y resuelve igual que el SQL.
        if text.startswith("SELECT") and "c.organizacion_id = @organization_id" in text and "c.activo = @activo" in text:
            self.calls.append("list_catalogs")
            match = bool(self.row) and self.row["organizacion_id"] == params["organization_id"] and self.row["activo"] == params["activo"]

            return Job(rows=[Row(self.display(self.row, text))] if match else [])

        # Cruces entrantes desde otros catalogos: en este mundo no hay ninguno.
        if text.startswith("SELECT COUNT(*) AS total") and "$.origen.catalogo_id" in text:
            return Job(rows=[Row({"total": 0})])

        raise AssertionError(f"sentencia inesperada: {text[:80]}")


class Base(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.audit = []
        patchers = [
            mock.patch.object(mod.bigquery_service, "client", self.w),
            mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: dict(self.w.row) if self.w.row else None),
            mock.patch.object(routes.audit_service, "event",
                              lambda actor, action, **kw: self.audit.append({"accion": getattr(action, "value", action), "actor": actor, **kw})),
        ]

        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

        metadata_cache.clear()

    def approve(self, physical=True, **kwargs):
        return catalog_service.approve_permanent_deletion(CAT, physical, **kwargs)

    def writes(self):
        return [c for c in self.w.calls if c != "get_table"]


# ---------------------------------------------------------------------------
# 1) Orden seguro
# ---------------------------------------------------------------------------
class Order(Base):
    def test_orden_exacto_de_una_eliminacion_completa(self):
        trace = []
        result = self.approve(trace=trace)

        self.assertEqual(self.w.calls, ["get_table", "get_table", "set_state:DELETING", "get_table", "delete_table",  # 2.º get_table: esquema de metadata (CAT-LOOKUP, protecciones activas con metadata migrada)
                                        "set_state:TABLE_DELETED", "delete_children", "delete_parent"])
        self.assertEqual(trace, deletion_plan(True, None))
        self.assertTrue(result["table_dropped"])
        self.assertIsNone(self.w.row)
        self.assertEqual(self.w.campos, [])
        self.assertNotIn(REF, self.w.tables)

    def test_la_fila_principal_se_borra_siempre_al_final_nunca_primero(self):
        self.approve()

        self.assertEqual(self.w.calls[-1], "delete_parent")
        self.assertLess(self.w.calls.index("delete_table"), self.w.calls.index("delete_parent"))
        self.assertLess(self.w.calls.index("delete_children"), self.w.calls.index("delete_parent"))

    def test_regresion_el_codigo_no_borra_metadata_antes_de_la_tabla(self):
        source = inspect.getsource(catalog_service.approve_permanent_deletion.__wrapped__
                                   if hasattr(catalog_service.approve_permanent_deletion, "__wrapped__")
                                   else catalog_service.approve_permanent_deletion)

        self.assertLess(source.index("delete_table("), source.index("catalogos_campos"))
        self.assertLess(source.index("catalogos_campos"), source.index(".catalogos` WHERE"))

    def test_se_usa_la_api_estructurada_no_sql_drop(self):
        source = inspect.getsource(mod.CatalogService.approve_permanent_deletion)

        self.assertNotIn("DROP TABLE", source)
        self.assertIn("delete_table(", source)

    def test_sin_borrar_la_tabla_solo_se_marca_y_se_limpia_la_metadata(self):
        trace = []
        result = self.approve(physical=False, trace=trace)

        self.assertFalse(result["table_dropped"])
        self.assertIn(REF, self.w.tables)                                   # tabla retenida a proposito
        self.assertNotIn("delete_table", self.w.calls)
        self.assertEqual(trace, deletion_plan(False, None))

    def test_el_plan_cubre_los_estados(self):
        self.assertEqual(deletion_plan(True, None)[-2:], ["eliminar_campos", "eliminar_catalogo"])
        self.assertNotIn("eliminar_tabla", deletion_plan(True, DELETE_STATE_TABLE_DELETED))
        self.assertNotIn("marcar_eliminando", deletion_plan(False, DELETE_STATE_DELETING))


# ---------------------------------------------------------------------------
# 2) Fallos parciales y reintentos
# ---------------------------------------------------------------------------
class PartialFailures(Base):
    def test_falla_el_borrado_de_la_tabla(self):
        self.w.fail["delete_table"] = 1

        with self.assertRaises(RuntimeError):
            self.approve()

        self.assertIsNotNone(self.w.row)                                     # catalogo intacto
        self.assertEqual(len(self.w.campos), 2)
        self.assertEqual(self.w.row["borrado_estado"], DELETE_STATE_DELETING)
        self.assertNotIn("delete_children", self.w.calls)
        self.assertNotIn("delete_parent", self.w.calls)

        result = self.approve()                                              # reintento: la tabla sigue ahi

        self.assertTrue(result["table_dropped"])
        self.assertIsNone(self.w.row)

    def test_falla_la_limpieza_de_campos_despues_de_borrar_la_tabla_y_el_reintento_continua(self):
        self.w.fail["delete_children"] = 1

        with self.assertRaises(RuntimeError):
            self.approve()

        self.assertEqual(self.w.row["borrado_estado"], DELETE_STATE_TABLE_DELETED)    # constancia de la fase fisica
        self.assertNotIn(REF, self.w.tables)

        result = self.approve()                                              # sin confirmar nada: hay constancia

        self.assertFalse(result["table_dropped"])
        self.assertIsNone(self.w.row)
        self.assertEqual(self.w.calls.count("delete_table"), 1)             # no intento borrar ni recrear nada
        self.assertNotIn(REF, self.w.tables)

    def test_falla_el_borrado_de_la_fila_principal_y_el_reintento_termina(self):
        self.w.fail["delete_parent"] = 1

        with self.assertRaises(RuntimeError):
            self.approve()

        self.assertIsNotNone(self.w.row)
        self.assertEqual(self.w.campos, [])
        self.assertEqual(self.w.row["borrado_estado"], DELETE_STATE_TABLE_DELETED)

        self.approve()

        self.assertIsNone(self.w.row)
        self.assertEqual(self.w.calls.count("delete_table"), 1)

    def test_falla_al_marcar_la_tabla_como_eliminada_exige_confirmar_la_tabla_ausente(self):
        self.w.fail["set_state:TABLE_DELETED"] = 1

        with self.assertRaises(RuntimeError):
            self.approve()

        self.assertNotIn(REF, self.w.tables)                                 # la tabla ya se borro...
        self.assertEqual(self.w.row["borrado_estado"], DELETE_STATE_DELETING)   # ...pero no hay constancia

        with self.assertRaises(TableMissingError):                           # no se oculta
            self.approve()

        self.approve(acknowledge_missing_table=True)                         # el SUPER_ADMIN lo confirma

        self.assertIsNone(self.w.row)

    def test_un_error_al_marcar_eliminando_no_toca_nada(self):
        self.w.fail["set_state:DELETING"] = 1

        with self.assertRaises(RuntimeError):
            self.approve()

        self.assertIn(REF, self.w.tables)
        self.assertNotIn("delete_table", self.w.calls)
        self.assertIsNotNone(self.w.row)

    def test_doble_aprobacion_secuencial_es_idempotente(self):
        self.approve()
        calls = list(self.w.calls)

        with self.assertRaises(HTTPException) as ctx:
            self.approve()

        self.assertEqual(ctx.exception.status_code, 400)                     # ya no hay solicitud: nada mas se ejecuta
        self.assertEqual(self.w.calls, calls)


# ---------------------------------------------------------------------------
# 3) Tabla ausente: nunca se asume que "todo esta bien"
# ---------------------------------------------------------------------------
class MissingTable(Base):
    def test_primera_aprobacion_con_tabla_ausente_sin_constancia_es_409_visible(self):
        del self.w.tables[REF]

        with self.assertRaises(TableMissingError) as ctx:
            self.approve()

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(self.writes(), [])                                  # no se marco ni se borro nada
        self.assertEqual(len(self.w.campos), 2)

    def test_confirmando_expresamente_se_limpia_solo_la_metadata(self):
        del self.w.tables[REF]

        result = self.approve(acknowledge_missing_table=True)

        self.assertFalse(result["table_dropped"])
        self.assertIsNone(self.w.row)

    def test_la_confirmacion_solo_cuenta_si_es_true_en_el_cuerpo(self):
        del self.w.tables[REF]

        with self.assertRaises(TableMissingError):
            routes.approve_catalog_deletion(catalog_id=CAT, data={"delete_physical_table": True, "acknowledge_missing_table": "true"},
                                            current_user=SUPER)

    def test_la_tabla_desaparece_entre_la_verificacion_y_el_borrado(self):
        original = self.w.delete_table

        def vanishing(ref, not_found_ok=False):
            self.w.tables.pop(REF, None)                                     # otro proceso la borro justo antes
            return original(ref, not_found_ok)

        self.w.delete_table = vanishing

        with self.assertRaises(TableMissingError):
            self.approve()

        self.assertIsNotNone(self.w.row)

    def test_si_otro_intento_ya_dejo_constancia_se_continua(self):
        self.w.row["borrado_estado"] = DELETE_STATE_TABLE_DELETED
        del self.w.tables[REF]

        self.approve()

        self.assertIsNone(self.w.row)
        self.assertNotIn("delete_table", self.w.calls)


# ---------------------------------------------------------------------------
# 4) Propiedad (A-06) en cada intento
# ---------------------------------------------------------------------------
class Ownership(Base):
    def test_tabla_de_otro_catalogo_aborta_sin_tocar_nada(self):
        self.w.tables[REF] = Table({"managed_by": "catalog-manager", "catalogo_id": OTHER})

        with self.assertRaises(UnmanagedTableError):
            self.approve()

        self.assertEqual(self.writes(), [])
        self.assertIn(REF, self.w.tables)
        self.assertIsNotNone(self.w.row)
        self.assertEqual(len(self.w.campos), 2)

    def test_tabla_sin_etiquetas_aborta(self):
        self.w.tables[REF] = Table({})

        with self.assertRaises(UnmanagedTableError):
            self.approve()

        self.assertEqual(self.writes(), [])

    def test_etiqueta_managed_by_incorrecta_aborta(self):
        self.w.tables[REF] = Table({"managed_by": "otro-sistema", "catalogo_id": CAT})

        with self.assertRaises(UnmanagedTableError):
            self.approve()

    def test_tabla_reemplazada_despues_de_un_fallo_no_se_borra(self):
        self.w.fail["delete_children"] = 1

        with self.assertRaises(RuntimeError):
            self.approve()                                                   # tabla borrada, constancia TABLE_DELETED

        self.w.tables[REF] = Table({"managed_by": "bi", "catalogo_id": OTHER})    # alguien crea otra con el mismo nombre

        self.approve()                                                       # termina la metadata...

        self.assertIn(REF, self.w.tables)                                    # ...y la tabla nueva NO se toca
        self.assertEqual(self.w.calls.count("delete_table"), 1)

    def test_tabla_reemplazada_sin_constancia_previa_aborta(self):
        self.w.row["borrado_estado"] = DELETE_STATE_DELETING                 # intento anterior sin llegar a la fase fisica
        self.w.tables[REF] = Table({"managed_by": "bi"})

        with self.assertRaises(UnmanagedTableError):
            self.approve()

        self.assertIn(REF, self.w.tables)
        self.assertNotIn("delete_table", self.w.calls)

    def test_tabla_reemplazada_entre_la_verificacion_y_el_borrado_aborta(self):
        original = self.w.get_table
        seen = []

        def get_table(ref):
            table = original(ref)
            seen.append(1)

            if len(seen) == 1:                                               # tras la primera verificacion la reemplazan
                self.w.tables[REF] = Table({"managed_by": "bi"})

            return table

        self.w.get_table = get_table

        with self.assertRaises(UnmanagedTableError):
            self.approve()

        self.assertNotIn("delete_table", self.w.calls)

    def test_se_vuelve_a_verificar_en_cada_intento(self):
        self.w.fail["delete_table"] = 1

        with self.assertRaises(RuntimeError):
            self.approve()

        self.w.tables[REF].labels = {}                                       # entre intentos pierde la propiedad

        with self.assertRaises(UnmanagedTableError):
            self.approve()

        self.assertIn(REF, self.w.tables)


# ---------------------------------------------------------------------------
# 5) Resolucion en el servidor, solicitud, rechazo, estado
# ---------------------------------------------------------------------------
class ServerSide(Base):
    def test_el_cuerpo_no_decide_que_se_borra(self):
        self.w.tables["otro.proyecto.tabla"] = Table(GOOD)

        routes.approve_catalog_deletion(
            catalog_id=CAT,
            data={"delete_physical_table": True, "proyecto_bigquery": "otro", "dataset_bigquery": "proyecto", "tabla_bigquery": "tabla",
                  "organization_id": "orgB", "organizacion_id": "orgB", "role": "SUPER_ADMIN"},
            current_user=SUPER)

        self.assertIn("otro.proyecto.tabla", self.w.tables)                  # la tabla del cuerpo sigue intacta
        self.assertNotIn(REF, self.w.tables)                                 # solo la que resuelve el servidor

    def test_solo_true_booleano_borra_la_tabla(self):
        for value in ("true", 1, "yes", None, [True]):
            with self.subTest(value=value):
                self.setUp()
                routes.approve_catalog_deletion(catalog_id=CAT, data={"delete_physical_table": value}, current_user=SUPER)

                self.assertIn(REF, self.w.tables)
                self.assertNotIn("delete_table", self.w.calls)

    def test_un_catalogo_activo_no_se_elimina(self):
        self.w.row["activo"] = True

        with self.assertRaises(HTTPException) as ctx:
            self.approve()

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(self.w.calls, [])

    def test_sin_solicitud_pendiente_no_se_hace_nada(self):
        self.w.row["borrado_solicitado"] = False

        with self.assertRaises(HTTPException) as ctx:
            self.approve()

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(self.w.calls, [])

    def test_solicitar_no_destruye_nada(self):
        self.w.row["borrado_solicitado"] = False
        catalog_service.request_permanent_deletion(CAT, "root@example.invalid")

        self.assertEqual(self.w.calls, ["request"])
        self.assertIn(REF, self.w.tables)
        self.assertIsNotNone(self.w.row)
        self.assertEqual(len(self.w.campos), 2)

    def test_rechazar_no_toca_bigquery_ni_la_metadata(self):
        catalog_service.reject_permanent_deletion(CAT)

        self.assertEqual(self.w.calls, ["reject"])
        self.assertIn(REF, self.w.tables)
        self.assertEqual(len(self.w.campos), 2)
        self.assertIsNotNone(self.w.row)
        self.assertFalse(self.w.row["borrado_solicitado"])

    def test_no_se_puede_rechazar_ni_reactivar_una_eliminacion_en_curso(self):
        for state in (DELETE_STATE_DELETING, DELETE_STATE_TABLE_DELETED):
            with self.subTest(state=state):
                self.w.row["borrado_estado"] = state

                with self.assertRaises(DeleteInProgressError):
                    catalog_service.reject_permanent_deletion(CAT)

                with self.assertRaises(DeleteInProgressError):
                    catalog_service.reactivate_catalog(CAT)

        self.assertNotIn("reject", self.w.calls)
        self.assertNotIn("reactivate", self.w.calls)

    def test_reactivar_sin_eliminacion_en_curso_sigue_funcionando(self):
        catalog_service.reactivate_catalog(CAT)

        self.assertIn("reactivate", self.w.calls)

    def test_el_flujo_no_toca_ftp_ni_respaldos(self):
        sources = inspect.getsource(mod.CatalogService.approve_permanent_deletion) + inspect.getsource(routes.approve_catalog_deletion)

        for forbidden in ("ftp", "snapshot", "backup", "delete_image", "rmd", "rmtree"):
            self.assertNotIn(forbidden, sources.lower(), forbidden)


# ---------------------------------------------------------------------------
# 5b) Reactivar limpia la solicitud de borrado pendiente (antes quedaba `activo = TRUE` con `borrado_solicitado = TRUE`)
# ---------------------------------------------------------------------------
class ReactivationClearsRequest(Base):
    def test_reactivar_limpia_la_solicitud_pendiente(self):
        self.assertTrue(self.w.row["borrado_solicitado"])

        catalog_service.reactivate_catalog(CAT)

        self.assertTrue(self.w.row["activo"])
        self.assertFalse(self.w.row["borrado_solicitado"])
        self.assertIsNone(self.w.row["borrado_solicitado_por"])
        self.assertIsNone(self.w.row["borrado_estado"])

    def test_la_limpieza_es_atomica_una_sola_sentencia(self):
        catalog_service.reactivate_catalog(CAT)

        self.assertEqual(self.writes(), ["reactivate"])

    def test_usa_la_misma_convencion_que_rechazar(self):
        # El UPDATE de reactivar vive ahora en el script de identidad (misma sentencia, dentro de la transaccion de unicidad).
        reactivate = " ".join((inspect.getsource(mod.CatalogService.reactivate_catalog) + inspect.getsource(catalog_identity.reactivation_script)).split())
        reject = " ".join(inspect.getsource(mod.CatalogService.reject_permanent_deletion).split())

        for assignment in ("borrado_solicitado = FALSE", "borrado_solicitado_por = NULL"):
            self.assertIn(assignment, reactivate)
            self.assertIn(assignment, reject)

    def test_un_catalogo_reactivado_no_aparece_en_las_solicitudes(self):
        self.assertEqual(len(catalog_service.list_deletion_requests()), 1)          # antes de reactivar, si

        catalog_service.reactivate_catalog(CAT)

        self.assertEqual(catalog_service.list_deletion_requests(), [])

    def test_sin_solicitud_fantasma_al_desactivar_de_nuevo(self):
        self.w.row.update(activo=True, borrado_solicitado=False, borrado_solicitado_por=None)

        catalog_service.deactivate_catalog(CAT)
        catalog_service.request_permanent_deletion(CAT, "root@example.invalid")
        self.assertEqual(len(catalog_service.list_deletion_requests()), 1)

        catalog_service.reactivate_catalog(CAT)
        catalog_service.deactivate_catalog(CAT)

        self.assertFalse(self.w.row["borrado_solicitado"])
        self.assertIsNone(self.w.row["borrado_solicitado_por"])
        self.assertEqual(catalog_service.list_deletion_requests(), [], "sin una nueva solicitud explicita no hay solicitud")

        catalog_service.request_permanent_deletion(CAT, "root@example.invalid")                # una solicitud nueva y explicita si cuenta

        self.assertEqual(len(catalog_service.list_deletion_requests()), 1)

    def test_una_eliminacion_en_curso_sigue_bloqueando_y_no_toca_nada(self):
        for state in (DELETE_STATE_DELETING, DELETE_STATE_TABLE_DELETED):
            with self.subTest(state=state):
                self.w.row.update(activo=False, borrado_solicitado=True, borrado_solicitado_por="user@example.com", borrado_estado=state)
                before = dict(self.w.row)

                with self.assertRaises(DeleteInProgressError) as caught:
                    catalog_service.reactivate_catalog(CAT)

                self.assertEqual(caught.exception.status_code, 409)
                self.assertEqual(self.w.row, before, "metadata sin cambios")

        self.assertNotIn("reactivate", self.w.calls)

    def test_reactivacion_normal_de_un_catalogo_sin_solicitud(self):
        for flag in (False, None):
            with self.subTest(borrado_solicitado=flag):
                self.w.row.update(activo=False, borrado_solicitado=flag, borrado_solicitado_por=None, borrado_estado=None)

                result = catalog_service.reactivate_catalog(CAT)

                self.assertEqual(result["status"], "ok")
                self.assertTrue(self.w.row["activo"])
                self.assertFalse(self.w.row["borrado_solicitado"])
                self.assertIsNone(self.w.row["borrado_solicitado_por"])

    def test_reactivar_un_catalogo_ya_activo_sigue_siendo_404(self):
        self.w.row["activo"] = True

        with self.assertRaises(HTTPException) as caught:
            catalog_service.reactivate_catalog(CAT)

        self.assertEqual(caught.exception.status_code, 404)

    def test_la_ruta_audita_solo_la_reactivacion_sin_un_segundo_evento(self):
        source = inspect.getsource(routes.reactivate_catalog)

        self.assertEqual(source.count("audit_service.event("), 1)
        self.assertIn("REACTIVATE_CATALOG", source)
        self.assertNotIn("REJECT_DELETE_CATALOG", source)

    def test_rechazar_sigue_limpiando_la_solicitud_de_un_catalogo_activo(self):
        # Es la via normal para limpiar el residuo historico de un catalogo ya reactivado (el SUPER_ADMIN la usa por API).
        self.w.row.update(activo=True, borrado_solicitado=True, borrado_solicitado_por="user@example.com")

        catalog_service.reject_permanent_deletion(CAT)

        self.assertTrue(self.w.row["activo"])
        self.assertFalse(self.w.row["borrado_solicitado"])
        self.assertIsNone(self.w.row["borrado_solicitado_por"])


# ---------------------------------------------------------------------------
# 5c) Identidad del solicitante: se persiste el `usuario_id` (la identidad de la auditoria) y la UI recibe el email resuelto bajo la MISMA clave
# ---------------------------------------------------------------------------
REQUESTER = {"usuario_id": "uuid-123", "email": "persona@empresa.com", "is_super_admin": False, "roles": []}


class RequesterIdentity(Base):
    def setUp(self):
        super().setUp()
        self.events = []
        self.w.row.update(activo=False, borrado_solicitado=False, borrado_solicitado_por=None)
        self.w.users = {"uuid-123": "persona@empresa.com"}

        for patcher in (
            mock.patch.object(routes, "authorize_catalog", lambda user, cid, permission, **kw: mock.Mock(organization_id="orgA")),
            mock.patch.object(routes.audit_service, "event", lambda actor, action, **kw: self.events.append((actor, getattr(action, "value", action)))),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    # --- escritura ---------------------------------------------------------------------------
    def test_la_ruta_pasa_el_usuario_id_y_no_el_email(self):
        with mock.patch.object(catalog_service, "request_permanent_deletion", wraps=catalog_service.request_permanent_deletion) as spy:
            routes.request_catalog_deletion(catalog_id=CAT, current_user=REQUESTER)

        self.assertEqual(spy.call_args.args, (CAT, "uuid-123"))
        self.assertNotIn("persona@empresa.com", spy.call_args.args)

    def test_se_persiste_el_uuid_y_no_el_email(self):
        routes.request_catalog_deletion(catalog_id=CAT, current_user=REQUESTER)

        self.assertEqual(self.w.row["borrado_solicitado_por"], "uuid-123")
        self.assertTrue(self.w.row["borrado_solicitado"])
        self.assertIn("borrado_solicitado_por = @actor_id", self.w.requests[0])
        self.assertNotIn("email", self.w.requests[0].lower())

    def test_la_fila_y_la_auditoria_identifican_al_mismo_usuario(self):
        routes.request_catalog_deletion(catalog_id=CAT, current_user=REQUESTER)

        actor, action = self.events[0]

        self.assertEqual(action, "REQUEST_DELETE_CATALOG")
        self.assertEqual(actor["usuario_id"], self.w.row["borrado_solicitado_por"])

    def test_el_estado_de_eliminacion_no_cambia_al_solicitar(self):
        routes.request_catalog_deletion(catalog_id=CAT, current_user=REQUESTER)

        self.assertFalse(self.w.row["activo"])
        self.assertIsNone(self.w.row["borrado_estado"])

    def test_un_actor_vacio_no_se_persiste(self):
        for bad in (None, "", "  "):
            with self.assertRaises(ValueError):
                catalog_service.request_permanent_deletion(CAT, bad)

        self.assertEqual(self.w.requests, [])

    # --- lectura: UUID -> email para la UI ---------------------------------------------------
    def listed(self):
        return catalog_service.list_deletion_requests()[0]

    def test_listado_de_solicitudes_resuelve_el_uuid_a_email(self):
        self.w.row.update(borrado_solicitado=True, borrado_solicitado_por="uuid-123")

        self.assertEqual(self.listed()["borrado_solicitado_por"], "persona@empresa.com")

    def test_usuario_no_encontrado_muestra_el_valor_almacenado(self):
        self.w.row.update(borrado_solicitado=True, borrado_solicitado_por="uuid-missing")

        self.assertEqual(self.listed()["borrado_solicitado_por"], "uuid-missing")

    def test_un_email_historico_se_muestra_sin_alterarlo(self):
        self.w.row.update(borrado_solicitado=True, borrado_solicitado_por="old@empresa.com")

        self.assertEqual(self.listed()["borrado_solicitado_por"], "old@empresa.com")

    def test_el_listado_de_catalogos_inactivos_resuelve_igual(self):
        for stored, shown in (("uuid-123", "persona@empresa.com"), ("uuid-missing", "uuid-missing"), ("old@empresa.com", "old@empresa.com")):
            with self.subTest(stored=stored):
                metadata_cache.clear()
                self.w.row.update(borrado_solicitado=True, borrado_solicitado_por=stored)

                self.assertEqual(catalog_service.get_catalogs("orgA", activo=False)[0]["borrado_solicitado_por"], shown)

    def test_el_contrato_del_frontend_no_cambia(self):
        self.w.row.update(borrado_solicitado=True, borrado_solicitado_por="uuid-123")
        keys = set(self.listed())

        self.assertIn("borrado_solicitado_por", keys)
        self.assertEqual(keys, set(self.w.row), "mismas claves que la fila: no se agregan claves nuevas, la UI recibe la misma propiedad ya resuelta")
        self.assertFalse({key for key in keys if "email" in key or "solicitante" in key})

    def test_el_sql_de_lectura_resuelve_con_join_y_coalesce_en_las_dos_rutas(self):
        for source in (inspect.getsource(mod.CatalogService.get_catalogs), inspect.getsource(mod.CatalogService.list_deletion_requests)):
            self.assertIn("_requester_sql(", source)

        join, expression = mod.CatalogService._requester_sql("p.d")

        self.assertEqual(join, "LEFT JOIN `p.d.usuarios` u ON u.usuario_id = c.borrado_solicitado_por")
        self.assertEqual(expression, "COALESCE(u.email, c.borrado_solicitado_por)")

    # --- el resto de A-28 no cambia ----------------------------------------------------------
    def test_rechazar_limpia_el_solicitante(self):
        self.w.row.update(borrado_solicitado=True, borrado_solicitado_por="uuid-123")

        catalog_service.reject_permanent_deletion(CAT)

        self.assertFalse(self.w.row["borrado_solicitado"])
        self.assertIsNone(self.w.row["borrado_solicitado_por"])
        self.assertIsNone(self.w.row["borrado_estado"])

    def test_reactivar_limpia_el_solicitante(self):
        self.w.row.update(borrado_solicitado=True, borrado_solicitado_por="uuid-123")

        catalog_service.reactivate_catalog(CAT)

        self.assertTrue(self.w.row["activo"])
        self.assertFalse(self.w.row["borrado_solicitado"])
        self.assertIsNone(self.w.row["borrado_solicitado_por"])

    def test_aprobar_funciona_con_un_uuid_como_solicitante(self):
        self.w.row.update(borrado_solicitado=True, borrado_solicitado_por="uuid-123")

        result = catalog_service.approve_permanent_deletion(CAT, True)

        self.assertTrue(result["table_dropped"])
        self.assertIsNone(self.w.row)

    def test_el_solicitante_no_participa_en_la_autorizacion_por_rol(self):
        # La autorizacion (rol) no depende de quien solicito. El unico uso del solicitante es el control cuatro ojos del servicio (apagado por defecto) y el rechazo
        # solo lo pone en NULL: ni la ruta de rechazo, ni la de aprobacion, ni `require_super_admin` lo leen.
        for function in (routes.approve_catalog_deletion, routes.reject_catalog_deletion, require_super_admin):
            self.assertNotIn("borrado_solicitado_por", inspect.getsource(function), function.__name__)

        self.assertNotIn("borrado_solicitado_por", inspect.getsource(mod.CatalogService.reject_permanent_deletion).replace("borrado_solicitado_por = NULL", ""))


# ---------------------------------------------------------------------------
# 5d) Cuatro ojos (FOUR_EYES_DELETE_APPROVAL_ENABLED, apagado por defecto) e inmutabilidad del solicitante
# ---------------------------------------------------------------------------
USER_A = {"usuario_id": "uuid-A", "email": "a@empresa.com", "is_super_admin": True, "roles": []}
USER_B = {"usuario_id": "uuid-B", "email": "b@empresa.com", "is_super_admin": True, "roles": []}
GOOD_ROW = {"catalogo_id": CAT, "organizacion_id": "orgA", "nombre": "Cat", "proyecto_bigquery": "p", "dataset_bigquery": "d",
            "tabla_bigquery": "t", "activo": False, "borrado_solicitado": True, "borrado_solicitado_por": "uuid-A", "borrado_estado": None}


class FourEyes(Base):
    def setUp(self):
        super().setUp()
        self.w.row.update(activo=False, borrado_solicitado=True, borrado_solicitado_por="uuid-A", borrado_estado=None)

        for patcher in (
            mock.patch.object(routes, "authorize_catalog", lambda user, cid, permission, **kw: mock.Mock(organization_id="orgA")),
            mock.patch.object(mod.settings, "four_eyes_delete_approval_enabled", True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def flag(self, value):
        patcher = mock.patch.object(mod.settings, "four_eyes_delete_approval_enabled", value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def approve_as(self, user, **body):
        return routes.approve_catalog_deletion(catalog_id=CAT, data={"delete_physical_table": True, **body}, current_user=user)

    def assert_untouched(self, before):
        self.assertEqual(self.w.row, before, "metadata sin cambios")
        self.assertIn(REF, self.w.tables, "la tabla fisica sigue ahi")
        self.assertEqual(self.writes(), [], "ninguna mutacion")

    # --- bandera ---
    def test_la_bandera_esta_apagada_por_defecto(self):
        self.assertIs(mod.settings.__class__.model_fields["four_eyes_delete_approval_enabled"].default, False)

    def test_bandera_apagada_la_autoaprobacion_sigue_permitida(self):
        self.flag(False)

        result = self.approve_as(USER_A)

        self.assertEqual(result["status"], "ok")
        self.assertIsNone(self.w.row)

    # --- bloqueo ---
    def test_bandera_encendida_bloquea_la_autoaprobacion_por_uuid(self):
        before = dict(self.w.row)

        with self.assertRaises(HTTPException) as caught:
            self.approve_as(USER_A)

        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "self_approval_not_allowed")
        self.assert_untouched(before)

    def test_el_intento_bloqueado_queda_auditado_como_rechazo_y_sin_delete_failed(self):
        with self.assertRaises(HTTPException):
            self.approve_as(USER_A)

        self.assertEqual([a["accion"] for a in self.audit], ["APPROVE_DELETE_CATALOG"])

        event = self.audit[0]

        self.assertEqual(event["outcome"], routes.Outcome.REJECTED)
        self.assertEqual(event["status_code"], 409)
        self.assertEqual(event["metadata"], {"reason": "self_approval_not_allowed"})
        self.assertEqual(event["catalog_id"], CAT)
        self.assertEqual(event["actor"]["usuario_id"], "uuid-A")

    def test_aprobador_distinto_continua(self):
        result = self.approve_as(USER_B)

        self.assertEqual(result["status"], "ok")
        self.assertIsNone(self.w.row)
        self.assertEqual([a["accion"] for a in self.audit], ["DELETE_CATALOG_STARTED", "DELETE_CATALOG_TABLE_DELETED", "APPROVE_DELETE_CATALOG"])

    def test_el_aprobador_sale_de_la_sesion_y_no_del_cuerpo(self):
        before = dict(self.w.row)

        with self.assertRaises(HTTPException):
            self.approve_as(USER_A, usuario_id="uuid-B", approver_usuario_id="uuid-B", email="b@empresa.com")

        self.assert_untouched(before)

    # --- compatibilidad historica ---
    def test_solicitante_historico_con_email_se_bloquea_sin_distinguir_mayusculas(self):
        for stored in ("a@empresa.com", "A@Empresa.COM", "  a@empresa.com "):
            with self.subTest(stored=stored):
                self.w.row.update(borrado_solicitado_por=stored)
                before = dict(self.w.row)

                with self.assertRaises(HTTPException) as caught:
                    self.approve_as({**USER_A, "usuario_id": "uuid-other"})

                self.assertEqual(caught.exception.code, "self_approval_not_allowed")
                self.assert_untouched(before)

    def test_solicitante_historico_con_otro_email_permite_aprobar(self):
        self.w.row.update(borrado_solicitado_por="old@empresa.com")

        self.assertEqual(self.approve_as(USER_B)["status"], "ok")

    def test_solicitante_desconocido_no_bloquea(self):
        for stored in ("legacy-value", "", None):
            with self.subTest(stored=stored):
                self.w.row = {**GOOD_ROW, "borrado_solicitado_por": stored}
                self.w.tables[REF] = Table(GOOD)

                self.assertEqual(self.approve_as(USER_B)["status"], "ok")

    def test_sin_identidad_del_aprobador_falla_cerrado(self):
        before = dict(self.w.row)

        for bad in (None, "", " "):
            with self.assertRaises(ValueError):
                catalog_service.approve_permanent_deletion(CAT, True, approver_usuario_id=bad)

        self.assert_untouched(before)

    def test_la_comparacion_no_usa_joins_ni_consultas_adicionales(self):
        source = inspect.getsource(mod.CatalogService._is_self_approval)

        self.assertNotIn("JOIN", source)
        self.assertNotIn("query", source)

    def test_el_guard_corre_en_la_validacion_antes_de_cualquier_cambio(self):
        trace = []

        with self.assertRaises(HTTPException):
            catalog_service.approve_permanent_deletion(CAT, True, trace=trace, approver_usuario_id="uuid-A")

        self.assertEqual(trace, ["resolver_catalogo", "validar_solicitud"])

    def test_no_altera_una_eliminacion_en_curso_de_otro_aprobador(self):
        self.w.row.update(borrado_estado=DELETE_STATE_TABLE_DELETED)
        del self.w.tables[REF]

        self.assertEqual(self.approve_as(USER_B)["status"], "ok")

    # --- rechazar y reactivar no cambian ---
    def test_el_solicitante_puede_rechazar_su_propia_solicitud(self):
        routes.reject_catalog_deletion(catalog_id=CAT, current_user=USER_A)

        self.assertFalse(self.w.row["borrado_solicitado"])
        self.assertIsNone(self.w.row["borrado_solicitado_por"])
        self.assertEqual([a["accion"] for a in self.audit], ["REJECT_DELETE_CATALOG"])

    def test_reactivar_no_se_ve_afectado_y_sigue_limpiando_la_solicitud(self):
        result = catalog_service.reactivate_catalog(CAT)

        self.assertEqual(result["status"], "ok")
        self.assertTrue(self.w.row["activo"])
        self.assertFalse(self.w.row["borrado_solicitado"])
        self.assertIsNone(self.w.row["borrado_solicitado_por"])

    def test_el_cuatro_ojos_solo_vive_en_aprobar(self):
        for function in (mod.CatalogService.reject_permanent_deletion, mod.CatalogService.reactivate_catalog, mod.CatalogService.request_permanent_deletion):
            self.assertNotIn("four_eyes", inspect.getsource(function), function.__name__)

    # --- inmutabilidad del solicitante ---
    def test_otro_usuario_no_reemplaza_al_solicitante_de_una_solicitud_pendiente(self):
        before = dict(self.w.row)

        with self.assertRaises(HTTPException) as caught:
            routes.request_catalog_deletion(catalog_id=CAT, current_user=USER_B)

        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "deletion_request_already_pending")
        self.assertEqual(self.w.row, before)
        self.assertEqual(self.w.row["borrado_solicitado_por"], "uuid-A")
        self.assertNotIn("request", self.w.calls)

    def test_el_mismo_usuario_tampoco_re_solicita_ni_hay_update(self):
        before = dict(self.w.row)

        with self.assertRaises(HTTPException) as caught:
            routes.request_catalog_deletion(catalog_id=CAT, current_user=USER_A)

        self.assertEqual(caught.exception.code, "deletion_request_already_pending")
        self.assertEqual(self.w.row, before)
        self.assertEqual(self.w.requests, [])

    def test_la_inmutabilidad_no_depende_de_la_bandera(self):
        self.flag(False)

        with self.assertRaises(HTTPException) as caught:
            routes.request_catalog_deletion(catalog_id=CAT, current_user=USER_B)

        self.assertEqual(caught.exception.code, "deletion_request_already_pending")
        self.assertEqual(self.w.row["borrado_solicitado_por"], "uuid-A")

    def test_una_eliminacion_en_curso_conserva_estado_y_solicitante(self):
        self.w.row.update(borrado_estado=DELETE_STATE_DELETING)
        before = dict(self.w.row)

        with self.assertRaises(HTTPException):
            routes.request_catalog_deletion(catalog_id=CAT, current_user=USER_B)

        self.assertEqual(self.w.row, before)

    def test_la_re_solicitud_rechazada_queda_auditada(self):
        with self.assertRaises(HTTPException):
            routes.request_catalog_deletion(catalog_id=CAT, current_user=USER_B)

        self.assertEqual([a["accion"] for a in self.audit], ["REQUEST_DELETE_CATALOG"])

        event = self.audit[0]

        self.assertEqual(event["outcome"], routes.Outcome.REJECTED)
        self.assertEqual(event["status_code"], 409)
        self.assertEqual(event["metadata"], {"reason": "deletion_request_already_pending"})
        self.assertEqual(event["organization_id"], "orgA")

    def test_rechazar_y_solicitar_de_nuevo_cambia_el_solicitante(self):
        routes.reject_catalog_deletion(catalog_id=CAT, current_user=USER_A)

        self.assertIsNone(self.w.row["borrado_solicitado_por"])

        routes.request_catalog_deletion(catalog_id=CAT, current_user=USER_B)

        self.assertTrue(self.w.row["borrado_solicitado"])
        self.assertEqual(self.w.row["borrado_solicitado_por"], "uuid-B")

    def test_secuencia_completa_el_bypass_por_re_solicitud_queda_cerrado(self):
        # A solicita, B intenta re-solicitar (409), A intenta aprobar (409): el solicitante sigue siendo A.
        with self.assertRaises(HTTPException):
            routes.request_catalog_deletion(catalog_id=CAT, current_user=USER_B)

        with self.assertRaises(HTTPException) as caught:
            self.approve_as(USER_A)

        self.assertEqual(caught.exception.code, "self_approval_not_allowed")
        self.assertIn(REF, self.w.tables)

    def test_solicitar_un_catalogo_activo_sigue_siendo_400(self):
        self.w.row.update(activo=True, borrado_solicitado=False, borrado_solicitado_por=None)

        with self.assertRaises(HTTPException) as caught:
            routes.request_catalog_deletion(catalog_id=CAT, current_user=USER_A)

        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual([a["accion"] for a in self.audit], [])

    def test_la_solicitud_se_sigue_escribiendo_con_el_predicado_atomico(self):
        source = " ".join(inspect.getsource(mod.CatalogService.request_permanent_deletion).split())

        self.assertIn("AND activo = FALSE AND borrado_solicitado IS NOT TRUE", source)


# ---------------------------------------------------------------------------
# 6) Auditoria, autorizacion y errores
# ---------------------------------------------------------------------------
class AuditAndAuthorization(Base):
    def test_eventos_de_una_eliminacion_exitosa(self):
        routes.approve_catalog_deletion(catalog_id=CAT, data={"delete_physical_table": True}, current_user=SUPER)

        self.assertEqual([a["accion"] for a in self.audit],
                         ["DELETE_CATALOG_STARTED", "DELETE_CATALOG_TABLE_DELETED", "APPROVE_DELETE_CATALOG"])

        for event in self.audit:
            self.assertEqual(event["actor"]["usuario_id"], "u-super")        # actor del servidor
            self.assertEqual(event["catalog_id"], CAT)

    def test_un_fallo_inesperado_queda_auditado_con_la_fase_y_sin_detalles(self):
        self.w.fail["delete_children"] = 1

        with self.assertRaises(RuntimeError):
            routes.approve_catalog_deletion(catalog_id=CAT, data={"delete_physical_table": True}, current_user=SUPER)

        failed = [a for a in self.audit if a["accion"] == "DELETE_CATALOG_FAILED"]

        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["metadata"], {"phase": "eliminar_campos"})
        self.assertEqual(failed[0]["status_code"], 500)
        self.assertNotIn("APPROVE_DELETE_CATALOG", [a["accion"] for a in self.audit])
        self.assertNotIn("secreto", str(failed))

    def test_tabla_ausente_sin_constancia_queda_auditada_como_rechazo(self):
        del self.w.tables[REF]

        with self.assertRaises(TableMissingError):
            routes.approve_catalog_deletion(catalog_id=CAT, data={"delete_physical_table": True}, current_user=SUPER)

        failed = [a for a in self.audit if a["accion"] == "DELETE_CATALOG_FAILED"]

        self.assertEqual((failed[0]["status_code"], failed[0]["metadata"]), (409, {"phase": "validar_propiedad"}))

    def test_propiedad_incorrecta_se_audita_como_antes(self):
        self.w.tables[REF] = Table({})

        with self.assertRaises(UnmanagedTableError):
            routes.approve_catalog_deletion(catalog_id=CAT, data={"delete_physical_table": True}, current_user=SUPER)

        self.assertEqual([a["accion"] for a in self.audit], ["DROP_TABLE_REJECTED_UNMANAGED"])

    def test_el_reintento_conserva_el_request_id_y_el_actor(self):
        self.w.fail["delete_children"] = 1

        with self.assertRaises(RuntimeError):
            routes.approve_catalog_deletion(catalog_id=CAT, data={"delete_physical_table": True}, current_user=SUPER)

        routes.approve_catalog_deletion(catalog_id=CAT, data={"delete_physical_table": True}, current_user=SUPER)

        self.assertEqual(self.audit[-1]["accion"], "APPROVE_DELETE_CATALOG")
        self.assertEqual({a["actor"]["usuario_id"] for a in self.audit}, {"u-super"})      # request_id lo agrega audit_service

    def test_aprobar_y_rechazar_son_solo_super_admin_y_solicitar_exige_manage_catalog(self):
        by_key = {(m, r.path): r for r in routes.router.routes for m in getattr(r, "methods", ())}

        for key in (("POST", "/catalogs/{catalog_id}/approve-deletion"), ("DELETE", "/catalogs/{catalog_id}/deletion-request")):
            deps = [d.call for d in by_key[key].dependant.dependencies]

            self.assertIn(require_super_admin, deps, key)

        source = inspect.getsource(routes.request_catalog_deletion)

        self.assertIn("Permission.MANAGE_CATALOG", source)
        self.assertNotIn('data.get("role"', inspect.getsource(routes.approve_catalog_deletion))


# ---------------------------------------------------------------------------
# 7) Aislamiento DEV / PROD (A-21) en el borrado fisico
# ---------------------------------------------------------------------------
class EnvironmentGuard(unittest.TestCase):
    def test_el_cliente_gobernado_valida_el_entorno_antes_de_borrar(self):
        from app import environments as env
        from app.config import Settings

        dev = Settings(_env_file=None, environment="development", catalog_manager_dataset="catalog_manager_dev",
                       ftp_host="localhost", ftp_user="u", ftp_password="p")
        prod = Settings(_env_file=None, environment="production", catalog_manager_dataset="catalog_manager", ftp_host="ftp.example.com",
                        ftp_user="u", ftp_password="p", cors_origins="https://catalogos.example.com")

        class Inner:
            def __init__(self):
                self.deleted = []

            def delete_table(self, ref, **kwargs):
                self.deleted.append(ref)

        for settings, ref, allowed in ((dev, "base-maestra-huerpel.raw_catalogos.x", False), (dev, "base-maestra-gn.catalog_manager.usuarios", False),
                                       (dev, "base-maestra-gn.raw_catalogos_dev.demo", True),
                                       (prod, "base-maestra-gn.raw_catalogos_dev.demo", False), (prod, "base-maestra-mena.raw_catalogos.x", True),
                                       (prod, "proyecto-nuevo.raw_catalogos.x", True),
                                       (prod, "proyecto-nuevo.catalog_manager.x", False)):
            inner = Inner()
            client = GovernedClient(inner, settings.catalog_manager_dataset, ref_guard=lambda r, s=settings: env.check_table_ref(s, r))

            with self.subTest(env=settings.environment.value, ref=ref):
                if allowed:
                    client.delete_table(ref, not_found_ok=False)
                    self.assertEqual(inner.deleted, [ref])
                else:
                    with self.assertRaises(env.EnvironmentViolation):
                        client.delete_table(ref)

                    self.assertEqual(inner.deleted, [], "no salio ningun borrado")

    def test_en_test_un_cliente_real_de_bigquery_no_puede_borrar(self):
        from google.cloud.bigquery import client as bigquery_client
        from app import environments as env

        with self.assertRaises(env.RealResourceInTest):
            bigquery_client.Client.delete_table(object(), "p.d.t")


# ---------------------------------------------------------------------------
# 8) Migracion del esquema
# ---------------------------------------------------------------------------
class Migration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scripts = ROOT / "scripts"

        if str(scripts) not in sys.path:
            sys.path.insert(0, str(scripts))

        spec = importlib.util.spec_from_file_location("migrate_catalog_delete_state", scripts / "migrate_catalog_delete_state.py")
        cls.mig = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mig)

    def test_agrega_la_columna_solo_si_falta_y_es_idempotente(self):
        statements = self.mig.plan({"catalogo_id": "STRING"})

        self.assertEqual(len(statements), 1)
        self.assertIn("ADD COLUMN IF NOT EXISTS borrado_estado STRING", statements[0])
        self.assertNotRegex(statements[0].upper(), r"DROP|DELETE|REPLACE|UPDATE")
        self.assertEqual(self.mig.plan({"borrado_estado": "STRING"}), [])

    def test_un_tipo_distinto_detiene_la_migracion(self):
        with self.assertRaises(SystemExit):
            self.mig.plan({"borrado_estado": "INT64"})

    def test_escribir_exige_environment_production_y_bdccenter(self):
        source = (ROOT / "scripts" / "migrate_catalog_delete_state.py").read_text(encoding="utf-8")

        self.assertIn("require_environment", source)
        self.assertEqual(self.mig.ACCOUNT, "bdccenter@grupogranauto.mx")
        self.assertEqual(self.mig.PROJECT, "base-maestra-gn")


# ---------------------------------------------------------------------------
# 8) Seguridad de la eliminacion de extremo a extremo (pendiente / rechazada / reactivada), auditoria real y carreras
# ---------------------------------------------------------------------------
class Forbidden:
    """Doble que falla ante CUALQUIER acceso: demuestra que un flujo no toca imagenes, FTP ni hosting."""

    def __init__(self, name):
        self._name = name

    def __getattr__(self, attr):
        if attr.startswith("_"):
            raise AttributeError(attr)

        raise AssertionError(f"acceso prohibido a {self._name}.{attr}")


def forbidden_call(*args, **kwargs):
    raise AssertionError("conexion FTP prohibida en este flujo")


class SafeDeletionEndToEnd(Base):
    DESTRUCTIVE = ("delete_table", "delete_children", "delete_parent", "set_state:DELETING", "set_state:TABLE_DELETED")

    def setUp(self):
        super().setUp()
        self.w.row.update(activo=False, borrado_solicitado=False, borrado_solicitado_por=None, borrado_estado=None)

        ftp_module = importlib.import_module("app.services.ftp_service")

        for patcher in (
            mock.patch.object(routes, "authorize_catalog", lambda user, cid, permission, **kw: mock.Mock(organization_id="orgA")),
            mock.patch.object(routes, "image_cleanup_service", Forbidden("image_cleanup_service")),
            mock.patch.object(routes, "ftp_service", Forbidden("ftp_service")),
            mock.patch.object(mod, "catalog_folder_service", Forbidden("catalog_folder_service")),
            mock.patch.object(ftp_module, "FTP_TLS", forbidden_call),
            mock.patch.object(ftp_module, "FTP", forbidden_call),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def snapshot(self):
        return {
            "tables": {ref: dict(table.labels) for ref, table in self.w.tables.items()},
            "campos": [dict(c) for c in self.w.campos],
            "row": dict(self.w.row) if self.w.row else None,
        }

    def assert_nothing_destroyed(self, before):
        for call in self.DESTRUCTIVE:
            self.assertNotIn(call, self.w.calls, call)

        after = self.snapshot()

        self.assertEqual(after["tables"], before["tables"], "la tabla fisica sigue intacta")
        self.assertEqual(after["campos"], before["campos"], "los campos siguen intactos")
        self.assertIsNotNone(after["row"], "la fila de metadata sigue presente")

    # --- 1) pendiente ---
    def test_solicitud_pendiente_no_borra_nada_de_extremo_a_extremo(self):
        before = self.snapshot()

        routes.request_catalog_deletion(catalog_id=CAT, current_user=USER_A)

        self.assertEqual(self.w.calls, ["request"])
        self.assert_nothing_destroyed(before)
        self.assertTrue(self.w.row["borrado_solicitado"], "la solicitud quedo pendiente")
        self.assertEqual(self.w.row["borrado_solicitado_por"], "uuid-A")
        self.assertIsNone(self.w.row["borrado_estado"], "no hay eliminacion en curso")
        self.assertFalse(self.w.row["activo"])

        changed = {k for k in before["row"] if before["row"][k] != self.w.row[k]}

        self.assertEqual(changed, {"borrado_solicitado", "borrado_solicitado_por"})
        self.assertEqual([a["accion"] for a in self.audit], ["REQUEST_DELETE_CATALOG"])

    # --- 2) rechazada ---
    def test_aprobar_tras_rechazo_no_borra_nada(self):
        routes.request_catalog_deletion(catalog_id=CAT, current_user=USER_A)
        routes.reject_catalog_deletion(catalog_id=CAT, current_user=USER_B)

        before = self.snapshot()
        calls_before = list(self.w.calls)

        with self.assertRaises(HTTPException) as caught:
            routes.approve_catalog_deletion(catalog_id=CAT, data={"delete_physical_table": True}, current_user=USER_B)

        self.assertIn(caught.exception.status_code, (400, 409), f"contrato real observado: {caught.exception.status_code}")
        self.assertEqual(self.w.calls, calls_before, "la aprobacion rechazada no ejecuto ninguna operacion")
        self.assert_nothing_destroyed(before)
        self.assertFalse(self.w.row["borrado_solicitado"])
        self.assertIsNone(self.w.row["borrado_solicitado_por"])

    # --- 3) reactivada ---
    def test_aprobar_tras_reactivar_no_borra_nada(self):
        routes.request_catalog_deletion(catalog_id=CAT, current_user=USER_A)
        routes.reactivate_catalog(catalog_id=CAT, current_user=USER_A)

        before = self.snapshot()
        calls_before = list(self.w.calls)

        with self.assertRaises(HTTPException) as caught:
            routes.approve_catalog_deletion(catalog_id=CAT, data={"delete_physical_table": True}, current_user=USER_B)

        self.assertIn(caught.exception.status_code, (400, 409), f"contrato real observado: {caught.exception.status_code}")
        self.assertEqual(self.w.calls, calls_before)
        self.assert_nothing_destroyed(before)
        self.assertTrue(self.w.row["activo"])
        self.assertFalse(self.w.row["borrado_solicitado"])
        self.assertIsNone(self.w.row["borrado_solicitado_por"])

        # La solicitud antigua no se reutiliza: al desactivar de nuevo sigue sin haber solicitud hasta que alguien pida una nueva.
        catalog_service.deactivate_catalog(CAT)
        calls_before = list(self.w.calls)

        with self.assertRaises(HTTPException) as again:
            routes.approve_catalog_deletion(catalog_id=CAT, data={"delete_physical_table": True}, current_user=USER_B)

        self.assertIn(again.exception.status_code, (400, 409))
        self.assertEqual(self.w.calls, calls_before)
        self.assert_nothing_destroyed(before)

    # --- 4) auditoria real ---
    def test_la_ruta_audita_el_rechazo_y_la_reactivacion_ejecutandolas(self):
        self.w.row.update(borrado_solicitado=True, borrado_solicitado_por="uuid-A")

        routes.reject_catalog_deletion(catalog_id=CAT, current_user=USER_B)

        self.assertEqual([a["accion"] for a in self.audit], ["REJECT_DELETE_CATALOG"])
        self.assertEqual(self.audit[0]["actor"]["usuario_id"], "uuid-B")
        self.assertEqual(self.audit[0]["catalog_id"], CAT)

        self.w.row.update(borrado_solicitado=True, borrado_solicitado_por="uuid-A")

        routes.reactivate_catalog(catalog_id=CAT, current_user=USER_A)

        self.assertEqual([a["accion"] for a in self.audit], ["REJECT_DELETE_CATALOG", "REACTIVATE_CATALOG"])
        self.assertEqual(self.audit[1]["actor"]["usuario_id"], "uuid-A")
        self.assertEqual(self.audit[1]["catalog_id"], CAT)
        self.assertEqual(self.audit[1]["organization_id"], "orgA")
        self.assertEqual(self.audit.count(self.audit[0]), 1)

    # --- 5) carrera: el rechazo ocurre MIENTRAS la aprobacion esta borrando la tabla ---
    def test_rechazar_en_carrera_con_aprobacion_no_deja_estado_parcial(self):
        self.w.row.update(borrado_solicitado=True, borrado_solicitado_por="uuid-A")

        def reject_with_stale_read():
            # El rechazo ya paso su lectura de `_assert_not_deleting` (antes de que la aprobacion marcara DELETING) y ejecuta su UPDATE ahora.
            with mock.patch.object(catalog_service, "_assert_not_deleting", lambda cid: None):
                catalog_service.reject_permanent_deletion(CAT)

        self.w.hooks["delete_table"] = reject_with_stale_read

        try:
            routes.approve_catalog_deletion(catalog_id=CAT, data={"delete_physical_table": True}, current_user=USER_B)
        except Exception:
            pass                                                 # el resultado visible no importa: importa el estado final

        table_gone = REF not in self.w.tables
        row = self.w.row

        partial = table_gone and row is not None and not row["borrado_solicitado"]

        self.assertFalse(
            partial,
            f"ESTADO PARCIAL: tabla borrada={table_gone}, fila presente={row is not None}, solicitud={row and row['borrado_solicitado']}, "
            f"estado={row and row['borrado_estado']}, campos={len(self.w.campos)}",
        )

    def test_rechazar_y_reactivar_no_pisan_una_eliminacion_ya_marcada_deleting(self):
        original = catalog_service._assert_not_deleting

        def after_check(catalog_id):
            original(catalog_id)                                                  # la lectura pasa: aun no hay eliminacion en curso...
            self.w.row["borrado_estado"] = DELETE_STATE_DELETING                  # ...y la aprobacion la marca justo despues

        operations = {"rechazar": catalog_service.reject_permanent_deletion, "reactivar": catalog_service.reactivate_catalog}

        for name, operation in operations.items():
            with self.subTest(operacion=name):
                self.w.row.update(activo=False, borrado_solicitado=True, borrado_solicitado_por="uuid-A", borrado_estado=None)

                with mock.patch.object(catalog_service, "_assert_not_deleting", after_check):
                    with self.assertRaises(DeleteInProgressError) as caught:      # 0 filas afectadas -> se relee -> 409 de eliminacion en curso
                        operation(CAT)

                self.assertEqual(caught.exception.status_code, 409)

                self.assertEqual(self.w.row["borrado_estado"], DELETE_STATE_DELETING)
                self.assertTrue(self.w.row["borrado_solicitado"], "una eliminacion en curso conserva su solicitud")
                self.assertEqual(self.w.row["borrado_solicitado_por"], "uuid-A")
                self.assertFalse(self.w.row["activo"], "una eliminacion en curso no se reactiva")

    def test_una_operacion_bloqueada_por_deleting_en_carrera_no_se_audita_como_exitosa(self):
        original = catalog_service._assert_not_deleting

        def after_check(catalog_id):
            original(catalog_id)
            self.w.row["borrado_estado"] = DELETE_STATE_DELETING

        for route, user, action in ((routes.reject_catalog_deletion, USER_B, "REJECT_DELETE_CATALOG"), (routes.reactivate_catalog, USER_A, "REACTIVATE_CATALOG")):
            with self.subTest(accion=action):
                self.w.row.update(activo=False, borrado_solicitado=True, borrado_solicitado_por="uuid-A", borrado_estado=None)
                self.audit.clear()

                with mock.patch.object(catalog_service, "_assert_not_deleting", after_check):
                    with self.assertRaises(DeleteInProgressError):
                        route(catalog_id=CAT, current_user=user)

                self.assertNotIn(action, [a["accion"] for a in self.audit])

    def test_con_la_solicitud_ausente_o_el_catalogo_activo_se_mantienen_los_404(self):
        self.w.row.update(activo=False, borrado_solicitado=False, borrado_solicitado_por=None, borrado_estado=None)

        with self.assertRaises(HTTPException) as no_request:
            catalog_service.reject_permanent_deletion(CAT)

        self.assertEqual(no_request.exception.status_code, 404)

        self.w.row.update(activo=True)

        with self.assertRaises(HTTPException) as already_active:
            catalog_service.reactivate_catalog(CAT)

        self.assertEqual(already_active.exception.status_code, 404)

    def test_los_update_de_rechazar_y_reactivar_condicionan_el_estado(self):
        for function in (mod.CatalogService.reject_permanent_deletion, mod.CatalogService.reactivate_catalog):
            extra = inspect.getsource(catalog_identity.reactivation_script) if function is mod.CatalogService.reactivate_catalog else ""
            source = " ".join((inspect.getsource(function) + extra).split())

            self.assertIn("AND borrado_estado IS NULL", source, function.__name__)
            self.assertIn("self._assert_not_deleting(catalog_id)", source, function.__name__)           # el precheck se conserva

    # --- 6) imagenes / hosting ---
    def test_aprobar_no_toca_imagenes_ni_hosting(self):
        self.w.row.update(borrado_solicitado=True, borrado_solicitado_por="uuid-A")

        result = routes.approve_catalog_deletion(catalog_id=CAT, data={"delete_physical_table": True}, current_user=USER_B)

        self.assertEqual(result["status"], "ok")
        self.assertIsNone(self.w.row)
        self.assertNotIn(REF, self.w.tables)


class Documentation(unittest.TestCase):
    def test_el_documento_cubre_lo_comprometido(self):
        text = (ROOT / "docs" / "eliminacion-catalogos.md").read_text(encoding="utf-8").lower()

        for needle in ("request", "approve", "super_admin", "a-06", "idempot", "deleting", "table_deleted", "borrado_estado", "reintent",
                       "auditor", "ftp", "a-20", "a-05", "atomicidad", "acknowledge_missing_table", "metadata principal"):
            self.assertIn(needle, text, needle)


if __name__ == "__main__":
    unittest.main()
