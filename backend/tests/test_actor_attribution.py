"""Atribucion del actor en las escrituras: `creado_por` / `actualizado_por` guardan el `usuario_id` del usuario AUTENTICADO (el mismo identificador de la auditoria).

    - Las rutas pasan `current_user["usuario_id"]` a los servicios (crear/editar registro, renombrado y subida de imagen, importacion, crear catalogo). Antes: "sistema" por defecto
      (importacion: el email).
    - Los servicios ya no tienen actor por defecto: olvidarlo falla (TypeError) y uno vacio tambien (ValueError); `SYSTEM_ACTOR` se pasa de forma explicita.
    - El cliente no puede elegir su actor: `creado_por` / `actualizado_por` en el cuerpo se rechazan.

    python -m unittest discover -s tests -p "test_actor_attribution.py" -v
"""

import identity_script
import asyncio
import inspect
import io
import os
import re
import unittest
from types import SimpleNamespace
from unittest import mock
from dataset_stub import legacy_dataset_resolution

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from google.api_core.exceptions import NotFound

    from app.routes import catalogs as catalogs_routes
    from app.routes import images as images_routes
    from app.services import catalog_service as mod
    from app.services.catalog_service import SYSTEM_ACTOR, catalog_service, require_actor
    from app.utils.cache import metadata_cache
    from test_ftp_security import ApiBase, EDITOR_A, ORG_A, _valid_png

CAT = "dddddddd-4444-4444-8444-dddddddddddd"
PHYS = "p.d.t"
OWNER = {"managed_by": "catalog-manager", "catalogo_id": CAT}
INTERNAL = ["fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por"]

HUMAN_A = "11111111-aaaa-4aaa-8aaa-111111111111"
HUMAN_B = "22222222-bbbb-4bbb-8bbb-222222222222"
ADMIN_A = {"usuario_id": "u-admin", "email": "admin@a.mx", "is_super_admin": False, "roles": [{"organizacion_id": ORG_A, "rol": "ADMIN"}], "catalog_grants": []}


def field(nombre, tipo="STRING", orden=1, **extra):
    return {"campo_id": f"id-{nombre}", "catalogo_id": CAT, "nombre_campo": nombre, "etiqueta": nombre, "tipo": tipo, "obligatorio": False, "orden": orden, "activo": True, **extra}


def table(columns):
    return SimpleNamespace(schema=[SimpleNamespace(name=n, field_type="STRING") for n in columns], labels=dict(OWNER), table_type="TABLE")


