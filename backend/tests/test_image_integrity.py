"""Integridad de catalogos con imagenes y tabla fisica desactualizada. BigQuery simulado, sin red.

Reproduce el caso observado (organizacion Prueba, catalogo "a"): permite_imagenes=true, campo_nombre_imagen=A, A y FOTO inactivos, NUMERACI1 activo y la tabla fisica SIN la
columna NUMERACI1. Antes un alta terminaba en un 500 generico; ahora es un 409 `table_out_of_sync` ANTES del INSERT, y "Actualizar tabla" informa la configuracion de imagenes invalida.

    python -m unittest discover -s tests -p "test_image_integrity.py" -v
"""

import os
import re
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from google.api_core.exceptions import NotFound

    from app.services import catalog_import_service as import_mod
    from app.services import catalog_service as mod
    from app.services import image_integrity as ii
    from app.services.catalog_service import CatalogIntegrityRejection, catalog_service
    from app.utils.cache import metadata_cache

CAT = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
PHYS = "p.d.a"
OWNER = {"managed_by": "catalog-manager", "catalogo_id": CAT}
INTERNAL = ["fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por"]


def field(campo_id, nombre, tipo, orden, activo=True):
    return {"campo_id": campo_id, "catalogo_id": CAT, "nombre_campo": nombre, "etiqueta": nombre.title(), "tipo": tipo, "obligatorio": False, "orden": orden, "activo": activo}


def catalog(permite=True, nombre="A"):
    return {
        "catalogo_id": CAT, "organizacion_id": "orgA", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "a",
        "permite_imagenes": permite, "campo_nombre_imagen": nombre if permite else None, "activo": True,
    }


def table(columns, labels=OWNER):
    return SimpleNamespace(schema=[SimpleNamespace(name=n, field_type="STRING") for n in columns], labels=dict(labels), table_type="TABLE")


class RulesTests(unittest.TestCase):
    """Modulo puro: las reglas viven en un solo sitio."""

    FOTO = field("f-foto", "FOTO", "IMAGEN", 2)
    NOMBRE = field("f-a", "A", "STRING", 1)

    def test_sin_imagenes_no_se_exige_nada(self):
        self.assertIsNone(ii.validate_image_configuration(catalog(permite=False), []))
        self.assertIsNone(ii.check_field_removal(catalog(permite=False), [self.FOTO], "f-foto"))

    def test_configuracion_valida(self):
        self.assertIsNone(ii.validate_image_configuration(catalog(), [self.NOMBRE, self.FOTO]))

    def test_sin_ningun_imagen_activo(self):
        problem = ii.validate_image_configuration(catalog(), [self.NOMBRE])

        self.assertEqual(problem.code, "image_field_required")

    def test_los_campos_inactivos_no_cuentan(self):
        problem = ii.validate_image_configuration(catalog(), [dict(self.FOTO, activo=False), self.NOMBRE])

        self.assertEqual(problem.code, "image_field_required")

    def test_campo_nombre_imagen_inexistente_o_inactivo(self):
        for fields in ([self.FOTO], [self.FOTO, dict(self.NOMBRE, activo=False)]):
            self.assertEqual(ii.validate_image_configuration(catalog(), fields).code, "image_name_field_invalid")

    def test_la_comparacion_del_nombre_ignora_mayusculas(self):
        self.assertIsNone(ii.validate_image_configuration(catalog(nombre="a"), [self.NOMBRE, self.FOTO]))

    def test_ultimo_imagen_no_se_puede_quitar_pero_con_dos_si(self):
        self.assertEqual(ii.check_field_removal(catalog(), [self.NOMBRE, self.FOTO], "f-foto").code, "image_field_required")

        foto2 = field("f-foto2", "FOTO_2", "IMAGEN", 3)

        self.assertIsNone(ii.check_field_removal(catalog(), [self.NOMBRE, self.FOTO, foto2], "f-foto"))
        self.assertIsNone(ii.check_field_removal(catalog(), [self.NOMBRE, self.FOTO, foto2], "f-foto2"))

    def test_el_campo_nombre_imagen_esta_protegido(self):
        problem = ii.check_field_removal(catalog(), [self.NOMBRE, self.FOTO], "f-a")

        self.assertEqual(problem.code, "image_name_field_required")
        self.assertIn('"A"', problem.message)

    def test_otros_campos_se_pueden_quitar(self):
        extra = field("f-x", "EXTRA", "STRING", 5)

        self.assertIsNone(ii.check_field_removal(catalog(), [self.NOMBRE, self.FOTO, extra], "f-x"))

    def test_cambiar_de_tipo_el_ultimo_imagen_tambien_rompe_el_invariante(self):
        self.assertEqual(ii.check_field_removal(catalog(), [self.NOMBRE, self.FOTO], "f-foto", new_type="STRING").code, "image_field_required")
        self.assertIsNone(ii.check_field_removal(catalog(), [self.NOMBRE, self.FOTO], "f-foto", new_type="IMAGEN"))
        self.assertIsNone(ii.check_field_removal(catalog(), [self.NOMBRE, self.FOTO], "f-a", new_type="INT64"))     # el nombre de imagen solo se protege al quitarlo


