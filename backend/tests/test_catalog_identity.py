"""Unicidad ATOMICA de la identidad de un catalogo (crear / reactivar): contrato en app/services/catalog_identity.py y docs/catalog-identity-uniqueness.md. Sin red.

    python -m unittest discover -s tests -p "test_catalog_identity.py" -v

Las pruebas concurrentes usan hilos REALES contra `IdentityWorld` (BigQuery simulado con la semantica transaccional MEDIDA en DEV): la garantia vive en el «almacenamiento» simulado, no en una lista ni en un
candado del servicio (hay una prueba de codigo fuente que lo exige). La prueba que demuestra la garantia con BigQuery de verdad es la de DEV (varios PROCESOS contra `catalog_manager_dev`).
"""

import inspect
import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import identity_script
from dataset_stub import legacy_dataset_resolution
from identity_world import CONCURRENT, IdentityWorld

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from google.api_core.exceptions import BadRequest

    from app.routes import catalogs as routes
    from app.services import catalog_identity as ci
    from app.services import catalog_service as mod
    from app.services.catalog_service import catalog_service

ORG = {"proyecto_bigquery": "p", "dataset_catalogos": "d"}
USER = {"usuario_id": "u-1", "email": "u@example.invalid", "is_super_admin": True, "roles": [], "catalog_grants": []}


def fast_pause(attempt):
    time.sleep(0.005 * attempt)


