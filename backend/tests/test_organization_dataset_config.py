"""F-B.1 / D13: validacion ESTRICTA al escribir `proyecto_bigquery` y `dataset_catalogos` de organizaciones, COMPATIBLE al leer. Sin red.

    python -m unittest discover -s tests -p "test_organization_dataset_config.py" -v
"""

import inspect
import unittest
from unittest import mock

from fastapi import HTTPException

from test_catalog_dataset_selection import BARRIER, P, B, Job, World, code_of, row
from test_import_security import user
from test_rate_limit import api_routes

from app.routes import organizations as org_routes
from app.services import catalog_service as cs_mod
from app.services import organization_service as org_module
from app.services.audit_service import Outcome
from app.services.catalog_dataset_service import CatalogDatasetRejection, CatalogDatasetService, catalog_dataset_service
from app.utils.auth import require_super_admin

OID = "orgA"


class OrgWorld(World):
    """World + tabla `organizaciones` simulada: configuracion actual, INSERT y UPDATE registrados."""

    def __init__(self, current=(P, "raw_a"), **kwargs):
        super().__init__(**kwargs)
        self.current = current
        self.org_writes = []

    def query(self, sql, job_config=None):
        text = " ".join(sql.split())
        params = {p.name: p.value for p in (job_config.query_parameters if job_config else [])}

        if "FROM `" in text and ".organizaciones`" in text and text.startswith("SELECT proyecto_bigquery, dataset_catalogos"):
            return Job([{"proyecto_bigquery": self.current[0], "dataset_catalogos": self.current[1]}] if self.current else [])

        if ".organizaciones`" in text and text.startswith(("INSERT", "UPDATE")):
            self.org_writes.append((text.split()[0], params))
            job = Job()
            job.num_dml_affected_rows = 1

            return job

        return super().query(sql, job_config)


