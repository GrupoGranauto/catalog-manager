"""A-06: script de migracion scripts/label_managed_tables.py.

Etiqueta SOLO las tablas que demuestran ser de Catalog Manager, es dry-run por
defecto y nunca toca una tabla ajena. Sin red: la API de BigQuery es un doble.

    python -m unittest discover -s tests -v
"""

import contextlib
import importlib.util
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

import requests

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "label_managed_tables.py"
spec = importlib.util.spec_from_file_location("label_managed_tables", SCRIPT)
mig = importlib.util.module_from_spec(spec)
sys.modules["label_managed_tables"] = mig
spec.loader.exec_module(mig)

CAT = "855db96e-e68f-4399-baf4-c62c0776b10f"
SYSTEM_FIELDS = [{"name": n} for n in
                 ("registro_id", "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por")]

CATALOG_CREATED = 1_000_000


def catalog(table="t", cat_id=CAT):
    return {
        "catalogo_id": cat_id, "nombre": "Cat", "proyecto_bigquery": "p", "dataset_bigquery": "d",
        "tabla_bigquery": table, "activo": "true", "fecha_creacion_ms": str(CATALOG_CREATED), "org": "ORG",
    }


def table(labels=None, fields=None, kind="TABLE", created=CATALOG_CREATED + 5000, etag="etag1"):
    return {
        "type": kind, "labels": labels, "etag": etag, "creationTime": str(created),
        "schema": {"fields": SYSTEM_FIELDS + [{"name": "NOMBRE"}] if fields is None else fields},
    }


class Classify(unittest.TestCase):
    def test_tabla_de_catalog_manager_es_elegible(self):
        status, _ = mig.classify(catalog(), table(), 1)
        self.assertEqual(status, mig.ELIGIBLE)

    def test_ya_etiquetada(self):
        labels = {"managed_by": "catalog-manager", "catalogo_id": CAT}
        self.assertEqual(mig.classify(catalog(), table(labels=labels), 1)[0], mig.ALREADY)

    def test_sin_tabla(self):
        self.assertEqual(mig.classify(catalog(), None, 1)[0], mig.MISSING)

    def test_etiquetada_para_otro_catalogo_es_conflicto_y_no_se_toca(self):
        for labels in (
            {"managed_by": "catalog-manager", "catalogo_id": "otro-id"},
            {"managed_by": "catalog-manager"},
            {"catalogo_id": CAT},
            {"managed_by": "otra-app", "catalogo_id": CAT},
        ):
            self.assertEqual(mig.classify(catalog(), table(labels=labels), 1)[0], mig.CONFLICT, labels)

    def test_dos_catalogos_en_la_misma_tabla_es_conflicto(self):
        self.assertEqual(mig.classify(catalog(), table(), 2)[0], mig.CONFLICT)

    def test_una_tabla_de_bi_no_es_elegible(self):
        bi_columns = [{"name": "ID"}, {"name": "VENTAS"}]

        self.assertEqual(mig.classify(catalog(), table(fields=bi_columns), 1)[0], mig.NOT_ELIGIBLE)

        # tiene columnas de sistema incompletas
        partial = [{"name": "registro_id"}, {"name": "fecha_creacion"}]
        self.assertEqual(mig.classify(catalog(), table(fields=partial), 1)[0], mig.NOT_ELIGIBLE)

    def test_tabla_anterior_al_catalogo_no_es_elegible(self):
        old = table(created=CATALOG_CREATED - 1)
        status, reason = mig.classify(catalog(), old, 1)

        self.assertEqual(status, mig.NOT_ELIGIBLE)
        self.assertIn("anterior", reason)

    def test_vistas_y_externas_no_son_elegibles(self):
        for kind in ("VIEW", "EXTERNAL", "MATERIALIZED_VIEW"):
            self.assertEqual(mig.classify(catalog(), table(kind=kind), 1)[0], mig.NOT_ELIGIBLE, kind)

    def test_catalogo_id_que_no_sirve_como_etiqueta(self):
        self.assertEqual(mig.classify(catalog(cat_id="Con Espacios"), table(), 1)[0], mig.NOT_ELIGIBLE)


class FakeApi:
    def __init__(self, tables):
        self.tables = tables
        self.patches = []
        self.fail_with = None

    def get_table(self, c):
        return self.tables.get(c["tabla_bigquery"])

    def patch_labels(self, c, labels, etag):
        if self.fail_with:
            response = mock.Mock(status_code=self.fail_with)
            raise requests.HTTPError(response=response)

        self.patches.append((c["tabla_bigquery"], labels, etag))