class Base(unittest.TestCase):
    def setUp(self):
        legacy_dataset_resolution(self)
        self.world = IdentityWorld()
        self.folder_calls = []
        self.fields = []

        def record_field(**kwargs):
            self.fields.append(kwargs)

            return {"status": "ok"}

        for patcher in (
            mock.patch.object(catalog_service, "get_organization", lambda org: dict(ORG)),
            mock.patch.object(mod.bigquery_service, "client", self.world),
            mock.patch.object(mod.CatalogService, "_pause_before_retry", staticmethod(fast_pause)),
            mock.patch.object(catalog_service, "create_catalog_field", record_field),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def create(self, organization_id="orgA", nombre="Vendedores", tabla="vendedores", **kwargs):
        return catalog_service.create_catalog(organization_id=organization_id, nombre=nombre, descripcion="", tabla_bigquery=tabla, user="u", **kwargs)

    def expect_conflict(self, code, **kwargs):
        with self.assertRaises(ci.CatalogIdentityConflict) as caught:
            self.create(**kwargs)

        self.assertEqual(caught.exception.code, code)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(set(caught.exception.detail), {"code", "message"})

        return caught.exception


class Contract(unittest.TestCase):
    """El texto del script: orden, predicados y lo que NO debe usar."""

    def test_el_script_de_crear_va_en_el_orden_control_fila_de_control_de_campos_comprobar_e_insertar_commit(self):
        script = ci.creation_script("p.d", "INSERT INTO `p.d.catalog_field_structure_control` (a) VALUES (@a)", "a, b", "@a, @b")
        positions = [script.index(token) for token in ("DECLARE conflict", "BEGIN TRANSACTION", "UPDATE `p.d.catalog_identity_control`", "catalog_field_structure_control", "INSERT INTO `p.d.catalogos`", "WHERE NOT EXISTS", ci.NAME_EXISTS_MARK, ci.TABLE_EXISTS_MARK, ci.PHYSICAL_TAKEN_MARK, "COMMIT TRANSACTION")]

        self.assertEqual(positions, sorted(positions))
        self.assertIn("WHERE scope = 'catalogs'", script)
        self.assertIn("@@row_count != 1", script)

    def test_la_comprobacion_NOT_EXISTS_solo_va_DESPUES_del_control_y_dentro_de_la_transaccion(self):
        script = ci.creation_script("p.d", "INSERT INTO c (a) VALUES (1)", "a", "@a")

        self.assertLess(script.index("UPDATE `p.d.catalog_identity_control`"), script.index("WHERE NOT EXISTS"))
        self.assertLess(script.index("BEGIN TRANSACTION"), script.index("WHERE NOT EXISTS"))
        self.assertLess(script.index("WHERE NOT EXISTS"), script.index("COMMIT TRANSACTION"))
        self.assertEqual(script.count("COMMIT TRANSACTION"), 1)

    def test_no_usa_los_mecanismos_refutados_en_dev(self):
        for script in (ci.creation_script("p.d", "INSERT INTO a (x) VALUES (1)", "x", "1"), ci.reactivation_script("p.d")):
            upper = script.upper()

            self.assertNotIn("MERGE", upper)
            self.assertNotIn("WHERE FALSE", upper)

        # Un `INSERT ... WHERE NOT EXISTS` SIN transaccion con control es el mecanismo defectuoso original: solo existe dentro del script de identidad.
        code = " ".join(line for line in inspect.getsource(mod.CatalogService.create_catalog).splitlines() if not line.strip().startswith("#"))

        self.assertNotIn("NOT EXISTS", code)

    def test_los_predicados_k1_k2_k3_tienen_los_valores_acordados(self):
        predicate = " ".join(ci.identity_predicate().split())

        self.assertIn("organizacion_id = @organizacion_id AND activo = TRUE AND (LOWER(nombre) = LOWER(@nombre) OR LOWER(tabla_bigquery) = LOWER(@tabla_bigquery))", predicate)       # K1, K2
        self.assertIn("proyecto_bigquery = @proyecto_bigquery AND dataset_bigquery = @dataset_bigquery AND LOWER(tabla_bigquery) = LOWER(@tabla_bigquery)", predicate)                 # K3
        self.assertNotIn("activo", predicate.split("OR (proyecto_bigquery")[1], "K3 considera activas e inactivas")

        classify = " ".join(ci.classify_sql("p.d").split())

        for mark in (ci.NAME_EXISTS_MARK, ci.TABLE_EXISTS_MARK, ci.PHYSICAL_TAKEN_MARK):
            self.assertIn(mark, classify)

        self.assertLess(classify.index(ci.NAME_EXISTS_MARK), classify.index(ci.TABLE_EXISTS_MARK))
        self.assertLess(classify.index(ci.TABLE_EXISTS_MARK), classify.index(ci.PHYSICAL_TAKEN_MARK))

    def test_reactivar_comprueba_nombre_y_tabla_contra_otros_activos_y_conserva_la_guarda_de_eliminacion(self):
        script = " ".join(ci.reactivation_script("p.d").split())

        self.assertIn("o.catalogo_id != t.catalogo_id AND o.activo = TRUE", script)
        self.assertIn("AND activo = FALSE AND borrado_estado IS NULL", script)
        self.assertIn("borrado_solicitado = FALSE, borrado_solicitado_por = NULL", script)

    def test_el_servicio_no_usa_candados_ni_estado_compartido_para_la_garantia(self):
        for source in (inspect.getsource(ci), inspect.getsource(mod.CatalogService.create_catalog), inspect.getsource(mod.CatalogService._run_identity_transaction), inspect.getsource(mod.CatalogService.reactivate_catalog)):
            for forbidden in ("threading", "Lock(", "RLock", "Semaphore", "multiprocessing", "global "):
                self.assertNotIn(forbidden, source, forbidden)

    def test_la_consulta_previa_no_es_la_garantia_el_insert_va_siempre_dentro_del_script(self):
        source = inspect.getsource(mod.CatalogService.create_catalog)

        self.assertIn("catalog_identity.creation_script", source)
        self.assertNotIn("INSERT INTO `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos`", source, "la fila principal ya no se envia suelta")
        self.assertEqual(source.count("bigquery_service.client.query("), 1, "la unica lectura directa es el precheck; las escrituras pasan por _run_identity_transaction")

    def test_errores_estables_y_clasificacion(self):
        self.assertEqual(ci.code_from_error(BadRequest("x CATALOG_NAME_EXISTS y")), ci.CODE_NAME_EXISTS)
        self.assertEqual(ci.code_from_error(BadRequest("catalog_physical_table_taken")), ci.CODE_PHYSICAL_TAKEN)
        self.assertIsNone(ci.code_from_error(BadRequest("otra cosa")))
        self.assertTrue(ci.is_serialization_abort(BadRequest(CONCURRENT)))
        self.assertTrue(ci.is_serialization_abort(BadRequest("Could not serialize access to table")))
        self.assertFalse(ci.is_serialization_abort(BadRequest("syntax error")))
        self.assertEqual(ci.conflict(ci.CODE_BUSY).status_code, 409)
        self.assertEqual(ci.conflict(ci.CODE_CONTROL_MISSING).status_code, 500)

    def test_el_mensaje_de_la_tabla_fisica_no_revela_la_organizacion_ni_el_catalogo_que_la_ocupa(self):
        message = ci.conflict(ci.CODE_PHYSICAL_TAKEN, "Secreto", "tabla_x").detail["message"]

        self.assertNotIn("Secreto", message)
        self.assertNotIn("orgB", message)

    def test_clasificacion_del_precheck_en_orden_k1_k2_k3(self):
        rows = [{"organizacion_id": "orgA", "nombre": "x", "tabla_bigquery": "T1", "proyecto_bigquery": "p", "dataset_bigquery": "d", "activo": True}]

        self.assertEqual(ci.classify_precheck_rows(rows, "orgA", "X", "otra", "p", "d"), ci.CODE_NAME_EXISTS)
        self.assertEqual(ci.classify_precheck_rows(rows, "orgA", "y", "t1", "p", "d"), ci.CODE_TABLE_EXISTS)
        self.assertEqual(ci.classify_precheck_rows(rows, "orgB", "y", "t1", "p", "d"), ci.CODE_PHYSICAL_TAKEN)
        self.assertIsNone(ci.classify_precheck_rows(rows, "orgB", "y", "t1", "p", "otro"))
        self.assertIsNone(ci.classify_precheck_rows([dict(rows[0], activo=False)], "orgA", "x", "t1", "p", "otro"))


class SequentialCreation(Base):
    def test_creacion_normal(self):
        result = self.create()

        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(self.world.rows), 1)
        self.assertIn(result["catalogo_id"], self.world.field_controls)
        self.assertEqual(self.world.scripts, 1)

    def test_duplicado_secuencial_por_nombre_error_estable(self):
        self.create()
        error = self.expect_conflict(ci.CODE_NAME_EXISTS, tabla="otra")

        self.assertIn("Vendedores", error.detail["message"])
        self.assertEqual(len(self.world.rows), 1)

    def test_el_nombre_se_compara_sin_distinguir_mayusculas(self):
        self.create()
        self.expect_conflict(ci.CODE_NAME_EXISTS, nombre="VENDEDORES", tabla="otra")

    def test_duplicado_secuencial_por_tabla(self):
        self.create()
        self.expect_conflict(ci.CODE_TABLE_EXISTS, nombre="Otro nombre")

    def test_la_misma_tabla_fisica_en_otra_organizacion_se_rechaza(self):
        self.create(organizacion="x") if False else self.create()
        self.expect_conflict(ci.CODE_PHYSICAL_TAKEN, organization_id="orgB", nombre="Otro")

        self.assertEqual(len(self.world.rows), 1)

    def test_otro_dataset_con_la_misma_tabla_no_choca_fuera_de_la_organizacion(self):
        self.create()
        self.world.add(organizacion_id="orgB", nombre="Otro", tabla_bigquery="vendedores", dataset_bigquery="otro_dataset")

        self.assertEqual(len(self.world.rows), 2)

    def test_un_catalogo_inactivo_libera_nombre_y_tabla_de_su_organizacion_pero_no_su_tabla_fisica(self):
        self.world.add(catalogo_id="viejo", nombre="Vendedores", tabla_bigquery="vendedores", activo=False)

        self.expect_conflict(ci.CODE_PHYSICAL_TAKEN)                                   # sigue ocupando la tabla fisica (misma org, mismo dataset)

        self.create(nombre="Vendedores", tabla="vendedores_2")                          # el NOMBRE si se libera

        self.assertEqual(len(self.world.committed(activo=True)), 1)

    def test_un_catalogo_con_eliminacion_pendiente_o_en_curso_sigue_ocupando_su_identidad(self):
        self.world.add(catalogo_id="x", nombre="Borrandose", tabla_bigquery="borrandose", activo=False, borrado_solicitado=True, borrado_estado="deleting")

        self.expect_conflict(ci.CODE_PHYSICAL_TAKEN, nombre="Nuevo", tabla="borrandose")

    def test_una_peticion_perdedora_no_crea_nada_ni_deja_fila_de_control(self):
        self.create()
        controls = set(self.world.field_controls)

        self.expect_conflict(ci.CODE_NAME_EXISTS, tabla="otra")

        self.assertEqual(self.world.field_controls, controls)
        self.assertEqual(self.fields, [])

    def test_el_precheck_corta_antes_de_tocar_la_carpeta_ni_la_transaccion(self):
        self.create()
        scripts = self.world.scripts

        with mock.patch.object(mod.catalog_folder_service, "prepare") as prepare:
            self.expect_conflict(ci.CODE_NAME_EXISTS, tabla="otra", permite_imagenes=True, carpeta_imagenes="Fotos")

        prepare.assert_not_called()
        self.assertEqual(self.world.scripts, scripts)