class Base(unittest.TestCase):
    def build(self, **kwargs):
        self.world = OrgWorld(**kwargs)

        for patcher in (
            mock.patch.object(catalog_dataset_service, "_client_provider", lambda: self.world),
            mock.patch.object(catalog_dataset_service, "_barrier_provider", lambda: BARRIER),
            mock.patch.object(org_module, "bigquery_service", mock.Mock(client=self.world)),
            mock.patch.object(org_module.OrganizationService, "_check_duplicates", lambda *a, **k: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def create(self, project=P, dataset="raw_a"):
        return org_module.organization_service.create_organization("Nueva", "NUEVA", project, dataset, None, None)

    def update(self, project=P, dataset="raw_a", nombre="Granauto"):
        return org_module.organization_service.update_organization(OID, nombre, "GRANAUTO", project, dataset, None, None)


class Create(Base):
    def setUp(self):
        self.build(current=None)

    def test_pareja_valida_inserta(self):
        self.create()
        self.assertEqual(len(self.world.org_writes), 1)
        self.assertEqual((self.world.org_writes[0][1]["proyecto_bigquery"], self.world.org_writes[0][1]["dataset_catalogos"]), (P, "raw_a"))

    def test_rechazos_sin_estado_parcial_y_con_codigo_estable(self):
        cases = [
            (("", "raw_a"), "CATALOG_DATASET_INVALID"),                  # proyecto vacio
            ((P, ""), "CATALOG_DATASET_INVALID"),                        # dataset vacio
            ((None, "raw_a"), "CATALOG_DATASET_INVALID"),                # ausentes
            ((P, None), "CATALOG_DATASET_INVALID"),
            ((P, "a b"), "CATALOG_DATASET_INVALID"),                     # dataset invalido
            ((P, "a.b"), "CATALOG_DATASET_INVALID"),
            (("PROYECTO MALO", "raw_a"), "CATALOG_DATASET_INVALID"),     # proyecto invalido
            ((5, "raw_a"), "CATALOG_DATASET_INVALID"),
            ((P, "catalog_manager"), "CATALOG_DATASET_NOT_ALLOWED"),     # prohibidos
            ((P, "catalog_manager_dev"), "CATALOG_DATASET_NOT_ALLOWED"),
            ((P, "catalog_manager_backups"), "CATALOG_DATASET_NOT_ALLOWED"),
            ((P, "raw_zzz"), "CATALOG_DATASET_NOT_ALLOWED"),             # fuera de la barrera
            (("otro-proyecto-x", "raw_a"), "CATALOG_DATASET_NOT_ALLOWED"),
        ]

        for (project, dataset), code in cases:
            with self.subTest(project=project, dataset=dataset):
                self.assertEqual(code_of(self.create, project, dataset)[:2], (400, code))

        self.assertEqual(self.world.org_writes, [], "ninguna fila insertada")
        self.assertEqual(self.world.dataset_calls, [], "la existencia solo se consulta tras pasar las validaciones locales")

    def test_inexistente_es_not_found_y_no_inserta(self):
        self.world.existing.discard("raw_a")
        self.assertEqual(code_of(self.create)[:2], (400, "CATALOG_DATASET_NOT_FOUND"))
        self.assertEqual(self.world.org_writes, [])

    def test_no_se_sincroniza_la_allowlist_al_crear(self):
        self.create()
        self.assertTrue(all("organization_catalog_datasets" not in sql for sql in [w[0] for w in self.world.org_writes]))
        self.assertEqual(self.world.writes, [])


class Update(Base):
    def setUp(self):
        self.build(current=(P, "raw_a"), allowlist=None)

    def final(self):
        params = self.world.org_writes[-1][1]

        return params["proyecto_bigquery"], params["dataset_catalogos"]

    def test_solo_dataset_conserva_el_proyecto_actual(self):
        self.update(project=None, dataset="raw_b")
        self.assertEqual(self.final(), (P, "raw_b"))

    def test_solo_proyecto_conserva_el_dataset_actual(self):
        self.world.current = ("otro-proyecto-x", "raw_a")
        self.update(project=P, dataset=None)
        self.assertEqual(self.final(), (P, "raw_a"))

    def test_ambos(self):
        self.update(project=P, dataset="raw_c")
        self.assertEqual(self.final(), (P, "raw_c"))

    def test_se_valida_el_estado_final_no_solo_lo_enviado(self):
        # proyecto actual valido + dataset nuevo prohibido; y proyecto nuevo fuera de la barrera + dataset actual
        self.assertEqual(code_of(self.update, None, "catalog_manager")[1], "CATALOG_DATASET_NOT_ALLOWED")
        self.assertEqual(code_of(self.update, "otro-proyecto-x", None)[1], "CATALOG_DATASET_NOT_ALLOWED")
        self.assertEqual(self.world.org_writes, [])

    def test_pareja_invalida_se_rechaza_sin_escribir(self):
        for project, dataset, code in ((P, "a b", "INVALID"), (P, "", "INVALID"), ("", "raw_b", "INVALID"), (P, "raw_zzz", "NOT_ALLOWED"), (P, "catalog_manager_backups", "NOT_ALLOWED")):
            with self.subTest(project=project, dataset=dataset):
                self.assertEqual(code_of(self.update, project, dataset)[1], f"CATALOG_DATASET_{code}")

        self.assertEqual(self.world.org_writes, [])

    def test_inexistente(self):
        self.world.existing.discard("raw_b")
        self.assertEqual(code_of(self.update, P, "raw_b")[1], "CATALOG_DATASET_NOT_FOUND")

    def test_organizacion_inexistente_es_404(self):
        self.world.current = None
        self.assertEqual(self._status(self.update), 404)

    def _status(self, func):
        try:
            func()
        except HTTPException as error:
            return error.status_code

        return None


class HistoricConfiguration(Base):
    """Una organizacion heredada fuera de la politica sigue siendo legible y editable sin tocar su configuracion BigQuery."""

    HISTORIC = ("proyecto heredado", "raw legacy")

    def setUp(self):
        self.build(current=self.HISTORIC, allowlist=None)

    def test_editar_campos_no_relacionados_con_la_misma_pareja_no_obliga_a_migrar(self):
        self.update(project=self.HISTORIC[0], dataset=self.HISTORIC[1], nombre="Otro nombre")
        self.assertEqual(self.world.org_writes[-1][1]["proyecto_bigquery"], self.HISTORIC[0])
        self.assertEqual(self.world.dataset_calls, [], "no se consulta BigQuery por una pareja sin cambios")

    def test_ausentes_conservan_la_historica_sin_validarla(self):
        self.update(project=None, dataset=None)
        self.assertEqual((self.world.org_writes[-1][1]["proyecto_bigquery"], self.world.org_writes[-1][1]["dataset_catalogos"]), self.HISTORIC)

    def test_modificar_la_configuracion_obliga_a_una_pareja_valida(self):
        self.assertEqual(code_of(self.update, self.HISTORIC[0], "raw_b")[1], "CATALOG_DATASET_INVALID")          # el proyecto historico sigue invalido
        self.assertEqual(code_of(self.update, P, "raw legacy")[1], "CATALOG_DATASET_INVALID")
        self.assertEqual(self.world.org_writes, [])
        self.update(project=P, dataset="raw_b")                                                                  # corregirla funciona
        self.assertEqual(self.world.org_writes[-1][1]["dataset_catalogos"], "raw_b")

    def test_leer_nunca_valida(self):
        self.assertNotIn("validate_organization_write", inspect.getsource(cs_mod.CatalogService.get_organization))
        self.assertEqual(inspect.getsource(org_routes).count("validate_organization_write"), 0, "las rutas no validan; solo el servicio de escritura")

        with mock.patch.object(catalog_dataset_service, "validate_organization_write", side_effect=AssertionError("validacion en lectura")):
            self.assertEqual(org_routes.list_catalog_datasets.__name__, "list_catalog_datasets")      # la lectura de opciones tampoco la invoca

    def test_la_politica_estricta_solo_se_invoca_desde_las_escrituras(self):
        users = [name for name in dir(org_module.OrganizationService) if not name.startswith("__") and "validate_organization_write" in inspect.getsource(getattr(org_module.OrganizationService, name))]
        self.assertEqual(sorted(users), ["create_organization", "update_organization"])


class AllowlistRelation(Base):
    """Casos A-D de la relacion organizacion <-> allowlist. La allowlist manda una vez migrada; el endpoint no sincroniza nada."""

    def test_a_sin_filas_la_organizacion_es_la_fuente_y_puede_cambiar(self):
        for allowlist in (None, [], [row(B, "raw_b", default=True)]):
            with self.subTest(allowlist=allowlist):
                self.build(current=(P, "raw_a"), allowlist=allowlist)
                self.update(project=P, dataset="raw_b")
                self.assertEqual(self.world.org_writes[-1][1]["dataset_catalogos"], "raw_b")

    def test_b_migrada_con_default_igual_se_acepta_la_misma_pareja(self):
        self.build(current=("p-hist", "x_hist"), allowlist=[row(OID, "raw_a", default=True)])
        self.update(project=P, dataset="raw_a")
        self.assertEqual(self.world.org_writes[-1][1]["dataset_catalogos"], "raw_a")

    def test_b_migrada_un_dataset_distinto_del_default_se_rechaza(self):
        self.build(current=(P, "raw_a"), allowlist=[row(OID, "raw_a", default=True)])
        self.assertEqual(code_of(self.update, P, "raw_b")[1], "CATALOG_DATASET_NOT_ALLOWED")
        self.assertEqual(self.world.org_writes, [])

    def test_c_varios_datasets_no_se_puede_divergir_del_default(self):
        self.build(current=(P, "raw_a"), allowlist=[row(OID, "raw_a", default=True), row(OID, "raw_b"), row(OID, "raw_c")])
        self.assertEqual(code_of(self.update, P, "raw_b")[1], "CATALOG_DATASET_NOT_ALLOWED")      # esta en la allowlist pero no es el default
        self.assertEqual(code_of(self.update, P, "raw_c")[1], "CATALOG_DATASET_NOT_ALLOWED")
        self.update(project=P, dataset="raw_a", nombre="Solo nombre")                              # sin cambios: sigue editable
        self.assertEqual(len(self.world.org_writes), 1)

    def test_c_cambio_de_default_en_la_allowlist_permite_alinear_la_organizacion(self):
        self.build(current=(P, "raw_a"), allowlist=[row(OID, "raw_a"), row(OID, "raw_b", default=True)])
        self.update(project=P, dataset="raw_b")
        self.assertEqual(self.world.org_writes[-1][1]["dataset_catalogos"], "raw_b")

    def test_d_valido_por_entorno_pero_fuera_de_la_allowlist_se_rechaza_si_hay_filas(self):
        self.build(current=(P, "raw_a"), allowlist=[row(OID, "raw_a", default=True)])
        self.assertEqual(code_of(self.update, P, "raw_c")[1], "CATALOG_DATASET_NOT_ALLOWED")

    def test_d_sin_filas_el_nuevo_dataset_valido_se_acepta(self):
        self.build(current=(P, "raw_a"), allowlist=None)
        self.update(project=P, dataset="raw_c")
        self.assertEqual(self.world.org_writes[-1][1]["dataset_catalogos"], "raw_c")

    def test_cambiar_el_proyecto_con_filas_se_rechaza(self):
        self.build(current=(P, "raw_a"), allowlist=[row(OID, "raw_a", default=True)])
        self.assertEqual(code_of(self.update, "otro-proyecto-x", "raw_a")[1], "CATALOG_DATASET_NOT_ALLOWED")

    def test_filas_inactivas_no_cuentan(self):
        self.build(current=(P, "raw_a"), allowlist=[row(OID, "raw_a", default=True, active=False)])
        self.update(project=P, dataset="raw_b")
        self.assertEqual(self.world.org_writes[-1][1]["dataset_catalogos"], "raw_b")

    def test_nunca_escribe_la_allowlist(self):
        self.build(current=(P, "raw_a"), allowlist=[row(OID, "raw_a", default=True), row(OID, "raw_b")])
        self.update(project=P, dataset="raw_a")
        self.assertEqual(self.world.writes, [], "ni una sola escritura fuera de organizaciones")
        self.assertTrue(all(w[0] in ("UPDATE", "INSERT") for w in self.world.org_writes))


class Routes(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.reject = None

        def create(**kwargs):
            if self.reject:
                raise CatalogDatasetRejection(self.reject)

            return {"status": "ok", "organizacion_id": "o9"}

        for patcher in (
            mock.patch.object(org_routes.organization_service, "create_organization", create),
            mock.patch.object(org_routes.organization_service, "update_organization", create),
            mock.patch.object(org_routes.audit_service, "event", lambda *a, **kw: self.events.append((a[1], kw))),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_solo_super_admin_puede_escribir_organizaciones(self):
        found = {}

        for route, deps in api_routes():
            if route.path in ("/organizations", "/organizations/{organization_id}") and set(route.methods) & {"POST", "PUT"}:
                found[tuple(sorted(route.methods))] = require_super_admin in [d.call for d in route.dependant.dependencies]

        self.assertEqual(found, {("POST",): True, ("PUT",): True})

    def test_rechazo_se_audita_rejected_con_codigo_actor_y_organizacion(self):
        self.reject = "CATALOG_DATASET_NOT_ALLOWED"
        actor = user(super_admin=True)

        with self.assertRaises(CatalogDatasetRejection):
            org_routes.update_organization("orgA", data={"nombre": "N", "codigo": "C", "proyecto_bigquery": P, "dataset_catalogos": "catalog_manager"}, current_user=actor)

        with self.assertRaises(CatalogDatasetRejection):
            org_routes.create_organization(data={"nombre": "N", "codigo": "C", "proyecto_bigquery": P, "dataset_catalogos": "catalog_manager"}, current_user=actor)

        (update_action, update), (create_action, create) = self.events
        self.assertEqual((update_action.value, create_action.value), ("UPDATE_ORGANIZATION", "CREATE_ORGANIZATION"))
        self.assertEqual((update["outcome"], update["status_code"], update["organization_id"]), (Outcome.REJECTED, 400, "orgA"))
        self.assertEqual(update["metadata"], {"code": "CATALOG_DATASET_NOT_ALLOWED"})
        self.assertIsNone(create["organization_id"])
        self.assertNotIn("catalog_manager", str(self.events), "ni el dataset ni listas completas")

    def test_campos_de_bigquery_ausentes_ya_no_son_un_500(self):
        org_routes.create_organization(data={"nombre": "N", "codigo": "C"}, current_user=user(super_admin=True))
        self.assertEqual(self.events[-1][0].value, "CREATE_ORGANIZATION")


class Existence(unittest.TestCase):
    def test_get_dataset_solo_despues_de_la_politica_local(self):
        world = OrgWorld(current=None)
        service = CatalogDatasetService(client_provider=lambda: world, barrier_provider=lambda: BARRIER)

        for project, dataset in ((P, "x y"), (P, "catalog_manager"), (P, "raw_zzz"), ("", "raw_a")):
            with self.assertRaises(CatalogDatasetRejection):
                service.validate_organization_write(None, project, dataset)

        self.assertEqual(world.dataset_calls, [])
        self.assertEqual(service.validate_organization_write(None, P, "raw_a"), (P, "raw_a"))
        self.assertEqual(world.dataset_calls, [f"{P}.raw_a"])


if __name__ == "__main__":
    unittest.main()
