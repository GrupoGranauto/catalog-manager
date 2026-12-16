"""A-06: Catalog Manager solo opera sobre tablas BigQuery que el mismo creo.

La prueba de propiedad son dos etiquetas de la tabla (managed_by=catalog-manager y
catalogo_id igual al del catalogo). La fila de `catalogos` NO basta: un ADMIN podria
apuntarla a una tabla de BI existente. Aqui se simula BigQuery en memoria (tablas
con/sin etiquetas) y se registra cada sentencia para comprobar que, sobre una tabla
ajena, NO se ejecuta ningun SELECT/INSERT/UPDATE/DELETE/ALTER/DROP.

    python -m unittest discover -s tests -v
"""

import identity_script
import os
import re
import unittest
from unittest import mock
from dataset_stub import legacy_dataset_resolution

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from google.api_core.exceptions import Conflict, NotFound

    from app.routes import catalogs as catalogs_routes
    from app.services import catalog_import_service as import_mod
    from app.services import catalog_service as mod
    from app.services.catalog_service import (
        MSG_TABLE_NOT_MANAGED,
        UnmanagedTableError,
        catalog_service,
        ownership_labels,
    )
    from app.utils.cache import metadata_cache

CAT_A = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
CAT_B = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
REF = "p.d.t"

GOOD = {"managed_by": "catalog-manager", "catalogo_id": CAT_A}

SUPER_ADMIN = {"usuario_id": "u1", "email": "root@x.mx", "is_super_admin": True, "roles": []}


from audit_helpers import legacy_audit


class FakeField:
    def __init__(self, name, field_type="STRING"):
        self.name = name
        self.field_type = field_type


class FakeTable:
    def __init__(self, labels=None, columns=("registro_id", "fecha_creacion")):
        self.labels = dict(labels or {})
        self.schema = [FakeField(c) for c in columns]


class FakeJob:
    def __init__(self, rows=None):
        self._rows = rows if rows is not None else []
        self.num_dml_affected_rows = 1

    def result(self):
        return self._rows


class FakeBQ:
    """BigQuery en memoria: tablas con etiquetas y registro de TODAS las sentencias."""

    def __init__(self):
        self.tables: dict[str, FakeTable] = {}
        self.statements: list[str] = []
        self.get_table_calls: list[str] = []
        self.conflict_on_create = False

    def get_table(self, ref):
        self.get_table_calls.append(ref)

        if ref not in self.tables:
            raise NotFound(ref)

        return self.tables[ref]

    def delete_table(self, ref, not_found_ok=False):
        # A-28: el borrado fisico usa la API estructurada; se registra como DROP para conservar las aserciones.
        self.statements.append(f"DROP TABLE `{ref}`")

        if ref not in self.tables:
            raise NotFound(ref)

        del self.tables[ref]

    def query(self, sql, job_config=None):
        scripted = identity_script.execute(self.query, sql, job_config)

        if scripted is not identity_script.NOT_SCRIPT:
            return scripted
        text = " ".join(sql.split())
        self.statements.append(text)
        head = text.split()[0].upper()

        if head == "CREATE":
            ref = re.search(r"`([^`]+)`", text).group(1)

            if self.conflict_on_create or ref in self.tables:
                raise Conflict("Already Exists: " + ref)

            labels = dict(re.findall(r'\("([^"]+)", "([^"]+)"\)', text))
            self.tables[ref] = FakeTable(labels)

        elif head == "DROP":
            ref = re.search(r"`([^`]+)`", text).group(1)

            if ref not in self.tables:
                raise NotFound(ref)

            del self.tables[ref]

        elif head == "SELECT" and f"`{REF}`" in text:
            return FakeJob([{"registro_id": "r1", "NOMBRE": "Ana", "FOTO": None}])

        return FakeJob()

    def heads(self):
        return [s.split()[0].upper() for s in self.statements]

    def on_table(self):
        return [s for s in self.statements if f"`{REF}`" in s]


FIELDS = [
    {"campo_id": "1", "nombre_campo": "NOMBRE", "etiqueta": "Nombre", "tipo": "STRING",
     "obligatorio": False, "orden": 1, "activo": True},
    {"campo_id": "2", "nombre_campo": "FOTO", "etiqueta": "Foto", "tipo": "IMAGEN",
     "obligatorio": False, "orden": 2, "activo": True},
]