class RetryAndErrors(Base):
    def test_un_aborto_concurrente_se_reintenta_y_la_creacion_termina(self):
        injected = []

        def once():
            if not injected:
                injected.append(1)
                self.world.script_error = BadRequest(CONCURRENT)

                raise BadRequest(CONCURRENT)

        # primer intento: BigQuery aborta; el segundo ya no (la excepcion inyectada se retira tras el primer uso)
        original = self.world._transaction
        state = {"n": 0}

        def flaky(sql, params):
            state["n"] += 1

            if state["n"] == 1:
                raise BadRequest(CONCURRENT)

            return original(sql, params)

        with mock.patch.object(self.world, "_transaction", flaky):
            result = self.create()

        self.assertEqual(state["n"], 2)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(self.world.rows), 1)

    def test_si_el_aborto_persiste_se_agotan_los_intentos_y_el_error_es_estable(self):
        with mock.patch.object(self.world, "_transaction", side_effect=BadRequest(CONCURRENT)) as transaction:
            error = self.expect_conflict(ci.CODE_BUSY)

        self.assertEqual(transaction.call_count, mod.CatalogService.IDENTITY_MAX_ATTEMPTS)
        self.assertEqual(self.world.rows, [])
        self.assertIn("Intenta de nuevo", error.detail["message"])

    def test_antes_de_reintentar_la_lectura_previa_corta_a_quien_ya_tiene_la_identidad_tomada(self):
        def abort_and_let_winner_commit(sql, params):
            self.world.add(catalogo_id="ganador", nombre="Vendedores", tabla_bigquery="vendedores")

            raise BadRequest(CONCURRENT)

        with mock.patch.object(self.world, "_transaction", side_effect=abort_and_let_winner_commit) as transaction:
            self.expect_conflict(ci.CODE_NAME_EXISTS)

        self.assertEqual(transaction.call_count, 1, "no hay reintentos inutiles: la identidad ya esta tomada")

    def test_un_error_que_no_es_de_identidad_ni_de_serializacion_se_propaga_igual(self):
        with mock.patch.object(self.world, "_transaction", side_effect=BadRequest("syntax error en otra cosa")):
            with self.assertRaises(BadRequest):
                self.create()

    def test_sin_fila_de_control_no_se_escribe_nada_y_el_error_es_500_estable(self):
        self.world.control_rows = 0

        with self.assertLogs("app.services.catalog_service", level="ERROR") as logs:
            with self.assertRaises(ci.CatalogIdentityConflict) as caught:
                self.create()

        self.assertEqual(caught.exception.status_code, 500)
        self.assertEqual(caught.exception.code, ci.CODE_CONTROL_MISSING)
        self.assertEqual(self.world.rows, [])
        self.assertIn("catalog_identity_control", logs.output[0])

    def test_una_fila_de_control_duplicada_tambien_falla_cerrada(self):
        self.world.control_rows = 2

        with self.assertRaises(ci.CatalogIdentityConflict) as caught:
            self.create()

        self.assertEqual(caught.exception.code, ci.CODE_CONTROL_MISSING)
        self.assertEqual(self.world.rows, [])

    def test_un_fallo_inesperado_dentro_de_la_transaccion_no_deja_metadata_a_medias(self):
        self.world.script_error = BadRequest("fallo de BigQuery tras tomar el control")

        with self.assertRaises(BadRequest):
            self.create()

        self.assertEqual(self.world.rows, [])
        self.assertEqual(self.world.field_controls, set())
        self.assertFalse(self.world.control_open, "el control se libera siempre")

    def test_tras_un_fallo_el_siguiente_intento_funciona_el_control_no_queda_tomado(self):
        self.world.script_error = BadRequest("boom")

        with self.assertRaises(BadRequest):
            self.create()

        self.world.script_error = None

        self.assertEqual(self.create()["status"], "ok")

    def test_reintento_de_la_misma_operacion_tras_exito_devuelve_el_mismo_error_estable(self):
        self.create()

        for _ in range(3):
            self.expect_conflict(ci.CODE_NAME_EXISTS, tabla="otra")

        self.assertEqual(len(self.world.rows), 1)


