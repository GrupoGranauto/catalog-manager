"""Eliminacion definitiva de catalogos CON historial por vigencia (correccion de VIGENCIA-RELEASE-0): `approve_permanent_deletion` debe retirar tambien la vista `__actual` (antes quedaba huerfana).

Orden de dependencia: `__actual` -> `__calc` -> tabla. Cada vista se elimina solo si es PROPIA (etiquetas) y su ausencia no es un error. El flujo de solicitud, los cuatro ojos y los permisos NO cambian. BigQuery
SIMULADO (reutiliza el doble de test_catalog_deletion); nada toca GCP real.

    python -m unittest discover -s tests -p "test_vigencia_delete.py" -v
"""

import unittest
from unittest import mock

from fastapi import HTTPException
from google.api_core.exceptions import NotFound

from app.services import actual_view, calculated_view
from app.services import catalog_service as mod
from app.services.catalog_service import DELETE_STATE_DELETING, CatalogIntegrityRejection, catalog_service
from test_catalog_deletion import CAT, GOOD, OTHER, REF, Base, Table, World

ACTUAL_REF = f"{REF}__actual"
CALC_REF = f"{REF}__calc"
ACTUAL_LABELS = {**GOOD, actual_view.RESOURCE_TYPE_LABEL: actual_view.RESOURCE_TYPE_ACTUAL}
CALC_LABELS = {**GOOD, calculated_view.RESOURCE_TYPE_LABEL: calculated_view.RESOURCE_TYPE_VIEW}


class ViewWorld(World):
    """Doble con registro de CADA `delete_table` (ref) y tablas/vistas por referencia."""

    def __init__(self, historic=True, calc=False, actual=True):
        super().__init__()
        self.deleted = []
        self.row["modo_vigencia"] = "historico" if historic else None

        if actual:
            self.tables[ACTUAL_REF] = Table(ACTUAL_LABELS)

        if calc:
            self.tables[CALC_REF] = Table(CALC_LABELS)

    def delete_table(self, ref, not_found_ok=False):
        self.calls.append(f"delete_table:{ref}")
        self.maybe_fail(f"delete_table:{ref}")

        if ref not in self.tables:
            if not_found_ok:
                return

            raise NotFound(ref)

        self.deleted.append(ref)
        del self.tables[ref]


class ViewBase(Base):
    historic, calc, actual, calc_flag = True, False, True, False

    def setUp(self):
        super().setUp()
        self.w = ViewWorld(self.historic, self.calc, self.actual)
        patchers = [
            mock.patch.object(mod.bigquery_service, "client", self.w),
            mock.patch.object(mod, "calculated_fields_enabled", lambda: self.calc_flag),
        ]

        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def drops(self):
        return [c.split(":", 1)[1] for c in self.w.calls if c.startswith("delete_table:")]


class HistoricWithoutCalculated(ViewBase):
    def test_elimina_actual_y_luego_la_tabla(self):
        result = self.approve()

        self.assertEqual(self.drops(), [ACTUAL_REF, REF])
        self.assertEqual(self.w.tables, {})
        self.assertTrue(result["table_dropped"])
        self.assertIsNone(self.w.row)
        self.assertEqual(self.w.campos, [])

    def test_la_fila_principal_sigue_siendo_lo_ultimo(self):
        self.approve()

        self.assertEqual(self.w.calls[-1], "delete_parent")
        self.assertLess(self.w.calls.index(f"delete_table:{ACTUAL_REF}"), self.w.calls.index("delete_parent"))


class HistoricWithCalculated(ViewBase):
    calc, calc_flag = True, True

    def test_orden_actual_calc_tabla(self):
        self.approve()

        self.assertEqual(self.drops(), [ACTUAL_REF, CALC_REF, REF])
        self.assertEqual(self.w.tables, {})
        self.assertIsNone(self.w.row)

    def test_con_la_funcion_apagada_actual_se_elimina_igual_y_calc_no_se_toca(self):
        self.calc_flag = False
        self.approve()

        self.assertEqual(self.drops(), [ACTUAL_REF, REF])
        self.assertIn(CALC_REF, self.w.tables)


class NormalCatalogsUnchanged(ViewBase):
    historic, actual = False, False

    def test_normal_sin_calculados_comportamiento_de_siempre(self):
        self.approve()

        self.assertEqual(self.drops(), [REF])
        self.assertEqual(self.w.calls, ["get_table", "get_table", "set_state:DELETING", "get_table", f"delete_table:{REF}", "set_state:TABLE_DELETED", "delete_children", "delete_parent"],
                         "un catalogo normal no consulta ni intenta eliminar `__actual`")

    def test_normal_con_calculados_elimina_calc_y_tabla(self):
        self.w.tables[CALC_REF] = Table(CALC_LABELS)
        self.calc_flag = True
        self.approve()

        self.assertEqual(self.drops(), [CALC_REF, REF])

    def test_un_catalogo_normal_nunca_toca_un_objeto_llamado_actual(self):
        self.w.tables[ACTUAL_REF] = Table(ACTUAL_LABELS)            # objeto con ese nombre: no es de un catalogo historico
        self.approve()

        self.assertEqual(self.drops(), [REF])
        self.assertIn(ACTUAL_REF, self.w.tables)