class ManagedBase(unittest.TestCase):
    def setUp(self):
        legacy_dataset_resolution(self)
        self.bq = FakeBQ()
        self.catalog = {
            "catalogo_id": CAT_A,
            "organizacion_id": "orgA",
            "nombre": "Catalogo A",
            "proyecto_bigquery": "p",
            "dataset_bigquery": "d",
            "tabla_bigquery": "t",
            "permite_imagenes": False,
            "campo_nombre_imagen": None,
            "ruta_imagenes": None,
            "activo": True,
        }
        self.audit = []

        patchers = [
            mock.patch.object(mod.bigquery_service, "client", self.bq),
            mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(self.catalog)),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: list(FIELDS)),
            mock.patch.object(catalog_service, "get_catalog_organization_id", lambda cid: "orgA"),
            # Lectura de metadatos de la organizacion (no es una operacion sobre la tabla).
            mock.patch.object(catalog_service, "get_organization", lambda oid: {"ruta_ftp_base": None}),
            mock.patch.object(
                catalog_service, "get_catalog_any_status",
                lambda cid: {**self.catalog, "borrado_solicitado": True, "activo": False},
            ),
            mock.patch.object(
                catalogs_routes.audit_service, "event",
                legacy_audit(self.audit),
            ),
        ]

        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

        metadata_cache.clear()
        self.addCleanup(metadata_cache.clear)

    def set_table(self, labels=None, columns=("registro_id", "fecha_creacion")):
        self.bq.tables[REF] = FakeTable(labels, columns)
        metadata_cache.clear()

    def assertNotManaged(self, call):
        with self.assertRaises(HTTPException) as ctx:
            call()

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail, MSG_TABLE_NOT_MANAGED)

    def operations(self):
        """Todas las operaciones sobre la tabla fisica de un catalogo."""

        svc = catalog_service
        csv = b"NOMBRE\nAna\n"

        return {
            "SELECT records": lambda: svc.get_records(CAT_A),
            "SELECT record": lambda: svc.get_record(CAT_A, "r1"),
            "INSERT": lambda: svc.create_record(CAT_A, {"NOMBRE": "Ana"}, user="u"),
            "UPDATE": lambda: svc.update_record(CAT_A, "r1", {"NOMBRE": "Ana"}, user="u"),
            "UPDATE imagen": lambda: svc.update_image_field(CAT_A, "r1", "FOTO", "ana.png", user="u"),
            "DELETE": lambda: svc.delete_record(CAT_A, "r1"),
            "table_exists": lambda: svc.table_exists(CAT_A),
            "ALTER/CREATE (create-table)": lambda: svc.create_physical_table(CAT_A),
            "DROP (approve-deletion)": lambda: svc.approve_permanent_deletion(CAT_A, True),
            "import": lambda: import_mod.catalog_import_service.import_records_into_catalog(
                CAT_A, "a.csv", csv, "u"),
            "export (ruta)": lambda: catalogs_routes.export_catalog_records(
                catalog_id=CAT_A, format="csv", columns=None, filters=None, search=None,
                current_user=SUPER_ADMIN),
            "records (ruta)": lambda: catalogs_routes.get_catalog_records(
                catalog_id=CAT_A, current_user=SUPER_ADMIN),
            "update (ruta)": lambda: catalogs_routes.update_catalog_record(
                catalog_id=CAT_A, registro_id="r1", data={"NOMBRE": "Ana"}, current_user=SUPER_ADMIN),
            "delete (ruta)": lambda: catalogs_routes.delete_catalog_record(
                catalog_id=CAT_A, registro_id="r1", current_user=SUPER_ADMIN),
        }