class Compensation(Base):
    def folder(self, created=True):
        plan = SimpleNamespace(reference="Fotos/", public_url=None, created=created, name="Fotos")
        patchers = [
            mock.patch.object(mod.catalog_folder_service, "prepare", lambda organization, name, rows: plan),
            mock.patch.object(mod.catalog_folder_service, "rollback", mock.Mock(return_value=True)),
        ]

        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

        return plan

    def test_si_falla_la_transaccion_la_carpeta_creada_por_esta_operacion_se_retira(self):
        self.folder()
        self.world.script_error = BadRequest("boom")

        with self.assertRaises(BadRequest):
            self.create(permite_imagenes=True, carpeta_imagenes="Fotos")

        mod.catalog_folder_service.rollback.assert_called_once()

    def test_si_pierde_la_carrera_y_el_ganador_usa_la_misma_carpeta_NO_se_retira(self):
        self.folder()

        def winner_commits_with_same_folder():
            self.world.commit_row(catalogo_id="ganador", nombre="Vendedores", tabla_bigquery="vendedores", permite_imagenes=True, ruta_imagenes="Fotos/")

        # el perdedor paso el precheck (no habia nada), el ganador confirma despues, y su transaccion aborta
        self.world.hooks["after_snapshot"] = winner_commits_with_same_folder

        with mock.patch.object(mod.CatalogService, "_pause_before_retry", staticmethod(lambda attempt: None)):
            with self.assertRaises(ci.CatalogIdentityConflict):
                self.create(permite_imagenes=True, carpeta_imagenes="Fotos")

        mod.catalog_folder_service.rollback.assert_not_called()

    def test_si_la_carpeta_ya_existia_nunca_se_retira_y_si_falla_la_comprobacion_tampoco(self):
        self.folder(created=False)
        self.world.script_error = BadRequest("boom")

        with self.assertRaises(BadRequest):
            self.create(permite_imagenes=True, carpeta_imagenes="Fotos")

        # Segunda creacion: la lectura previa de carpetas (para `prepare`) funciona, pero la comprobacion de la compensacion falla -> es mas seguro DEJAR la carpeta vacia.
        self.folder()
        self.world.script_error = BadRequest("boom")

        with mock.patch.object(catalog_service, "_image_catalogs", side_effect=[[], RuntimeError("sin red")]):
            with self.assertLogs("app.services.catalog_service", level="WARNING"):
                with self.assertRaises(BadRequest):
                    self.create(permite_imagenes=True, carpeta_imagenes="Fotos", nombre="Otro", tabla="otra")

        mod.catalog_folder_service.rollback.assert_not_called()

    def test_si_fallan_los_campos_por_defecto_se_retira_el_catalogo_recien_creado_y_la_carpeta(self):
        self.folder()

        def boom(**kwargs):
            raise BadRequest("fallo al crear el campo de imagen")

        with mock.patch.object(catalog_service, "create_catalog_field", boom):
            with self.assertRaises(BadRequest):
                self.create(permite_imagenes=True, carpeta_imagenes="Fotos")

        self.assertEqual(self.world.rows, [], "sin catalogo huerfano")
        self.assertEqual(self.world.field_controls, set())
        mod.catalog_folder_service.rollback.assert_called_once()

    def test_si_la_compensacion_tambien_falla_se_registra_y_se_propaga_el_error_original(self):
        self.folder()
        self.world.delete_fail = True

        def boom(**kwargs):
            raise BadRequest("error original")

        with mock.patch.object(catalog_service, "create_catalog_field", boom):
            with self.assertLogs("app.services.catalog_service", level="ERROR"):
                with self.assertRaises(BadRequest) as caught:
                    self.create(permite_imagenes=True, carpeta_imagenes="Fotos")

        self.assertIn("error original", str(caught.exception))


