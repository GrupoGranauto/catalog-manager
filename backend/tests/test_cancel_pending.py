"""Cancelar cambios pendientes de la tabla fisica. BigQuery simulado con estado (tablas, campos, catalogo); nada toca GCP real.

    - Sin tabla fisica el catalogo es un BORRADOR: se cancela la creacion (campos y catalogo) y nunca se crea la tabla.
    - Con tabla: se descartan SOLO los campos normales sin columna fisica; el catalogo, la tabla, los campos existentes y los calculados no se tocan.
    - El backend decide con el estado REAL de BigQuery (no el del navegador), incluso ante una tabla creada entretanto.

    python -m unittest discover -s tests -p "test_cancel_pending.py" -v
"""

import os
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from google.api_core.exceptions import NotFound

    from app.routes import catalogs as routes
    from app.services import catalog_service as mod
    from app.services.audit_service import AuditAction
    from app.services.catalog_service import CatalogIntegrityRejection, DeleteInProgressError, UnmanagedTableError, catalog_service
    from app.utils.cache import metadata_cache

CAT = "cccccccc-3333-4333-8333-cccccccccccc"
PHYS = "p.d.t"
OWNER = {"managed_by": "catalog-manager", "catalogo_id": CAT}
INTERNAL = ["fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por"]


def field(nombre, tipo="STRING", orden=1, **extra):
    return {"campo_id": f"id-{nombre}", "catalogo_id": CAT, "nombre_campo": nombre, "etiqueta": nombre, "tipo": tipo, "obligatorio": False, "orden": orden, "activo": True, **extra}


def calculated(nombre, *operand_ids, orden=9):
    formula = {"v": 1, "op": "ADD", "args": [{"field": item} for item in operand_ids]}

    return field(nombre, "INT64", orden, calculado=True, calculo=formula)


def table(columns, labels=OWNER, types=None):
    types = types or {}

    return SimpleNamespace(schema=[SimpleNamespace(name=name, field_type=types.get(name, "STRING")) for name in columns], labels=dict(labels), table_type="TABLE")


class Statement:
    def __init__(self, text, params):
        self.text = " ".join(text.split())
        self.params = params


class World(unittest.TestCase):
    """Catalogo con campos A, B, C, D. Tabla fisica con A, B (C y D son los pendientes)."""

    physical = ("registro_id", "A", "B", *INTERNAL)
    images = False
    image_name = None

    def setUp(self):
        metadata_cache.clear()
        self.cat = {"catalogo_id": CAT, "organizacion_id": "orgA", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t",
                    "permite_imagenes": self.images, "campo_nombre_imagen": self.image_name, "activo": True, "borrado_estado": None}
        self.campos = [field("A", orden=1), field("B", orden=2), field("C", orden=3), field("D", orden=4)]
        self.tables = {PHYS: table(self.physical)} if self.physical else {}
        self.statements = []
        self.catalog_deleted = False
        self.table_appears_after_reads = None            # numero de lecturas de tabla tras las cuales la tabla "aparece" (carrera)
        self.reads = 0
        client = SimpleNamespace(get_table=self.get_table, query=self.query)

        for patcher in (
            mock.patch.object(mod.settings, "calculated_fields_enabled", False),
            mock.patch.object(mod.bigquery_service, "client", client),
            mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(self.cat)),
            mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: dict(self.cat)),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: [dict(f) for f in self.campos if f["activo"]]),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def get_table(self, ref, *a, **k):
        self.reads += 1

        if self.table_appears_after_reads is not None and self.reads > self.table_appears_after_reads and ref not in self.tables:
            self.tables[ref] = table(["registro_id", *[f["nombre_campo"] for f in self.campos], *INTERNAL])

        if ref in self.tables:
            return self.tables[ref]

        raise NotFound(ref)

    def query(self, sql, job_config=None, **kwargs):
        params = {p.name: (getattr(p, "values", None) if hasattr(p, "values") else getattr(p, "value", None)) for p in (job_config.query_parameters if job_config else [])}
        statement = Statement(sql, params)
        self.statements.append(statement)

        if statement.text.startswith("DELETE FROM") and "catalog_field_structure_control" in statement.text:
            pass                                                    # la fila de control se retira con el catalogo
        elif statement.text.startswith("DELETE FROM") and "catalogos_campos" in statement.text:
            ids = params.get("campo_ids")
            self.campos = [f for f in self.campos if ids is not None and f["campo_id"] not in ids] if ids is not None else []
        elif statement.text.startswith("DELETE FROM") and ".catalogos`" in statement.text:
            self.catalog_deleted = True
        else:
            raise AssertionError(f"sentencia inesperada: {statement.text[:90]}")

        return SimpleNamespace(result=lambda: [], num_dml_affected_rows=1)

    def sql(self):
        return [s.text for s in self.statements]

    def names(self):
        return [f["nombre_campo"] for f in self.campos]