# ---------------------------------------------------------------------------
# Tablas nuevas: nacen administradas por Catalog Manager
# ---------------------------------------------------------------------------
class NewTables(ManagedBase):
    def test_la_tabla_nueva_se_crea_con_las_etiquetas_de_propiedad(self):
        result = catalog_service.create_physical_table(CAT_A)

        self.assertEqual(result["message"], "Tabla creada correctamente")

        create = [s for s in self.bq.statements if s.upper().startswith("CREATE")]
        self.assertEqual(len(create), 1)
        self.assertIn('("managed_by", "catalog-manager")', create[0])
        self.assertIn(f'("catalogo_id", "{CAT_A}")', create[0])
        self.assertIn("OPTIONS (labels=[", create[0])
        self.assertEqual(self.bq.tables[REF].labels, GOOD)

    def test_no_se_usa_create_if_not_exists(self):
        catalog_service.create_physical_table(CAT_A)

        for statement in self.bq.statements:
            self.assertNotIn("IF NOT EXISTS", statement.upper())

    def test_una_tabla_creada_por_la_app_pasa_luego_la_verificacion(self):
        catalog_service.create_physical_table(CAT_A)

        self.assertTrue(catalog_service.table_exists(CAT_A))
        self.assertEqual(catalog_service.get_records(CAT_A)[0]["registro_id"], "r1")

    def test_si_alguien_la_crea_entre_la_comprobacion_y_el_create_es_409_no_adopcion(self):
        self.bq.conflict_on_create = True

        self.assertNotManaged(lambda: catalog_service.create_physical_table(CAT_A))

        self.assertEqual(self.bq.heads(), ["CREATE"])  # el intento, y nada mas

    def test_etiquetas_validas_para_bigquery(self):
        self.assertEqual(ownership_labels(CAT_A), GOOD)
        self.assertEqual(ownership_labels("  ABC-123_x  ")["catalogo_id"], "abc-123_x")

        for bad in ("", "   ", "a/b", "a b", "x" * 64, "ñandú", 'a"b', "a);DROP"):
            with self.assertRaises(HTTPException, msg=bad) as ctx:
                ownership_labels(bad)

            self.assertEqual(ctx.exception.status_code, 400)


# ---------------------------------------------------------------------------
# Tabla existente ajena (p. ej. una tabla de BI): nunca se adopta
# ---------------------------------------------------------------------------
class ForeignExistingTable(ManagedBase):
    def test_create_table_sobre_tabla_sin_etiquetas_es_409_y_no_hace_nada(self):
        self.set_table(labels=None, columns=("COL_BI_1", "COL_BI_2"))

        self.assertNotManaged(lambda: catalog_service.create_physical_table(CAT_A))

        self.assertEqual(self.bq.statements, [], "ni ALTER ni UPDATE ni DELETE ni DROP ni CREATE")
        self.assertEqual(self.bq.tables[REF].labels, {}, "no se etiqueta ni se adopta")

    def test_ninguna_operacion_alcanza_a_una_tabla_sin_etiquetas(self):
        self.set_table(labels=None, columns=("COL_BI",))

        for name, call in self.operations().items():
            with self.subTest(op=name):
                self.bq.statements.clear()
                metadata_cache.clear()

                self.assertNotManaged(call)
                self.assertEqual(self.bq.statements, [], name)

        self.assertIn(REF, self.bq.tables, "la tabla ajena sigue existiendo")

    def test_etiquetas_incompletas_o_incorrectas_tampoco_valen(self):
        variants = [
            {"managed_by": "catalog-manager"},                       # falta catalogo_id
            {"catalogo_id": CAT_A},                                  # falta managed_by
            {"managed_by": "otra-app", "catalogo_id": CAT_A},        # propietario distinto
            {"managed_by": "Catalog-Manager", "catalogo_id": CAT_A}, # valor distinto
            {"managed_by": "catalog-manager", "catalogo_id": ""},
            {"owner": "catalog-manager", "id": CAT_A},               # etiquetas con otro nombre
        ]

        for labels in variants:
            self.set_table(labels=labels)

            for name in ("SELECT records", "INSERT", "UPDATE", "DELETE", "ALTER/CREATE (create-table)",
                         "DROP (approve-deletion)"):
                with self.subTest(labels=labels, op=name):
                    self.bq.statements.clear()
                    metadata_cache.clear()

                    self.assertNotManaged(self.operations()[name])
                    self.assertEqual(self.bq.statements, [])

    def test_un_catalogo_nuevo_no_puede_usar_el_nombre_de_una_tabla_existente(self):
        self.bq.tables["p.d.nis_bi"] = FakeTable(None, ("COL_BI",))

        with mock.patch.object(catalog_service, "get_organization",
                               lambda org: {"proyecto_bigquery": "p", "dataset_catalogos": "d"}):
            with self.assertRaises(HTTPException) as ctx:
                catalog_service.create_catalog(
                    organization_id="orgA", nombre="Nuevo", descripcion="",
                    tabla_bigquery="nis_bi", permite_imagenes=False, create_image_field=False, user="u",
                )

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertFalse([s for s in self.bq.statements if s.upper().startswith("INSERT")],
                         "no se inserta la fila del catalogo")

    def test_un_catalogo_nuevo_con_nombre_libre_se_crea(self):
        with mock.patch.object(catalog_service, "get_organization",
                               lambda org: {"proyecto_bigquery": "p", "dataset_catalogos": "d"}):
            catalog_service.create_catalog(
                organization_id="orgA", nombre="Nuevo", descripcion="",
                tabla_bigquery="cm_nuevo", permite_imagenes=False, create_image_field=False, user="u",
            )

        self.assertTrue([s for s in self.bq.statements if s.upper().startswith("INSERT")])