class Reactivation(Base):
    def setUp(self):
        super().setUp()
        self.world.add(catalogo_id="viejo", nombre="Vendedores", tabla_bigquery="vendedores", activo=False, borrado_solicitado=True)

    def reactivate(self, catalog_id="viejo"):
        with mock.patch.object(catalog_service, "_assert_not_deleting", lambda cid: None), mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: next((r for r in self.world.rows if r["catalogo_id"] == cid), None)):
            return catalog_service.reactivate_catalog(catalog_id)

    def test_reactiva_y_limpia_la_solicitud(self):
        self.assertEqual(self.reactivate()["status"], "ok")

        row = self.world.committed(catalogo_id="viejo")[0]

        self.assertTrue(row["activo"])
        self.assertFalse(row["borrado_solicitado"])

    def test_no_reactiva_si_otro_catalogo_activo_ya_usa_el_nombre(self):
        self.world.add(catalogo_id="nuevo", nombre="vendedores", tabla_bigquery="otra", activo=True, dataset_bigquery="otro")

        with self.assertRaises(ci.CatalogIdentityConflict) as caught:
            self.reactivate()

        self.assertEqual(caught.exception.code, ci.CODE_NAME_EXISTS)
        self.assertIn("Vendedores", caught.exception.detail["message"])
        self.assertFalse(self.world.committed(catalogo_id="viejo")[0]["activo"])

    def test_no_reactiva_si_otro_catalogo_activo_ya_usa_la_tabla(self):
        self.world.add(catalogo_id="nuevo", nombre="Otro", tabla_bigquery="VENDEDORES", activo=True, dataset_bigquery="otro")

        with self.assertRaises(ci.CatalogIdentityConflict) as caught:
            self.reactivate()

        self.assertEqual(caught.exception.code, ci.CODE_TABLE_EXISTS)

    def test_un_catalogo_inexistente_o_ya_activo_sigue_siendo_404(self):
        for catalog_id in ("no-existe",):
            with self.assertRaises(HTTPException) as caught:
                self.reactivate(catalog_id)

            self.assertEqual(caught.exception.status_code, 404)

        self.reactivate()

        with self.assertRaises(HTTPException) as caught:
            self.reactivate()

        self.assertEqual(caught.exception.status_code, 404)

    def test_reactivar_y_crear_a_la_vez_nunca_dejan_dos_activos_con_el_mismo_nombre(self):
        for attempt in range(25):
            world = IdentityWorld(seed=attempt, pause=0.004)
            world.add(catalogo_id="viejo", nombre="Vendedores", tabla_bigquery="vendedores", activo=False, dataset_bigquery="otro")
            outcomes = []

            def reactivate():
                try:
                    with mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: world.rows[0]):
                        catalog_service.reactivate_catalog("viejo")

                    outcomes.append("reactivated")
                except HTTPException as error:
                    outcomes.append(error.status_code)

            def create():
                try:
                    catalog_service.create_catalog(organization_id="orgA", nombre="Vendedores", descripcion="", tabla_bigquery="vendedores2", user="u")
                    outcomes.append("created")
                except HTTPException as error:
                    outcomes.append(error.status_code)

            with mock.patch.object(mod.bigquery_service, "client", world), mock.patch.object(catalog_service, "_assert_not_deleting", lambda cid: None):
                threads = [threading.Thread(target=reactivate), threading.Thread(target=create)]

                for t in threads:
                    t.start()

                for t in threads:
                    t.join()

            active = [r for r in world.rows if r["activo"] and r["nombre"].lower() == "vendedores"]

            self.assertLessEqual(len(active), 1, f"intento {attempt}: {outcomes}")