# --------------------------------------------------------------------------------------
# Catalogo NUEVO sin tabla fisica (borrador)
# --------------------------------------------------------------------------------------
class NewCatalogDraft(World):
    physical = None

    def test_cancelar_elimina_campos_y_catalogo_sin_crear_la_tabla(self):
        result = catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(result["mode"], "catalog_creation_cancelled")
        self.assertEqual(result["removed_fields"], ["A", "B", "C", "D"])
        self.assertEqual(self.campos, [])
        self.assertTrue(self.catalog_deleted)
        self.assertEqual(self.tables, {}, "no se crea ninguna tabla")
        self.assertTrue(all(sql.startswith("DELETE FROM") for sql in self.sql()), "solo se borra metadata; ningun CREATE/ALTER")

    def test_la_fila_principal_se_borra_al_final(self):
        catalog_service.cancel_pending_changes(CAT)

        self.assertIn("catalogos_campos", self.sql()[0])
        self.assertIn("catalog_field_structure_control", self.sql()[1])           # la fila de control se retira con los campos, antes de la fila principal
        self.assertIn(".catalogos`", self.sql()[2])

    def test_un_borrador_con_imagenes_se_cancela_aunque_el_catalogo_lo_exija(self):
        self.cat.update(permite_imagenes=True, campo_nombre_imagen="A")
        self.campos = [field("A", orden=1), field("FOTO", "IMAGEN", orden=2)]

        result = catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(result["mode"], "catalog_creation_cancelled")
        self.assertTrue(self.catalog_deleted)

    def test_carrera_la_tabla_aparece_justo_antes_de_borrar_no_borra_nada(self):
        self.table_appears_after_reads = 1                    # la 1a lectura dice "no existe"; la comprobacion final ya la ve

        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.cancel_pending_changes(CAT)

        self.assertEqual((caught.exception.status_code, caught.exception.code), (409, "table_changed_concurrently"))
        self.assertEqual(self.statements, [])
        self.assertFalse(self.catalog_deleted)
        self.assertEqual(len(self.campos), 4)

    def test_si_la_tabla_ya_existe_al_pulsar_cancelar_no_se_trata_como_borrador(self):
        self.tables[PHYS] = table(("registro_id", "A", "B", *INTERNAL))               # otro proceso la creo antes de la peticion

        result = catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(result["mode"], "pending_fields_discarded")
        self.assertFalse(self.catalog_deleted, "el catalogo NO se elimina")

    def test_un_catalogo_sin_campos_ni_tabla_no_tiene_nada_que_cancelar(self):
        self.campos = []

        result = catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(result["mode"], "nothing_to_cancel")
        self.assertEqual(self.statements, [])
        self.assertFalse(self.catalog_deleted)