class PlanAndApply(unittest.TestCase):
    def setUp(self):
        self.catalogs = [
            catalog("ok_1", "id-1"), catalog("ok_2", "id-2"), catalog("bi", "id-3"),
            catalog("nueva", "id-4"), catalog("de_otro", "id-5"),
        ]
        self.api = FakeApi({
            "ok_1": table(), "ok_2": table(labels={"equipo": "ventas"}, etag="etag2"),
            "bi": table(fields=[{"name": "ID"}]),
            "de_otro": table(labels={"managed_by": "catalog-manager", "catalogo_id": "otro"}),
        })

    def test_solo_las_elegibles_se_modifican(self):
        plan = mig.build_plan(self.api, self.catalogs)
        by = {i["catalog"]["tabla_bigquery"]: i["status"] for i in plan}

        self.assertEqual(by, {"ok_1": mig.ELIGIBLE, "ok_2": mig.ELIGIBLE, "bi": mig.NOT_ELIGIBLE,
                              "nueva": mig.MISSING, "de_otro": mig.CONFLICT})

        results = mig.apply_plan(self.api, plan)

        self.assertEqual([p[0] for p in self.api.patches], ["ok_1", "ok_2"])
        self.assertEqual({t for t, _ in results}, {"ok_1", "ok_2"})

    def test_agrega_las_dos_etiquetas_conserva_las_existentes_y_usa_el_etag(self):
        mig.apply_plan(self.api, mig.build_plan(self.api, self.catalogs))
        patched = {t: (labels, etag) for t, labels, etag in self.api.patches}

        self.assertEqual(patched["ok_1"], ({"managed_by": "catalog-manager", "catalogo_id": "id-1"}, "etag1"))
        self.assertEqual(
            patched["ok_2"],
            ({"equipo": "ventas", "managed_by": "catalog-manager", "catalogo_id": "id-2"}, "etag2"),
        )

    def test_filtro_por_tabla(self):
        plan = mig.build_plan(self.api, self.catalogs, only_table="ok_1")

        self.assertEqual([i["catalog"]["tabla_bigquery"] for i in plan], ["ok_1"])

    def test_filtro_por_catalog_id_solo_reduce_el_plan(self):
        plan = mig.build_plan(self.api, self.catalogs, only_catalog_id="  ID-2 ")

        self.assertEqual([i["catalog"]["tabla_bigquery"] for i in plan], ["ok_2"])
        self.assertEqual(plan[0]["status"], mig.ELIGIBLE)

        mig.apply_plan(self.api, plan)
        self.assertEqual([p[0] for p in self.api.patches], ["ok_2"])

    def test_el_filtro_no_relaja_los_criterios(self):
        # Pedir un catalogo concreto no convierte en elegible a una tabla ajena o en conflicto.
        for cat_id, expected in (("id-3", mig.NOT_ELIGIBLE), ("id-5", mig.CONFLICT), ("id-4", mig.MISSING)):
            plan = mig.build_plan(self.api, self.catalogs, only_catalog_id=cat_id)
            self.assertEqual(plan[0]["status"], expected)

            mig.apply_plan(self.api, plan)

        self.assertEqual(self.api.patches, [])

    def test_catalog_id_inexistente_da_plan_vacio(self):
        self.assertEqual(mig.build_plan(self.api, self.catalogs, only_catalog_id="no-existe"), [])

    def test_un_error_de_permisos_no_detiene_ni_oculta_nada(self):
        self.api.fail_with = 403
        results = mig.apply_plan(self.api, mig.build_plan(self.api, self.catalogs))

        self.assertTrue(all("ERROR 403" in outcome for _, outcome in results))
        self.assertEqual(self.api.patches, [])

    def test_dos_catalogos_en_la_misma_tabla_no_se_etiquetan(self):
        catalogs = [catalog("dup", "id-1"), catalog("dup", "id-2")]
        api = FakeApi({"dup": table()})

        plan = mig.build_plan(api, catalogs)

        self.assertEqual([i["status"] for i in plan], [mig.CONFLICT, mig.CONFLICT])
        mig.apply_plan(api, plan)
        self.assertEqual(api.patches, [])


class DryRunByDefault(unittest.TestCase):
    def run_main(self, *argv):
        api = FakeApi({"ok_1": table()})
        api.catalogs = lambda: [catalog("ok_1", "id-1")]

        out = io.StringIO()
        with mock.patch.object(mig, "access_token", lambda: "token"), \
             mock.patch.object(mig, "BigQueryApi", lambda token: api), \
             mock.patch.object(sys, "argv", ["label_managed_tables.py", *argv]), \
             contextlib.redirect_stdout(out):
            mig.main()

        return api, out.getvalue()

    def test_sin_apply_no_modifica_nada(self):
        api, output = self.run_main()

        self.assertEqual(api.patches, [])
        self.assertIn("DRY-RUN", output)
        self.assertIn("[ELEGIBLE]", output)

    def test_con_apply_si_modifica(self):
        api, output = self.run_main("--apply", "--environment", "production")

        self.assertEqual(len(api.patches), 1)
        self.assertIn("ETIQUETADA", output)

    def test_apply_sin_entorno_explicito_no_modifica_nada(self):
        with self.assertRaises(SystemExit):
            self.run_main("--apply")

    def test_la_cuenta_es_bdccenter(self):
        self.assertEqual(mig.ACCOUNT, "bdccenter@grupogranauto.mx")
        self.assertEqual(mig.PROJECT, "base-maestra-gn")


if __name__ == "__main__":
    unittest.main()
