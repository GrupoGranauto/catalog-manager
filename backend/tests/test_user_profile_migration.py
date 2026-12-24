"""C1: migracion de Usuarios sin activacion incompleta (orden, interrupciones, reejecucion) y carga idempotente de puestos.

Todo con dobles: no se usa BigQuery, FTPS ni red. No reemplaza las pruebas de test_user_profile.py (la clase Migration sigue vigente).
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from google.api_core.exceptions import NotFound

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import migrate_user_profile as migration  # noqa: E402
import seed_job_titles as seed  # noqa: E402
import test_user_profile as base  # noqa: E402
from app.services.job_titles import JobTitleService  # noqa: E402
from app.services.user_profile import UserProfileService  # noqa: E402

ORDER = ["puestos", "usuario_vista", "usuario_perfil"]
DATASET = "p.d"


class World:
    """Dataset simulado: que tablas existen, con que esquema, y que sentencias se ejecutaron. Un `Interrupt` simula un corte entre sentencias."""

    def __init__(self, existing=(), interrupt_on=None, wrong=None):
        self.tables = {name: dict(migration.TABLES[name][0]) for name in existing}
        self.executed, self.interrupt_on, self.client = [], interrupt_on, mock.Mock()
        self.client.query.side_effect = self._query

        if wrong:
            self.tables[wrong] = {"usuario_id": "INTEGER"}

    def _query(self, statement, **_):
        name = statement.split("`")[1].rsplit(".", 1)[1]

        if self.interrupt_on == name:
            raise ConnectionError("corte simulado")

        self.tables[name] = dict(migration.TABLES[name][0])
        self.executed.append(name)

        return mock.Mock(result=lambda: None)

    def describe(self, _client, table):
        return self.tables.get(table.rsplit(".", 1)[1])

    def run(self, apply=True):
        out = []

        with mock.patch.object(migration, "describe", self.describe):
            result = migration.run(self.client, apply, out=out.append, dataset=DATASET)

        return result, out

    def available(self):
        """Lo que la aplicacion detectaria: perfiles disponibles solo si existe `usuario_perfil`."""

        repo = base.FakeRepo(missing="usuario_perfil" not in self.tables)

        return UserProfileService(repo, base.FakeStorage(), base.FakeTitles()).available()


class MigrationOrder(unittest.TestCase):
    def test_el_orden_es_puestos_vista_y_perfil_al_final(self):
        self.assertEqual(list(migration.TABLES), ORDER)

        world = World()
        result, _ = world.run(apply=False)

        self.assertEqual([statement.split("`")[1].rsplit(".", 1)[1] for statement in result["statements"]], ORDER)
        self.assertEqual(world.executed, [])
        world.client.query.assert_not_called()

    def test_aplicar_crea_las_tres_en_orden_y_el_modulo_se_activa_al_final(self):
        world = World()
        result, out = world.run()

        self.assertEqual((world.executed, result["applied"]), (ORDER, True))
        self.assertIn("Creada: usuario_perfil", out)
        self.assertTrue(world.available())

    def test_el_orden_se_conserva_aunque_TABLES_se_reordene_por_error(self):
        shuffled = {name: migration.TABLES[name] for name in ("usuario_perfil", "usuario_vista", "puestos")}

        with mock.patch.object(migration, "TABLES", shuffled):
            world = World()
            world.run()

        self.assertEqual(world.executed[-1], "usuario_perfil")
        self.assertEqual(sorted(world.executed), sorted(ORDER))

    def test_solo_las_sentencias_son_create_if_not_exists(self):
        result, _ = World().run(apply=False)

        for statement in result["statements"]:
            self.assertRegex(statement, r"^CREATE TABLE IF NOT EXISTS ")
            self.assertNotRegex(statement, r"\b(DROP|ALTER|DELETE|INSERT|UPDATE|REPLACE)\b")


class Interruptions(unittest.TestCase):
    def test_un_corte_en_cada_etapa_nunca_deja_perfiles_disponibles_sin_puestos(self):
        for stage, created_before in (("puestos", []), ("usuario_vista", ["puestos"]), ("usuario_perfil", ["puestos", "usuario_vista"])):
            with self.subTest(stage):
                world = World(interrupt_on=stage)

                with self.assertRaises(ConnectionError):
                    world.run()

                self.assertEqual(world.executed, created_before)
                self.assertFalse(world.available())                       # la aplicacion sigue como hasta ahora
                self.assertTrue("usuario_perfil" not in world.tables or "puestos" in world.tables)

                world.interrupt_on = None
                result, _ = world.run()                                   # recuperacion: repetir

                self.assertEqual(world.executed, ORDER)                   # solo creo lo que faltaba, sin repetir lo hecho
                self.assertTrue(world.available())
                self.assertEqual(world.run()[0], {"statements": [], "applied": False})   # y una tercera vez no hace nada

    def test_reejecucion_con_todo_creado_no_ejecuta_nada(self):
        world = World(existing=ORDER)
        result, out = world.run()

        self.assertEqual((result, world.executed), ({"statements": [], "applied": False}, []))
        self.assertIn("Nada que hacer: las tablas ya existen con el esquema esperado.", out)
        world.client.query.assert_not_called()

    def test_esquema_distinto_aborta_sin_escribir(self):
        for wrong in ORDER:
            with self.subTest(wrong):
                world = World(wrong=wrong)

                with self.assertRaises(SystemExit):
                    world.run()

                self.assertEqual(world.executed, [])

    def test_no_se_crea_perfil_si_una_tabla_auxiliar_no_aparece(self):
        world = World()
        original = world.describe

        def vanishing(client, table):
            return None if table.endswith(".usuario_vista") and "usuario_vista" in world.executed else original(client, table)

        with mock.patch.object(migration, "describe", vanishing), self.assertRaises(SystemExit):
            migration.run(world.client, True, out=lambda *_: None, dataset=DATASET)

        self.assertNotIn("usuario_perfil", world.executed)
        self.assertFalse(world.available())

    def test_puestos_y_vista_activos_no_habilitan_el_perfil(self):
        world = World(existing=["puestos", "usuario_vista"])

        self.assertFalse(world.available())


class JobTitlesSeed(unittest.TestCase):
    def client(self, existing=(), schema=None):
        client = mock.Mock()
        client.list_rows.side_effect = lambda *_: [{"nombre": name} for name in client.existing]
        client.existing = list(existing)
        self.schema = schema if schema is not None else dict(seed.EXPECTED)

        def query(statement, job_config=None):
            params = {p.name: p.value for p in job_config.query_parameters}
            client.existing.append(params["nombre"])
            client.params.append(params)

            return mock.Mock(result=lambda: None)

        client.params = []
        client.query.side_effect = query

        return client

    def go(self, client, apply=True, **kwargs):
        with mock.patch.object(seed, "describe", lambda *_: self.schema):
            return seed.run(client, apply, out=lambda *_: None, dataset=DATASET, **kwargs)

    def test_la_propuesta_no_duplica_los_roles_de_acceso(self):
        roles = {"admin", "administrador", "editor", "viewer", "visualizador", "superadministrador", "super admin", "super_admin"}

        for title in seed.PROPOSED_TITLES:
            self.assertFalse(roles & set(seed.normalize(title).replace("de catálogos", "").split()) | ({seed.normalize(title)} & roles), title)

    def test_dry_run_lista_y_no_ejecuta(self):
        client = self.client()
        result = self.go(client, apply=False)

        self.assertEqual(result["missing"], list(seed.PROPOSED_TITLES))
        client.query.assert_not_called()

    def test_agrega_solo_lo_que_falta_y_repetir_no_duplica(self):
        client = self.client(existing=["analista DE CATÁLOGOS", "Coordinador  de catálogos"])   # mayusculas y espacios no cuentan
        first = self.go(client)

        self.assertEqual(first["missing"], ["Responsable de datos", "Gerente"])
        self.assertEqual(len(client.params), 2)

        second = self.go(client)

        self.assertEqual((second["missing"], second["applied"], len(client.params)), ([], False, 2))

    def test_identificador_determinista_y_actor_del_script(self):
        client = self.client()
        self.go(client)

        self.assertEqual({p["puesto_id"] for p in client.params}, {seed.title_id(t) for t in seed.PROPOSED_TITLES})
        self.assertEqual(seed.title_id("Analista de catálogos"), seed.title_id("  analista DE catálogos "))
        self.assertEqual({p["actor"] for p in client.params}, {seed.ACTOR})

    def test_la_sentencia_solo_inserta_con_el_bloqueo_de_la_aplicacion(self):
        statement = seed.insert_statement(DATASET)

        self.assertIn("DELETE FROM `p.d.puestos` WHERE FALSE", statement)
        self.assertIn("IF NOT EXISTS", statement)
        self.assertEqual(statement.count("INSERT INTO"), 1)
        self.assertNotRegex(statement, r"\b(DROP|ALTER|UPDATE|MERGE|TRUNCATE)\b")

    def test_sin_tabla_o_con_esquema_distinto_se_detiene(self):
        client = self.client()

        for schema in (None, {"puesto_id": "INTEGER"}):
            with self.subTest(schema), mock.patch.object(seed, "describe", lambda *_: schema), self.assertRaises(SystemExit):
                seed.run(client, True, out=lambda *_: None, dataset=DATASET)

        client.query.assert_not_called()

    def test_lista_invalida_se_detiene(self):
        client = self.client()

        for titles in (("A", "a"), ("",), ("x" * 81,), ("con\x07control",)):
            with self.subTest(titles), self.assertRaises(SystemExit):
                self.go(client, titles=titles)

        client.query.assert_not_called()

    def test_escribir_exige_confirmar_los_textos_y_el_entorno(self):
        with mock.patch.object(sys, "argv", ["seed_job_titles.py", "--apply", "--environment", "production"]), self.assertRaises(SystemExit) as caught:
            seed.main()

        self.assertIn("--confirm-approved-titles", str(caught.exception))

        with mock.patch.object(sys, "argv", ["seed_job_titles.py", "--apply", "--confirm-approved-titles"]), self.assertRaises(SystemExit) as caught:
            seed.main()

        self.assertIn("--environment production", str(caught.exception))

    def test_el_modo_dev_apunta_a_catalog_manager_dev(self):
        with mock.patch.object(sys, "argv", ["seed_job_titles.py", "--environment", "development"]), \
                mock.patch.object(seed, "token", return_value="t"), mock.patch("google.cloud.bigquery.Client"), mock.patch.object(seed, "run") as run:
            seed.main()

        self.assertEqual(run.call_args.kwargs["dataset"], "base-maestra-gn.catalog_manager_dev")


class FakeTitleRepo:
    def __init__(self):
        self.rows = []

    def list(self):
        return list(self.rows)

    def save(self, puesto_id, nombre, activo, actor_id):
        self.rows.append({"puesto_id": puesto_id, "nombre": nombre, "activo": activo})


class AltaDependsOnTitles(base.Audited):
    """El alta por pantalla ya exige puesto: con el catalogo vacio no se puede elegir ninguno; con uno activo, si."""

    def test_con_puestos_vacios_el_alta_se_rechaza_y_con_uno_activo_se_acepta(self):
        titles = JobTitleService(FakeTitleRepo())

        self.assertEqual(titles.list(), {"available": True, "data": []})
        self.assert_status(400, titles.require_active, "p-1")

        with mock.patch.object(base.audit_mod.audit_service, "event"):
            created = titles.create(base.ADMIN_A, "Analista de catálogos")

        puesto_id = created["data"][0]["puesto_id"]

        self.assertEqual(titles.require_active(puesto_id), puesto_id)

    def test_sin_la_tabla_la_lista_se_anuncia_no_disponible(self):
        repo = mock.Mock()
        repo.list.side_effect = NotFound("puestos")

        self.assertEqual(JobTitleService(repo).list(), {"available": False, "data": []})


class Registration(base.Registration):
    """Escenarios de alta con las pruebas de test_user_profile.Registration ya vigentes (heredadas) mas los de C1."""

    def test_foto_proporcionada_con_ftps_caido_crea_al_usuario_con_aviso_y_sin_referencia(self):
        self.profiles.storage.fail.add("upload")
        result = self.service.create_full_user(base.ADMIN_A, "nueva@grupogranauto.mx", **self.full())

        self.assertTrue(result["created"])
        self.assertTrue(any("fotografía" in warning for warning in result["avisos"]))
        self.assertIsNone(self.profiles.repo.rows["u-nueva"].get("foto"))
        self.assertEqual(self.profiles.storage.files, {})

    def test_alta_sin_foto_no_avisa_ni_toca_el_ftps_aunque_este_caido(self):
        self.profiles.storage.fail.update({"upload", "delete"})
        result = self.service.create_full_user(base.ADMIN_A, "nueva@grupogranauto.mx", **self.full(foto=None))

        self.assertEqual((result["created"], result["avisos"]), (True, []))
        self.assertIsNone(self.profiles.repo.rows["u-nueva"].get("foto"))

    def test_alta_sin_foto_y_sin_organizacion_con_ruta_valida_no_avisa(self):
        with mock.patch.object(self.profiles.repo, "user_organizations", return_value=[]):
            result = self.service.create_full_user(base.ADMIN_A, "nueva@grupogranauto.mx", **self.full(foto=None))

        self.assertEqual(result["avisos"], [])

    def test_la_foto_se_incorpora_despues_con_las_mismas_reglas(self):
        self.service.create_full_user(base.ADMIN_A, "nueva@grupogranauto.mx", **self.full(foto=None))
        self.service.update_user(base.ADMIN_A, "u-nueva", foto=base.data_url())

        reference = self.profiles.repo.rows["u-nueva"]["foto"]
        self.assertTrue(reference.startswith("Granauto/Usuarios/u-nueva/"))
        self.assertIn(reference, self.profiles.storage.files)

        for invalid in (base.data_url("JPEG", kind="jpeg"), "no-es-una-imagen"):
            with self.subTest(invalid[:12]), self.assertRaises(HTTPException) as caught:
                self.service.update_user(base.ADMIN_A, "u-nueva", foto=invalid)

            self.assertEqual(caught.exception.status_code, 400)

        self.assertEqual(self.profiles.repo.rows["u-nueva"]["foto"], reference)       # una foto invalida no cambia la actual

    def test_foto_invalida_en_el_alta_se_rechaza_antes_de_crear_nada(self):
        with self.assertRaises(HTTPException) as caught:
            self.service.create_full_user(base.ADMIN_A, "nueva@grupogranauto.mx", **self.full(foto=base.data_url("JPEG", kind="jpeg")))

        self.assertEqual(caught.exception.status_code, 400)
        self.assertNotIn("u-nueva", self.repo.users)

    def test_sin_organizacion_con_ruta_valida_el_alta_avisa_y_no_guarda_foto(self):
        with mock.patch.object(self.profiles.repo, "user_organizations", return_value=[]):
            result = self.service.create_full_user(base.ADMIN_A, "nueva@grupogranauto.mx", **self.full())

        self.assertTrue(any("fotografía" in warning for warning in result["avisos"]))
        self.assertIsNone(self.profiles.repo.rows["u-nueva"].get("foto"))

    def test_con_varias_organizaciones_la_foto_va_a_la_primera(self):
        organizations = [{"organizacion_id": base.ORG_A, "nombre": "A", "ruta_ftp_base": "/public_html/Fotos/Granauto/APV/"},
                         {"organizacion_id": base.ORG_B, "nombre": "B", "ruta_ftp_base": "/public_html/Fotos/Mena/APV/"}]

        with mock.patch.object(self.profiles.repo, "user_organizations", return_value=organizations):
            self.service.create_full_user(base.SUPER, "nueva@grupogranauto.mx", **self.full(
                accesos=[{"organizacion_id": base.ORG_A, "rol": "ADMIN"}, {"organizacion_id": base.ORG_B, "rol": "ADMIN"}]))

        self.assertTrue(self.profiles.repo.rows["u-nueva"]["foto"].startswith("Granauto/Usuarios/u-nueva/"))


class ExistingAccountsCompatibility(unittest.TestCase):
    """Con las tablas recien creadas (sin una sola fila) las cuentas actuales siguen funcionando: sin perfil todo es vacio, nada falla."""

    def test_cuentas_sin_fila_de_perfil(self):
        profiles = base.service()

        self.assertEqual(profiles.registered_summaries(["u-existente"]), {})
        self.assertIsNone(profiles.registered_name("u-existente"))
        self.assertTrue(profiles.available())

        profile = profiles.get(base.person(usuario_id="u-existente"))

        self.assertTrue(profile["available"])
        self.assertIsNone(profile["nombre_usuario"])
        self.assertIsNone(profile["puesto"])
        self.assertIsNone(profile["foto_version"])

    def test_foto_inexistente_es_404_y_no_503_con_la_tabla_migrada(self):
        profiles = base.service()

        self.assertIsNone(profiles.photo("u-existente"))

    def test_sin_tabla_sigue_como_hasta_ahora(self):
        profiles = base.service(missing=True)

        self.assertFalse(profiles.available())
        self.assertEqual(profiles.registered_summaries(["u1"]), {})

        with self.assertRaises(HTTPException) as caught:
            profiles.photo("u1")

        self.assertEqual(caught.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