class ConcurrentCreation(Base):
    """N hilos a la vez contra el MISMO almacenamiento. Resultado exigido: 1 exito, N-1 conflictos 409 estables, 1 fila, 1 fila de control, 0 residuos."""

    def run_threads(self, count, identities, repeat_seed=0):
        world = IdentityWorld(seed=repeat_seed, pause=0.003)
        barrier = threading.Barrier(count)
        results = [None] * count

        def worker(index):
            organization_id, nombre, tabla = identities[index]
            barrier.wait()

            try:
                results[index] = ("OK", catalog_service.create_catalog(organization_id=organization_id, nombre=nombre, descripcion="", tabla_bigquery=tabla, user=f"u{index}"))
            except ci.CatalogIdentityConflict as error:
                results[index] = ("CONFLICT", error)
            except Exception as error:  # noqa: BLE001
                results[index] = ("EXC", error)

        with mock.patch.object(mod.bigquery_service, "client", world):
            threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]

            for t in threads:
                t.start()

            for t in threads:
                t.join(timeout=60)

        return world, results

    def assert_single_winner(self, world, results, count):
        outcomes = [r[0] for r in results]

        self.assertEqual(outcomes.count("EXC"), 0, [r[1] for r in results if r[0] == "EXC"])
        self.assertEqual(outcomes.count("OK"), 1, outcomes)
        self.assertEqual(outcomes.count("CONFLICT"), count - 1)
        self.assertEqual(len(world.rows), 1, "exactamente 1 metadata")
        self.assertEqual(len(world.field_controls), 1, "exactamente 1 fila de control de campos")

        winner = next(r[1] for r in results if r[0] == "OK")

        self.assertEqual(world.rows[0]["catalogo_id"], winner["catalogo_id"])

        for kind, error in results:
            if kind == "CONFLICT":
                self.assertIn(error.code, (ci.CODE_NAME_EXISTS, ci.CODE_TABLE_EXISTS, ci.CODE_PHYSICAL_TAKEN, ci.CODE_BUSY))
                self.assertEqual(error.status_code, 409)

    def test_la_misma_identidad_n_2_5_10_repetido(self):
        for count in (2, 5, 10):
            for seed in range(20):
                with self.subTest(n=count, seed=seed):
                    world, results = self.run_threads(count, [("orgA", "Vendedores", "vendedores")] * count, seed)

                    self.assert_single_winner(world, results, count)

    def test_mismo_nombre_con_tablas_distintas_solo_uno_gana(self):
        for count in (2, 5, 10):
            for seed in range(10):
                with self.subTest(n=count, seed=seed):
                    world, results = self.run_threads(count, [("orgA", "Vendedores", f"tabla_{i}") for i in range(count)], seed)

                    self.assert_single_winner(world, results, count)

    def test_misma_tabla_con_nombres_distintos_solo_uno_gana(self):
        for count in (2, 5, 10):
            for seed in range(10):
                with self.subTest(n=count, seed=seed):
                    world, results = self.run_threads(count, [("orgA", f"Nombre {i}", "vendedores") for i in range(count)], seed)

                    self.assert_single_winner(world, results, count)

    def test_la_misma_tabla_fisica_desde_organizaciones_distintas_solo_una_gana(self):
        for count in (2, 5, 10):
            for seed in range(10):
                with self.subTest(n=count, seed=seed):
                    world, results = self.run_threads(count, [(f"org{i}", f"Nombre {i}", "vendedores") for i in range(count)], seed)

                    self.assert_single_winner(world, results, count)

    def test_identidades_distintas_nunca_se_pisan_y_ninguna_peticion_legitima_falla_con_otro_error(self):
        for count in (2, 5, 10):
            for seed in range(8):
                with self.subTest(n=count, seed=seed):
                    world, results = self.run_threads(count, [("orgA", f"Nombre {i}", f"tabla_{i}") for i in range(count)], seed)

                    outcomes = [r[0] for r in results]

                    self.assertEqual(outcomes.count("EXC"), 0)
                    self.assertGreaterEqual(outcomes.count("OK"), 1)
                    self.assertEqual(len(world.rows), outcomes.count("OK"))
                    self.assertEqual(len({r["tabla_bigquery"] for r in world.rows}), len(world.rows))

                    for kind, error in results:
                        if kind == "CONFLICT":
                            self.assertEqual(error.code, ci.CODE_BUSY, "con identidades distintas el unico rechazo posible es 'ocupado, reintenta'")

    def test_la_garantia_no_depende_del_orden_de_llegada_se_repite_con_muchas_semillas(self):
        for seed in range(60):
            world, results = self.run_threads(5, [("orgA", "Vendedores", "vendedores")] * 5, 1000 + seed)

            self.assert_single_winner(world, results, 5)

    def test_con_aborts_reales_del_almacenamiento_hay_reintentos_y_aun_asi_un_solo_ganador(self):
        aborts = 0

        for seed in range(15):
            world, results = self.run_threads(10, [("orgA", "Vendedores", "vendedores")] * 10, 2000 + seed)
            aborts += world.aborts

            self.assert_single_winner(world, results, 10)

        self.assertGreater(aborts, 0, "el modelo debe haber producido abortos (si no, la prueba no ejercita la carrera)")