# --------------------------------------------------------------------------------------
# Catalogo EXISTENTE con tabla fisica
# --------------------------------------------------------------------------------------
class ExistingCatalog(World):
    def test_descarta_solo_los_campos_sin_columna_fisica(self):
        result = catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(result["mode"], "pending_fields_discarded")
        self.assertEqual(result["removed_fields"], ["C", "D"])
        self.assertEqual(self.names(), ["A", "B"])
        self.assertFalse(self.catalog_deleted)
        self.assertEqual(set(self.tables[PHYS].schema[i].name for i in range(len(self.tables[PHYS].schema))), set(self.physical), "la tabla fisica no cambia")

    def test_una_sola_sentencia_atomica_y_solo_sobre_los_ids_pendientes(self):
        catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(len(self.statements), 1)
        self.assertIn("campo_id IN UNNEST(@campo_ids)", self.statements[0].text)
        self.assertEqual(sorted(self.statements[0].params["campo_ids"]), ["id-C", "id-D"])

    def test_vuelve_a_estar_sincronizado(self):
        catalog_service.cancel_pending_changes(CAT)
        physical = set(catalog_service._physical_types(self.tables[PHYS]))

        self.assertTrue(all(name.upper() in physical for name in self.names()))
        self.assertEqual(catalog_service.cancel_pending_changes(CAT)["mode"], "nothing_to_cancel")

    def test_un_catalogo_ya_sincronizado_no_borra_nada(self):
        self.tables[PHYS] = table(("registro_id", "A", "B", "C", "D", *INTERNAL))

        result = catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(result["mode"], "nothing_to_cancel")
        self.assertEqual(result["removed_fields"], [])
        self.assertEqual(self.statements, [])
        self.assertEqual(len(self.campos), 4)

    def test_los_campos_calculados_no_son_pendientes_y_se_conservan(self):
        self.campos = [field("A", orden=1), field("B", orden=2), calculated("CALCULADO_X", "id-A", "id-B"), field("C", orden=3)]

        result = catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(result["removed_fields"], ["C"])
        self.assertEqual(self.names(), ["A", "B", "CALCULADO_X"])

    def test_solo_calculados_sin_columna_no_hay_nada_que_cancelar(self):
        self.campos = [field("A", orden=1), field("B", orden=2), calculated("CALCULADO_X", "id-A", "id-B")]

        self.assertEqual(catalog_service.cancel_pending_changes(CAT)["mode"], "nothing_to_cancel")
        self.assertEqual(self.statements, [])

    def test_un_campo_pendiente_que_usa_un_calculado_no_se_descarta(self):
        self.campos = [field("A", orden=1), field("B", orden=2), field("C", orden=3), calculated("CALCULADO_X", "id-A", "id-C")]

        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.cancel_pending_changes(CAT)

        self.assertEqual((caught.exception.status_code, caught.exception.code), (409, "pending_field_used_by_calculated"))
        self.assertIn("CALCULADO_X", caught.exception.detail)
        self.assertEqual(self.statements, [])

    def test_no_revierte_otros_cambios_tipo_distinto_no_se_adivina(self):
        self.tables[PHYS] = table(self.physical, types={"A": "INT64"})        # A existe con otro tipo: no es un campo pendiente
        self.campos = [field("A", orden=1), field("B", orden=2)]

        result = catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(result["mode"], "nothing_to_cancel")
        self.assertEqual(self.statements, [])

    def test_una_tabla_ajena_se_rechaza(self):
        self.tables[PHYS] = table(self.physical, labels={})

        with self.assertRaises(UnmanagedTableError):
            catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(self.statements, [])

    def test_una_eliminacion_en_curso_bloquea_la_cancelacion(self):
        self.cat["borrado_estado"] = "DELETING"

        with self.assertRaises(DeleteInProgressError):
            catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(self.statements, [])

    def test_la_tabla_cambia_entre_la_lectura_y_el_borrado(self):
        original = catalog_service._fetch_table
        calls = []

        def flaky(ref):
            calls.append(ref)

            if len(calls) == 2:                                     # la comprobacion previa al DELETE ve una columna nueva (C ya se materializo)
                return table((*self.physical, "C"))

            return original(ref)

        with mock.patch.object(catalog_service, "_fetch_table", flaky):
            with self.assertRaises(CatalogIntegrityRejection) as caught:
                catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(caught.exception.code, "table_changed_concurrently")
        self.assertEqual(self.statements, [])