class World(unittest.TestCase):
    """catalogo + campos en memoria y un BigQuery simulado con tablas (esquema real) y registro de sentencias."""

    permite = True
    nombre = "A"

    def setUp(self):
        metadata_cache.clear()
        self.cat = catalog(self.permite, self.nombre)
        self.fields = [field("f-a", "A", "STRING", 1), field("f-foto", "FOTO", "IMAGEN", 2)]
        self.tables = {PHYS: table(["registro_id", "A", "FOTO", *INTERNAL])}
        self.queries = []
        client = SimpleNamespace(get_table=self.get_table, query=self.query, delete_table=lambda *a, **k: None)

        for patcher in (
            mock.patch.object(mod.settings, "calculated_fields_enabled", False),
            mock.patch.object(mod.bigquery_service, "client", client),
            mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(self.cat)),
            mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: dict(self.cat)),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: [dict(f) for f in self.fields if f["activo"]]),
            mock.patch.object(catalog_service, "table_exists", lambda cid: True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def get_table(self, ref, *a, **k):
        if ref in self.tables:
            return self.tables[ref]

        raise NotFound(ref)

    def query(self, sql, job_config=None, **kwargs):
        self.queries.append(sql)
        text = sql.strip()
        params = {p.name: getattr(p, "value", None) for p in (job_config.query_parameters if job_config else [])}

        if text.startswith("ALTER TABLE"):
            ref = re.search(r"ALTER TABLE `([^`]+)`", text).group(1)
            self.tables[ref].schema.extend(SimpleNamespace(name=n, field_type=t) for n, t in re.findall(r"ADD COLUMN `(\w+)` (\w+)", text))
        elif "UPDATE" in text and "catalogos_campos" in text and "activo = FALSE" in text:
            for item in self.fields:
                if item["campo_id"] == params["campo_id"]:
                    item["activo"] = False

        return SimpleNamespace(result=lambda: [], num_dml_affected_rows=1)

    def writes(self, kind):
        return [sql for sql in self.queries if sql.strip().upper().startswith(kind) and "catalogos_campos" not in sql]

    def deactivated(self):
        return [sql for sql in self.queries if "activo = FALSE" in sql]


class FieldProtection(World):
    def test_eliminar_el_ultimo_imagen_activo_es_409(self):
        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.deactivate_catalog_field(CAT, "f-foto")

        self.assertEqual((caught.exception.status_code, caught.exception.code), (409, "image_field_required"))
        self.assertIn("necesita al menos un campo de tipo IMAGEN activo", caught.exception.detail)
        self.assertEqual(self.deactivated(), [])                                              # nada se escribio
        self.assertTrue(next(f for f in self.fields if f["campo_id"] == "f-foto")["activo"])

    def test_cambiar_el_tipo_del_ultimo_imagen_es_409(self):
        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.update_catalog_field(CAT, "f-foto", "Foto", "STRING", False, 2)

        self.assertEqual((caught.exception.status_code, caught.exception.code), (409, "image_field_required"))
        self.assertEqual([q for q in self.queries if "UPDATE" in q], [])

    def test_con_dos_imagenes_se_puede_quitar_una(self):
        self.fields.append(field("f-foto2", "FOTO_2", "IMAGEN", 3))
        result = catalog_service.deactivate_catalog_field(CAT, "f-foto")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(self.deactivated()), 1)

        with self.assertRaises(CatalogIntegrityRejection):                                    # ahora FOTO_2 es el ultimo
            catalog_service.deactivate_catalog_field(CAT, "f-foto2")

    def test_el_campo_nombre_imagen_no_se_elimina_ni_se_desactiva(self):
        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.deactivate_catalog_field(CAT, "f-a")

        self.assertEqual((caught.exception.status_code, caught.exception.code), (409, "image_name_field_required"))
        self.assertEqual(caught.exception.detail, 'No se puede eliminar o desactivar el campo "A" porque está configurado como el nombre de imagen del catálogo.')
        self.assertEqual(self.deactivated(), [])

    def test_otro_campo_normal_se_elimina_como_siempre(self):
        self.fields.append(field("f-x", "EXTRA", "STRING", 5))

        self.assertEqual(catalog_service.deactivate_catalog_field(CAT, "f-x")["status"], "ok")