class RouteAudit(Base):
    """La ruta audita UN exito; los perdedores no generan evento de exito."""

    def setUp(self):
        super().setUp()
        self.events = []
        self.lock = threading.Lock()                         # solo protege la lista de la PRUEBA

        def event(actor, action, **details):
            with self.lock:
                self.events.append((getattr(action, "value", action), details.get("catalog_id")))

            return True

        patcher = mock.patch.object(routes.audit_service, "event", event)
        patcher.start()
        self.addCleanup(patcher.stop)

        auth = mock.patch.object(routes, "authorize_organization", lambda *a, **k: None)
        auth.start()
        self.addCleanup(auth.stop)

    def call(self, nombre="Vendedores"):
        return routes.create_catalog(data={"organizacion_id": "orgA", "nombre": nombre, "tabla_bigquery": "vendedores"}, current_user=dict(USER))

    def test_un_exito_genera_un_evento_y_los_duplicados_secuenciales_ninguno(self):
        self.call()

        with self.assertRaises(ci.CatalogIdentityConflict):
            self.call()

        self.assertEqual([action for action, _ in self.events], ["CREATE_CATALOG"])

    def test_cinco_peticiones_simultaneas_por_la_ruta_generan_un_solo_evento_de_exito(self):
        for seed in range(10):
            self.events.clear()
            world = IdentityWorld(seed=seed, pause=0.003)
            barrier = threading.Barrier(5)
            outcomes = []

            def worker():
                barrier.wait()

                try:
                    self.call()
                    outcomes.append("OK")
                except ci.CatalogIdentityConflict:
                    outcomes.append("CONFLICT")

            with mock.patch.object(mod.bigquery_service, "client", world):
                threads = [threading.Thread(target=worker) for _ in range(5)]

                for t in threads:
                    t.start()

                for t in threads:
                    t.join(timeout=60)

            self.assertEqual(outcomes.count("OK"), 1, outcomes)
            self.assertEqual(len(self.events), 1, self.events)
            self.assertEqual(len(world.rows), 1)


class IdentityScriptHelper(unittest.TestCase):
    def test_los_dobles_antiguos_reciben_las_escrituras_del_script_en_orden(self):
        script = ci.creation_script("p.d", "INSERT INTO `p.d.catalog_field_structure_control` (catalogo_id, version, updated_at) VALUES (@catalogo_id, 0, CURRENT_TIMESTAMP())", "a", "@a")
        statements = identity_script.writes(script)

        self.assertEqual(len(statements), 2)
        self.assertIn("catalog_field_structure_control", statements[0])
        self.assertTrue(statements[1].startswith("INSERT INTO `p.d.catalogos`"))
        self.assertIn("WHERE NOT EXISTS", statements[1])


if __name__ == "__main__":
    unittest.main()