# ---------------------------------------------------------------------------
# Tabla administrada por OTRO catalogo
# ---------------------------------------------------------------------------
class TableOfAnotherCatalog(ManagedBase):
    def test_el_catalogo_b_no_puede_usar_la_tabla_del_catalogo_a(self):
        # El catalogo B (un ADMIN malicioso) apunta a la tabla que Catalog Manager creo para A.
        self.catalog["catalogo_id"] = CAT_B
        self.set_table(labels=GOOD)  # etiquetada para CAT_A

        for name, call in self.operations().items():
            if name.endswith("(ruta)"):
                continue  # las rutas usan CAT_A; el servicio ya cubre el mismo codigo

            with self.subTest(op=name):
                self.bq.statements.clear()
                metadata_cache.clear()

                with self.assertRaises(HTTPException) as ctx:
                    call()

                self.assertEqual(ctx.exception.status_code, 409)
                self.assertEqual(self.bq.statements, [])

    def test_el_catalogo_dueno_si_puede(self):
        self.set_table(labels={"managed_by": "catalog-manager", "catalogo_id": CAT_B})
        self.assertNotManaged(lambda: catalog_service.get_records(CAT_A))

        self.set_table(labels=GOOD)
        self.assertEqual(len(catalog_service.get_records(CAT_A)), 1)


# ---------------------------------------------------------------------------
# Tabla administrada correctamente: las operaciones legitimas funcionan
# ---------------------------------------------------------------------------
class ManagedTable(ManagedBase):
    def setUp(self):
        super().setUp()
        self.set_table(labels=GOOD, columns=("registro_id", "NOMBRE", "FOTO", "fecha_creacion",
                                              "fecha_actualizacion", "creado_por", "actualizado_por"))

    def test_lecturas_y_escrituras_legitimas(self):
        svc = catalog_service

        self.assertEqual(len(svc.get_records(CAT_A)), 1)
        self.assertEqual(svc.get_record(CAT_A, "r1")["registro_id"], "r1")
        self.assertEqual(svc.create_record(CAT_A, {"NOMBRE": "Ana"}, user="u")["status"], "ok")
        self.assertEqual(svc.update_record(CAT_A, "r1", {"NOMBRE": "Beto"}, user="u")["status"], "ok")
        self.assertTrue(svc.update_image_field(CAT_A, "r1", "FOTO", "ana.png", user="u"))
        self.assertEqual(svc.delete_record(CAT_A, "r1")["status"], "ok")
        self.assertTrue(svc.table_exists(CAT_A))

        heads = self.bq.heads()
        for kind in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            self.assertIn(kind, heads)

    def test_create_table_sobre_tabla_propia_solo_agrega_columnas_faltantes(self):
        self.set_table(labels=GOOD, columns=("registro_id",))

        result = catalog_service.create_physical_table(CAT_A)

        self.assertEqual(result["message"], "Tabla actualizada correctamente")
        alter = [s for s in self.bq.statements if s.upper().startswith("ALTER")]
        self.assertEqual(len(alter), 1)
        self.assertIn("ADD COLUMN `NOMBRE`", alter[0])
        self.assertNotIn("DROP", alter[0].upper())

    def test_la_etiqueta_del_catalogo_no_distingue_mayusculas_del_id(self):
        self.catalog["catalogo_id"] = CAT_A.upper()

        self.assertEqual(len(catalog_service.get_records(CAT_A)), 1)

    def test_eliminar_el_catalogo_con_su_tabla_la_borra_y_borra_la_metadata(self):
        result = catalog_service.approve_permanent_deletion(CAT_A, True)

        self.assertTrue(result["table_dropped"])
        self.assertEqual(self.bq.heads().count("DROP"), 1)
        self.assertEqual(self.bq.heads().count("DELETE"), 3)  # catalogos_campos, fila de control y catalogos
        self.assertNotIn(REF, self.bq.tables)