class WithoutImages(World):
    permite = False

    def test_sin_imagenes_se_puede_quitar_un_campo_imagen(self):
        self.assertEqual(catalog_service.deactivate_catalog_field(CAT, "f-foto")["status"], "ok")
        self.assertEqual(catalog_service.deactivate_catalog_field(CAT, "f-a")["status"], "ok")


class TableOutOfSync(World):
    """Metadata con NUMERACI1 activo y tabla fisica sin esa columna (el caso observado)."""

    def setUp(self):
        super().setUp()
        self.fields = [field("f-a", "A", "STRING", 1, activo=False), field("f-foto", "FOTO", "IMAGEN", 2, activo=False), field("f-n", "NUMERACI1", "STRING", 1)]

    def test_alta_con_columna_faltante_es_409_y_no_ejecuta_el_insert(self):
        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.create_record(CAT, {"NUMERACI1": "123"}, user="u")

        self.assertEqual((caught.exception.status_code, caught.exception.code), (409, "table_out_of_sync"))
        self.assertIn("La tabla física del catálogo está desactualizada. Actualiza la tabla antes de guardar registros.", caught.exception.detail)
        self.assertIn("NUMERACI1", caught.exception.detail)
        self.assertEqual(self.writes("INSERT"), [])

    def test_edicion_con_columna_faltante_es_409_y_no_ejecuta_el_update(self):
        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.update_record(CAT, "r1", {"NUMERACI1": "123"}, user="u")

        self.assertEqual((caught.exception.status_code, caught.exception.code), (409, "table_out_of_sync"))
        self.assertEqual(self.writes("UPDATE"), [])

    def test_una_columna_fisica_huerfana_no_bloquea_si_no_participa(self):
        self.tables[PHYS] = table(["registro_id", "A", "FOTO", "NUMERACI1", *INTERNAL])          # A y FOTO (inactivos) siguen fisicamente

        self.assertEqual(catalog_service.create_record(CAT, {"NUMERACI1": "123"}, user="u")["status"], "ok")
        self.assertEqual(catalog_service.update_record(CAT, "r1", {"NUMERACI1": "9"}, user="u")["status"], "ok")
        self.assertEqual(len(self.writes("INSERT")), 1)

    def test_solo_cuentan_las_columnas_que_se_escriben(self):
        self.fields.append(field("f-otro", "OTRO", "STRING", 4))                                  # activo y sin columna fisica, pero no va en el payload
        self.tables[PHYS] = table(["registro_id", "NUMERACI1", *INTERNAL])

        self.assertEqual(catalog_service.create_record(CAT, {"NUMERACI1": "1"}, user="u")["status"], "ok")

        with self.assertRaises(CatalogIntegrityRejection):
            catalog_service.create_record(CAT, {"NUMERACI1": "1", "OTRO": "x"}, user="u")

    def test_falta_una_columna_interna(self):
        self.tables[PHYS] = table(["registro_id", "NUMERACI1", "fecha_creacion"])

        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.create_record(CAT, {"NUMERACI1": "1"}, user="u")

        self.assertIn("creado_por", caught.exception.detail)

    def test_importacion_con_columna_faltante_es_409_antes_de_cargar(self):
        with self.assertRaises(CatalogIntegrityRejection) as caught:
            import_mod.catalog_import_service.import_records_into_catalog(CAT, "datos.csv", "NUMERACI1\n123\n".encode(), "u")

        self.assertEqual((caught.exception.status_code, caught.exception.code), (409, "table_out_of_sync"))
        self.assertEqual(self.writes("INSERT"), [])

    def test_la_tabla_ajena_sigue_dando_su_409_de_siempre(self):
        self.tables[PHYS] = table(["registro_id", "NUMERACI1", *INTERNAL], labels={})

        with self.assertRaises(HTTPException) as caught:
            catalog_service.create_record(CAT, {"NUMERACI1": "1"}, user="u")

        self.assertEqual(caught.exception.status_code, 409)
        self.assertNotIsInstance(caught.exception, CatalogIntegrityRejection)