# --------------------------------------------------------------------------------------
# Imagenes: no se rompe la configuracion al descartar campos pendientes
# --------------------------------------------------------------------------------------
class ImageCatalog(World):
    images = True
    image_name = "A"
    physical = ("registro_id", "A", "FOTO", *INTERNAL)

    def test_un_segundo_imagen_pendiente_se_descarta_si_queda_uno(self):
        self.campos = [field("A", orden=1), field("FOTO", "IMAGEN", orden=2), field("FOTO2", "IMAGEN", orden=3)]

        result = catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(result["removed_fields"], ["FOTO2"])
        self.assertEqual(self.names(), ["A", "FOTO"])

    def test_el_unico_imagen_pendiente_no_se_descarta(self):
        self.tables[PHYS] = table(("registro_id", "A", *INTERNAL))
        self.campos = [field("A", orden=1), field("FOTO", "IMAGEN", orden=2)]

        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.cancel_pending_changes(CAT)

        self.assertEqual((caught.exception.status_code, caught.exception.code), (409, "image_field_required"))
        self.assertIn("no se puede cancelar automaticamente", caught.exception.detail)
        self.assertEqual(self.statements, [])

    def test_el_campo_de_nombre_de_imagen_pendiente_no_se_descarta(self):
        self.tables[PHYS] = table(("registro_id", "FOTO", *INTERNAL))
        self.campos = [field("A", orden=1), field("FOTO", "IMAGEN", orden=2)]

        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(caught.exception.code, "image_name_field_required")
        self.assertEqual(self.statements, [])

    def test_un_campo_normal_pendiente_si_se_descarta(self):
        self.campos = [field("A", orden=1), field("FOTO", "IMAGEN", orden=2), field("NOTA", orden=3)]

        self.assertEqual(catalog_service.cancel_pending_changes(CAT)["removed_fields"], ["NOTA"])


# --------------------------------------------------------------------------------------
# Ruta: permisos y auditoria
# --------------------------------------------------------------------------------------
class RouteAudit(World):
    USER = {"usuario_id": "u1", "email": "admin@example.invalid", "roles": []}

    def setUp(self):
        super().setUp()
        self.events = []
        self.authorized = []

        def authorize(user, catalog_id, permission, **kwargs):
            self.authorized.append(getattr(permission, "value", permission))

            return SimpleNamespace(organization_id="orgA", catalog=None)

        for patcher in (
            mock.patch.object(routes, "authorize_catalog", authorize),
            mock.patch.object(routes.audit_service, "event", lambda user, action, **kw: self.events.append((getattr(action, "value", action), kw))),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def call(self):
        return routes.cancel_pending_changes(catalog_id=CAT, current_user=self.USER)

    def test_exige_los_permisos_de_las_operaciones_que_revierte(self):
        self.call()

        self.assertEqual(self.authorized, ["MANAGE_CATALOG", "MANAGE_FIELDS"])

    def test_campos_descartados_quedan_auditados_con_nombres_e_ids(self):
        self.call()

        action, details = self.events[0]

        self.assertEqual(action, AuditAction.CANCEL_PENDING_FIELDS.value)
        self.assertEqual(details["catalog_id"], CAT)
        self.assertEqual(details["metadata"]["removed_fields"], ["C", "D"])
        self.assertEqual(details["metadata"]["removed_field_ids"], ["id-C", "id-D"])

    def test_la_cancelacion_de_un_catalogo_nuevo_queda_auditada(self):
        self.tables.clear()

        result = self.call()

        self.assertEqual(result["mode"], "catalog_creation_cancelled")
        self.assertEqual([event[0] for event in self.events], [AuditAction.CANCEL_CATALOG_CREATION.value])
        self.assertEqual(self.events[0][1]["metadata"]["removed_fields"], ["A", "B", "C", "D"])

    def test_sin_cambios_no_se_audita(self):
        self.tables[PHYS] = table(("registro_id", "A", "B", "C", "D", *INTERNAL))

        self.assertEqual(self.call()["mode"], "nothing_to_cancel")
        self.assertEqual(self.events, [])

    def test_un_rechazo_de_integridad_queda_auditado_como_rechazado(self):
        self.campos = [field("A", orden=1), field("B", orden=2), field("C", orden=3), calculated("CALCULADO_X", "id-A", "id-C")]
        rejections = []

        with mock.patch.object(routes, "audit_integrity_rejection", lambda *args: rejections.append(args)):
            with self.assertRaises(CatalogIntegrityRejection):
                self.call()

        self.assertEqual(len(rejections), 1)
        self.assertEqual(rejections[0][2].code, "pending_field_used_by_calculated")
        self.assertEqual(self.events, [])


if __name__ == "__main__":
    unittest.main()