# ---------------------------------------------------------------------------
# DROP: prueba critica
# ---------------------------------------------------------------------------
class DropOfForeignTable(ManagedBase):
    def test_un_catalogo_apuntando_a_una_tabla_de_bi_no_puede_borrarla(self):
        self.set_table(labels=None, columns=("COL_BI_1", "COL_BI_2"))

        self.assertNotManaged(lambda: catalog_service.approve_permanent_deletion(CAT_A, True))

        self.assertNotIn("DROP", self.bq.heads(), "drop_table NO fue llamado")
        self.assertEqual(self.bq.statements, [], "tampoco se borro la metadata del catalogo")
        self.assertIn(REF, self.bq.tables)

    def test_la_ruta_rechaza_el_drop_y_deja_auditoria(self):
        self.set_table(labels=None)

        with self.assertRaises(HTTPException) as ctx:
            catalogs_routes.approve_catalog_deletion(
                catalog_id=CAT_A, data={"delete_physical_table": True}, current_user=SUPER_ADMIN)

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail, MSG_TABLE_NOT_MANAGED)
        self.assertNotIn("DROP", self.bq.heads())
        self.assertEqual([a["accion"] for a in self.audit], ["DROP_TABLE_REJECTED_UNMANAGED"])
        self.assertEqual(self.audit[0]["catalogo_id"], CAT_A)
        self.assertEqual(self.audit[0]["usuario_id"], "u1")

    def test_tabla_de_otro_catalogo_tampoco_se_borra(self):
        self.set_table(labels={"managed_by": "catalog-manager", "catalogo_id": CAT_B})

        self.assertNotManaged(lambda: catalog_service.approve_permanent_deletion(CAT_A, True))
        self.assertNotIn("DROP", self.bq.heads())

    def test_sin_pedir_borrar_la_tabla_no_se_consulta_ni_se_toca(self):
        self.set_table(labels=None)

        result = catalog_service.approve_permanent_deletion(CAT_A, False)

        self.assertFalse(result["table_dropped"])
        self.assertNotIn("DROP", self.bq.heads())
        self.assertEqual([ref for ref in self.bq.get_table_calls if not ref.endswith(".catalogos_campos")], [])  # solo se lee el esquema de metadata (CAT-LOOKUP)
        self.assertIn(REF, self.bq.tables)

    def test_si_la_tabla_ya_no_existe_se_elimina_solo_el_catalogo_si_se_confirma(self):
        # A-28: una tabla ausente sin constancia previa no se oculta; el SUPER_ADMIN debe confirmarlo expresamente.
        result = catalog_service.approve_permanent_deletion(CAT_A, True, acknowledge_missing_table=True)

        self.assertFalse(result["table_dropped"])
        self.assertNotIn("DROP", self.bq.heads())
        self.assertEqual(self.bq.heads().count("DELETE"), 3)          # campos, fila de control y catalogo

    def test_la_aprobacion_legitima_deja_su_auditoria_normal(self):
        self.set_table(labels=GOOD)

        catalogs_routes.approve_catalog_deletion(
            catalog_id=CAT_A, data={"delete_physical_table": True}, current_user=SUPER_ADMIN)

        # A-28: el avance queda auditado y APPROVE_DELETE_CATALOG sigue siendo el evento final de exito.
        self.assertEqual([a["accion"] for a in self.audit],
                         ["DELETE_CATALOG_STARTED", "DELETE_CATALOG_TABLE_DELETED", "APPROVE_DELETE_CATALOG"])