class SyncedTable(World):
    def setUp(self):
        super().setUp()
        self.tables[PHYS] = table(["registro_id", "A", "FOTO", *INTERNAL])

    def test_create_update_y_delete_siguen_funcionando(self):
        self.assertEqual(catalog_service.create_record(CAT, {"A": "x"}, user="u")["status"], "ok")
        self.assertEqual(catalog_service.update_record(CAT, "r1", {"A": "y"}, user="u")["status"], "ok")
        self.assertEqual(catalog_service.update_image_field(CAT, "r1", "FOTO", "x.png", user="u"), True)
        self.assertEqual(catalog_service.delete_record(CAT, "r1")["status"], "ok")

    def test_la_imagen_con_columna_faltante_tambien_es_409(self):
        self.tables[PHYS] = table(["registro_id", "A", *INTERNAL])

        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.update_image_field(CAT, "r1", "FOTO", "x.png", user="u")

        self.assertEqual(caught.exception.code, "table_out_of_sync")

    def test_el_resultado_positivo_se_cachea_y_se_invalida_con_la_metadata(self):
        catalog_service.create_record(CAT, {"A": "x"}, user="u")
        self.tables[PHYS] = table(["registro_id", *INTERNAL])                                    # cambio externo: dentro de los 30 s se sigue confiando

        catalog_service.create_record(CAT, {"A": "x"}, user="u")

        metadata_cache.clear()                                                                    # 'Actualizar tabla' / cualquier cambio de campos

        with self.assertRaises(CatalogIntegrityRejection):
            catalog_service.create_record(CAT, {"A": "x"}, user="u")


class LegacyCaseA(World):
    """El caso de produccion: configuracion de imagenes inconsistente + tabla desfasada. Todo es un error claro, nunca un 500 ni una reparacion automatica."""

    def setUp(self):
        super().setUp()
        self.fields = [field("f-a", "A", "STRING", 1, activo=False), field("f-foto", "FOTO", "IMAGEN", 2, activo=False), field("f-n", "NUMERACI1", "STRING", 1)]

    def test_la_configuracion_se_detecta_como_inconsistente(self):
        problem = ii.validate_image_configuration(self.cat, [f for f in self.fields if f["activo"]])

        self.assertEqual(problem.code, "image_field_required")

    def test_alta_409_table_out_of_sync(self):
        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.create_record(CAT, {"NUMERACI1": "123"}, user="u")

        self.assertEqual((caught.exception.status_code, caught.exception.code), (409, "table_out_of_sync"))

    def test_actualizar_tabla_informa_la_configuracion_de_imagenes_y_no_cambia_nada(self):
        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.create_physical_table(CAT)

        self.assertEqual((caught.exception.status_code, caught.exception.code), (400, "image_field_required"))
        self.assertIn("IMAGEN", caught.exception.detail)
        self.assertEqual([q for q in self.queries if q.strip().upper().startswith(("ALTER", "CREATE"))], [])
        self.assertEqual(self.cat["permite_imagenes"], True)                                       # nada se reparo solo
        self.assertEqual([f["activo"] for f in self.fields], [False, False, True])

    def test_un_campo_nombre_imagen_inactivo_se_informa(self):
        self.fields = [field("f-a", "A", "STRING", 1, activo=False), field("f-foto", "FOTO", "IMAGEN", 2), field("f-n", "NUMERACI1", "STRING", 3)]

        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.create_physical_table(CAT)

        self.assertEqual(caught.exception.code, "image_name_field_invalid")
        self.assertIn('"A"', caught.exception.detail)

    def test_flujo_de_correccion_configurar_imagen_valido_actualizar_tabla_y_guardar(self):
        for item in self.fields:                                                                  # el usuario reactiva A (nombre) y FOTO (IMAGEN)
            item["activo"] = True

        result = catalog_service.create_physical_table(CAT)

        self.assertIn("NUMERACI1", result["added_columns"])
        self.assertIn("NUMERACI1", [column.name for column in self.tables[PHYS].schema])
        self.assertEqual(catalog_service.create_record(CAT, {"NUMERACI1": "123"}, user="u")["status"], "ok")
        self.assertEqual(len(self.writes("INSERT")), 1)

    def test_sin_imagenes_actualizar_tabla_funciona_como_siempre(self):
        self.cat["permite_imagenes"] = False
        self.cat["campo_nombre_imagen"] = None

        result = catalog_service.create_physical_table(CAT)

        self.assertIn("NUMERACI1", result["added_columns"])


if __name__ == "__main__":
    unittest.main()