class Service(unittest.TestCase):
    """Servicio REAL con un BigQuery simulado que registra las sentencias y sus parametros."""

    def setUp(self):
        legacy_dataset_resolution(self)
        metadata_cache.clear()
        self.cat = {"catalogo_id": CAT, "organizacion_id": "orgA", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t", "permite_imagenes": False, "activo": True}
        self.fields = [field("NOMBRE", orden=1), field("FOTO", "IMAGEN", orden=2)]
        self.tables = {PHYS: table(["registro_id", "NOMBRE", "FOTO", *INTERNAL])}
        self.statements = []
        client = SimpleNamespace(get_table=self.get_table, query=self.query)

        for patcher in (
            mock.patch.object(mod.settings, "calculated_fields_enabled", False),
            mock.patch.object(mod.bigquery_service, "client", client),
            mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(self.cat)),
            mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: dict(self.cat)),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: [dict(f) for f in self.fields]),
            mock.patch.object(catalog_service, "table_exists", lambda cid: True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def get_table(self, ref, *a, **k):
        if ref in self.tables:
            return self.tables[ref]

        raise NotFound(ref)

    def query(self, sql, job_config=None, **kwargs):
        scripted = identity_script.execute(self.query, sql, job_config)

        if scripted is not identity_script.NOT_SCRIPT:
            return scripted
        params = {p.name: getattr(p, "value", None) for p in (job_config.query_parameters if job_config else [])}
        self.statements.append((" ".join(sql.split()), params))

        return SimpleNamespace(result=lambda: [], num_dml_affected_rows=1)

    def writes(self, verb):
        return [(sql, params) for sql, params in self.statements if sql.upper().startswith(verb)]


# --------------------------------------------------------------------------------------
# Lo que se PERSISTE en la fila
# --------------------------------------------------------------------------------------
class PersistedActor(Service):
    def test_crear_registro_guarda_el_actor_en_las_dos_columnas(self):
        catalog_service.create_record(CAT, {"NOMBRE": "Ana"}, user=HUMAN_A)

        _, params = self.writes("INSERT")[0]

        self.assertEqual(params["creado_por"], HUMAN_A)
        self.assertEqual(params["actualizado_por"], HUMAN_A)

    def test_editar_registro_solo_cambia_actualizado_por_y_no_toca_creado_por(self):
        catalog_service.update_record(CAT, "r1", {"NOMBRE": "Beto"}, user=HUMAN_B)

        sql, params = self.writes("UPDATE")[0]

        self.assertEqual(params["actualizado_por"], HUMAN_B)
        self.assertNotIn("creado_por", params)
        self.assertNotIn("creado_por", sql)

    def test_la_subida_y_el_renombrado_de_imagen_guardan_el_actor(self):
        catalog_service.update_image_field(CAT, "r1", "FOTO", "a.png", user=HUMAN_A)
        catalog_service.update_image_filename(CAT, "r1", "FOTO", "b.png", user=HUMAN_B)

        self.assertEqual([params["actualizado_por"] for _, params in self.writes("UPDATE")], [HUMAN_A, HUMAN_B])

    def test_el_actor_de_sistema_es_explicito(self):
        catalog_service.create_record(CAT, {"NOMBRE": "Ana"}, user=SYSTEM_ACTOR)
        catalog_service.update_record(CAT, "r1", {"NOMBRE": "Beto"}, user=SYSTEM_ACTOR)

        self.assertEqual(SYSTEM_ACTOR, "sistema")
        self.assertEqual(self.writes("INSERT")[0][1]["creado_por"], "sistema")
        self.assertEqual(self.writes("UPDATE")[0][1]["actualizado_por"], "sistema")

    def test_crear_catalogo_guarda_el_actor_en_catalogos_creado_por(self):
        with mock.patch.object(catalog_service, "get_organization", lambda org: {"proyecto_bigquery": "p", "dataset_catalogos": "d", "ruta_ftp_base": None}):
            catalog_service.create_catalog("orgA", "Nuevo", "", "tabla_nueva", user=HUMAN_A, create_image_field=False)

        inserts = [params for sql, params in self.writes("INSERT") if "catalogos" in sql]

        self.assertEqual(inserts[0]["creado_por"], HUMAN_A)


class ClientCannotChooseTheActor(Service):
    def test_creado_por_y_actualizado_por_en_el_cuerpo_se_rechazan(self):
        for body in ({"NOMBRE": "x", "creado_por": "otro"}, {"NOMBRE": "x", "actualizado_por": "otro"}, {"NOMBRE": "x", "creado_por": "otro", "actualizado_por": "otro"}):
            with self.subTest(body=body):
                with self.assertRaises(HTTPException) as caught:
                    catalog_service.create_record(CAT, body, user=HUMAN_A)

                self.assertEqual(caught.exception.status_code, 400)

        with self.assertRaises(HTTPException) as caught:
            catalog_service.update_record(CAT, "r1", {"actualizado_por": "otro"}, user=HUMAN_A)

        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(self.statements, [], "ninguna sentencia: el actor nunca sale del cuerpo")


# --------------------------------------------------------------------------------------
# Sin actor por defecto
# --------------------------------------------------------------------------------------
class NoSilentDefault(Service):
    def test_el_actor_ya_no_tiene_valor_por_defecto(self):
        for function in (catalog_service.create_record, catalog_service.update_record, catalog_service.update_image_field, catalog_service.update_image_filename, catalog_service.create_catalog):
            with self.subTest(function=function.__name__):
                self.assertIs(inspect.signature(function).parameters["user"].default, inspect.Parameter.empty)

    def test_olvidar_el_actor_es_un_error_visible(self):
        with self.assertRaises(TypeError):
            catalog_service.create_record(CAT, {"NOMBRE": "Ana"})

        with self.assertRaises(TypeError):
            catalog_service.update_record(CAT, "r1", {"NOMBRE": "Ana"})

        with self.assertRaises(TypeError):
            catalog_service.update_image_field(CAT, "r1", "FOTO", "a.png")

        with self.assertRaises(TypeError):
            catalog_service.update_image_filename(CAT, "r1", "FOTO", "a.png")

        with self.assertRaises(TypeError):
            catalog_service.create_catalog("orgA", "N", "", "t")

        self.assertEqual(self.statements, [])

    def test_un_actor_vacio_o_de_otro_tipo_se_rechaza_en_lugar_de_degradarse_a_sistema(self):
        for bad in (None, "", "   ", 123):
            with self.subTest(actor=bad):
                with self.assertRaises(ValueError):
                    catalog_service.create_record(CAT, {"NOMBRE": "Ana"}, user=bad)

                with self.assertRaises(ValueError):
                    catalog_service.update_record(CAT, "r1", {"NOMBRE": "Ana"}, user=bad)

                with self.assertRaises(ValueError):
                    catalog_service.update_image_field(CAT, "r1", "FOTO", "a.png", user=bad)

        self.assertEqual(self.statements, [])

    def test_require_actor_acepta_usuario_id_y_sistema(self):
        self.assertEqual(require_actor(HUMAN_A), HUMAN_A)
        self.assertEqual(require_actor(SYSTEM_ACTOR), "sistema")


# --------------------------------------------------------------------------------------
# Lo que PASAN las rutas (el actor sale solo del usuario autenticado)
# --------------------------------------------------------------------------------------
class RoutesPassTheAuthenticatedActor(ApiBase):
    def setUp(self):
        super().setUp()
        self.created = []
        self.catalogs_created = []
        self.imports = []
        self.audit = []

        class FakeUpload:
            filename = "datos.csv"

            async def read(inner, size=-1):  # noqa: N805
                return b""

        async def fake_read(file):
            return b"a,b\n1,2\n"

        for patcher in (
            mock.patch.object(catalog_service, "create_record", lambda catalog_id, data, user: self.created.append((data, user)) or {"status": "ok", "registro_id": "n1"}),
            mock.patch.object(catalog_service, "create_catalog", lambda **kw: self.catalogs_created.append(kw) or {"catalogo_id": "cNew"}),
            mock.patch.object(catalogs_routes.audit_service, "event", lambda actor, action, **kw: self.audit.append((actor, getattr(action, "value", action)))),
            mock.patch.object(catalogs_routes, "read_import_upload", fake_read),
            mock.patch.object(catalogs_routes.catalog_import_service, "import_records_into_catalog", lambda **kw: self.imports.append(("records", kw)) or {"registros_insertados": 0, "registros_actualizados": 0, "duplicados_omitidos": 0, "filas_omitidas": 0}),
            mock.patch.object(catalogs_routes.catalog_import_service, "import_from_file", lambda **kw: self.imports.append(("file", kw)) or {"catalogo_id": "cImp", "campos_creados": [], "registros_insertados": 0}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.upload_file = FakeUpload()

    def test_crear_registro_pasa_el_usuario_id_y_la_auditoria_usa_el_mismo(self):
        catalogs_routes.create_catalog_record(catalog_id="c1", data={"APV_IMG": "Ana Ruiz"}, current_user=EDITOR_A)

        self.assertEqual(self.created, [({"APV_IMG": "Ana Ruiz"}, EDITOR_A["usuario_id"])])
        self.assertNotEqual(self.created[0][1], EDITOR_A["email"])
        self.assertEqual(self.audit[0][0]["usuario_id"], self.created[0][1], "metadata de la fila y auditoria identifican al mismo usuario")

    def test_el_cuerpo_no_decide_el_actor(self):
        catalogs_routes.create_catalog_record(catalog_id="c1", data={"APV_IMG": "Ana Ruiz", "usuario_id": "otro", "user": "otro"}, current_user=EDITOR_A)

        self.assertEqual(self.created[0][1], EDITOR_A["usuario_id"])

    def test_editar_registro_pasa_el_usuario_id(self):
        self.put({"APV_IMG": "Juan Perez", "FOTO": "JUAN_PEREZ.png"}, user=EDITOR_A)

        self.assertEqual(self.update_users, [EDITOR_A["usuario_id"]])

    def test_el_renombrado_de_imagen_no_pisa_el_actor_con_otro_valor(self):
        self.put({"APV_IMG": "Maria Lopez"})

        self.assertEqual(self.update_users, [EDITOR_A["usuario_id"]])
        self.assertEqual(self.image_updates[0]["filename"], "Maria_Lopez.png")
        self.assertEqual(self.image_updates[0]["user"], EDITOR_A["usuario_id"], "el renombrado es la ultima escritura de la fila: debe dejar al usuario real")

    def test_subir_una_imagen_pasa_el_usuario_id(self):
        data = _valid_png()

        class FakeUpload:
            filename = "foto.png"

            def __init__(inner):  # noqa: N805
                inner._stream = io.BytesIO(data)

            async def read(inner, size=-1):  # noqa: N805
                return inner._stream.read(size)

        asyncio.run(images_routes.upload_record_image(catalog_id="c1", registro_id="r1", field_name="FOTO", file=FakeUpload(), current_user=EDITOR_A))

        self.assertEqual(self.image_updates[0]["user"], EDITOR_A["usuario_id"])

    def test_importar_registros_pasa_el_usuario_id_y_no_el_email(self):
        asyncio.run(catalogs_routes.import_records_into_catalog(catalog_id="c1", file=self.upload_file, key_fields=None, on_duplicate="skip", current_user=EDITOR_A))

        kind, kwargs = self.imports[0]

        self.assertEqual((kind, kwargs["user"]), ("records", EDITOR_A["usuario_id"]))
        self.assertNotEqual(kwargs["user"], EDITOR_A["email"])

    def test_importar_un_catalogo_desde_archivo_pasa_el_usuario_id_y_no_el_email(self):
        asyncio.run(catalogs_routes.import_catalog_from_file(
            organization_id=ORG_A, nombre="N", descripcion="", tabla_bigquery="t_nueva", permite_imagenes=False, campo_nombre_imagen=None, carpeta_imagenes=None, tipo_catalogo=None,
            field_types=None, file=self.upload_file, current_user=ADMIN_A,
        ))

        kind, kwargs = self.imports[0]

        self.assertEqual((kind, kwargs["user"]), ("file", ADMIN_A["usuario_id"]))

    def test_crear_catalogo_pasa_el_usuario_id(self):
        catalogs_routes.create_catalog(data={"organizacion_id": ORG_A, "nombre": "N", "tabla_bigquery": "t_nueva"}, current_user=ADMIN_A)

        self.assertEqual(self.catalogs_created[0]["user"], ADMIN_A["usuario_id"])

    def test_ninguna_ruta_persiste_el_email_como_actor(self):
        for route in (catalogs_routes.import_records_into_catalog, catalogs_routes.import_catalog_from_file, catalogs_routes.create_catalog_record, catalogs_routes.update_catalog_record,
                      catalogs_routes.create_catalog, images_routes.upload_record_image):
            source = inspect.getsource(route)

            self.assertIsNone(re.search(r'user=current_user\["email"\]', source), route.__name__)


if __name__ == "__main__":
    unittest.main()