class CreateTableRoute(ManagedBase):
    def test_create_table_sobre_tabla_ajena_es_409_y_queda_auditado(self):
        self.set_table(labels=None)

        with self.assertRaises(HTTPException) as ctx:
            catalogs_routes.create_catalog_table(catalog_id=CAT_A, current_user=SUPER_ADMIN)

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(self.bq.statements, [])
        self.assertEqual([a["accion"] for a in self.audit], ["CREATE_TABLE_REJECTED_UNMANAGED"])

    def test_el_mensaje_no_revela_etiquetas_ni_configuracion_interna(self):
        self.set_table(labels={"managed_by": "otra-app", "secreto": "x"})

        with self.assertRaises(HTTPException) as ctx:
            catalog_service.get_records(CAT_A)

        detail = ctx.exception.detail
        self.assertEqual(detail, "La tabla no está administrada por Catalog Manager")
        for leak in ("managed_by", "catalogo_id", "otra-app", "secreto", REF, "IAM", "label"):
            self.assertNotIn(leak, detail)


# ---------------------------------------------------------------------------
# Cache: solo para lecturas/escrituras; lo destructivo siempre consulta
# ---------------------------------------------------------------------------
class OwnershipCache(ManagedBase):
    def test_lecturas_repetidas_reutilizan_la_comprobacion(self):
        self.set_table(labels=GOOD)

        catalog_service.get_records(CAT_A)
        catalog_service.get_records(CAT_A)
        catalog_service.get_record(CAT_A, "r1")

        self.assertEqual(len(self.bq.get_table_calls), 1)

    def test_delete_consulta_siempre_a_bigquery(self):
        self.set_table(labels=GOOD)

        catalog_service.get_records(CAT_A)  # llena el cache
        before = self.bq.get_table_calls.count(REF)

        catalog_service.delete_record(CAT_A, "r1")
        catalog_service.delete_record(CAT_A, "r1")

        # Solo la tabla del catalogo (la comprobacion de metadata de llaves de la etapa 2 consulta `catalogos_campos`, cacheada).
        self.assertEqual(self.bq.get_table_calls.count(REF) - before, 2)

    def test_una_tabla_que_pierde_las_etiquetas_se_rechaza_en_lo_destructivo(self):
        self.set_table(labels=GOOD)
        catalog_service.get_records(CAT_A)  # cache positivo

        self.bq.tables[REF].labels = {}  # alguien le quita las etiquetas (sin pasar por la app)

        self.assertNotManaged(lambda: catalog_service.delete_record(CAT_A, "r1"))
        self.assertNotManaged(lambda: catalog_service.create_physical_table(CAT_A))
        self.assertNotManaged(lambda: catalog_service.approve_permanent_deletion(CAT_A, True))
        self.assertNotIn("DROP", self.bq.heads())
        self.assertNotIn("DELETE", self.bq.heads())

    def test_el_rechazo_no_se_cachea(self):
        self.set_table(labels=None)
        self.assertNotManaged(lambda: catalog_service.get_records(CAT_A))

        self.set_table(labels=GOOD)
        self.assertEqual(len(catalog_service.get_records(CAT_A)), 1)

    def test_tabla_inexistente_sigue_siendo_404_no_409(self):
        with self.assertRaises(HTTPException) as ctx:
            catalog_service.get_records(CAT_A)

        self.assertEqual(ctx.exception.status_code, 404)
        self.assertFalse(catalog_service.table_exists(CAT_A))


class ExceptionType(unittest.TestCase):
    def test_unmanaged_es_un_409_con_mensaje_generico(self):
        error = UnmanagedTableError()

        self.assertIsInstance(error, HTTPException)
        self.assertEqual((error.status_code, error.detail), (409, MSG_TABLE_NOT_MANAGED))


if __name__ == "__main__":
    unittest.main()