class MissingOrForeign(ViewBase):
    actual = False

    def test_actual_ausente_no_falla(self):
        result = self.approve()

        self.assertEqual(self.drops(), [REF])
        self.assertTrue(result["table_dropped"])
        self.assertIsNone(self.w.row)

    def test_actual_de_otro_catalogo_no_se_toca(self):
        self.w.tables[ACTUAL_REF] = Table({**ACTUAL_LABELS, "catalogo_id": OTHER})
        self.approve()

        self.assertEqual(self.drops(), [REF])
        self.assertIn(ACTUAL_REF, self.w.tables)

    def test_actual_sin_etiquetas_de_propiedad_no_se_toca(self):
        self.w.tables[ACTUAL_REF] = Table({})
        self.approve()

        self.assertEqual(self.drops(), [REF])
        self.assertIn(ACTUAL_REF, self.w.tables)

    def test_actual_con_el_tipo_de_recurso_equivocado_no_se_toca(self):
        self.w.tables[ACTUAL_REF] = Table({**ACTUAL_LABELS, actual_view.RESOURCE_TYPE_LABEL: "otra-cosa"})
        self.approve()

        self.assertEqual(self.drops(), [REF])
        self.assertIn(ACTUAL_REF, self.w.tables)


class PartialFailures(ViewBase):
    def test_si_falla_el_drop_de_actual_no_se_toca_la_tabla_ni_la_metadata_y_se_puede_reintentar(self):
        self.w.fail[f"delete_table:{ACTUAL_REF}"] = 1

        with self.assertRaises(RuntimeError):
            self.approve()

        self.assertIn(REF, self.w.tables)                          # la tabla sigue
        self.assertIn(ACTUAL_REF, self.w.tables)
        self.assertEqual(self.w.row["borrado_estado"], DELETE_STATE_DELETING)      # estado intermedio: el reintento continua
        self.assertEqual(len(self.w.campos), 2)                    # metadata intacta

        result = self.approve()                                    # reintento

        self.assertEqual(self.w.tables, {})
        self.assertTrue(result["table_dropped"])
        self.assertIsNone(self.w.row)

    def test_si_falla_el_drop_de_la_tabla_actual_ya_no_existe_y_el_reintento_termina(self):
        self.w.fail[f"delete_table:{REF}"] = 1

        with self.assertRaises(RuntimeError):
            self.approve()

        self.assertNotIn(ACTUAL_REF, self.w.tables)                # la vista ya se retiro: no queda huerfana
        self.assertIn(REF, self.w.tables)
        self.assertEqual(len(self.w.campos), 2)

        self.approve()

        self.assertEqual(self.w.tables, {})
        self.assertIsNone(self.w.row)

    def test_el_reintento_no_vuelve_a_intentar_la_vista_ya_retirada(self):
        self.w.fail[f"delete_table:{REF}"] = 1

        with self.assertRaises(RuntimeError):
            self.approve()

        self.w.calls.clear()
        self.approve()

        self.assertEqual(self.drops(), [REF])


class FourEyesAndPermissionsUnchanged(ViewBase):
    def test_cuatro_ojos_se_valida_antes_de_cualquier_drop(self):
        row = self.w.row
        row["borrado_solicitado_por"] = "u-requester"

        with mock.patch.object(mod.settings, "four_eyes_delete_approval_enabled", True):
            with self.assertRaises(CatalogIntegrityRejection) as caught:
                catalog_service.approve_permanent_deletion(CAT, True, approver_usuario_id="u-requester", approver_email="a@example.invalid")

        self.assertEqual(caught.exception.code if hasattr(caught.exception, "code") else caught.exception.detail["code"], "self_approval_not_allowed")
        self.assertEqual(self.drops(), [])                         # ni vista ni tabla
        self.assertEqual(self.w.tables.keys(), {REF, ACTUAL_REF})
        self.assertEqual(len(self.w.campos), 2)

    def test_otro_aprobador_si_puede_con_cuatro_ojos_encendido(self):
        self.w.row["borrado_solicitado_por"] = "u-requester"

        with mock.patch.object(mod.settings, "four_eyes_delete_approval_enabled", True):
            catalog_service.approve_permanent_deletion(CAT, True, approver_usuario_id="u-approver", approver_email="b@example.invalid")

        self.assertEqual(self.drops(), [ACTUAL_REF, REF])

    def test_sin_solicitud_o_activo_sigue_rechazando_sin_borrar_nada(self):
        self.w.row["activo"] = True

        with self.assertRaises(HTTPException) as caught:
            self.approve()

        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.drops(), [])

        self.w.row.update(activo=False, borrado_solicitado=False)

        with self.assertRaises(HTTPException) as caught:
            self.approve()

        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(self.drops(), [])

    def test_solo_super_admin_aprueba_la_ruta_no_cambia(self):
        from app.routes import catalogs as routes
        from app.utils.auth import require_super_admin
        import inspect

        source = inspect.getsource(routes)

        self.assertIn("require_super_admin", source)
        self.assertTrue(callable(require_super_admin))


class MetadataOnlyDeletion(ViewBase):
    def test_sin_borrado_fisico_no_se_elimina_ninguna_vista_ni_la_tabla(self):
        result = self.approve(physical=False)

        self.assertEqual(self.drops(), [])
        self.assertIn(REF, self.w.tables)
        self.assertIn(ACTUAL_REF, self.w.tables)
        self.assertFalse(result["table_dropped"])
        self.assertIsNone(self.w.row)                              # la metadata si se limpia (contrato de siempre)


class Source(unittest.TestCase):
    def test_el_orden_en_el_codigo_es_actual_calc_tabla(self):
        import inspect

        source = inspect.getsource(catalog_service.approve_permanent_deletion)

        self.assertLess(source.index("_drop_actual_view("), source.index("_drop_calculated_view("))
        self.assertLess(source.index("_drop_calculated_view("), source.index("delete_table(table_ref"))

    def test_el_drop_de_actual_usa_la_vista_propia_y_no_falla_si_no_existe(self):
        import inspect

        source = inspect.getsource(catalog_service._drop_actual_view)

        self.assertIn("is_owned_actual_view", source)
        self.assertIn("not_found_ok=True", source)
        self.assertIn("is_historic", source)


if __name__ == "__main__":
    unittest.main()
