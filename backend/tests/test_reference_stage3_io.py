"""CAT-LOOKUP etapa 3: exportacion e importacion (CL-08 y CL-16). Exportacion sobre SQLite; importacion sobre el simulador de la etapa 2. NO es BigQuery."""

import csv
import io
import json
import unittest
from datetime import date
from unittest import mock

from fastapi import HTTPException
from openpyxl import load_workbook

from reference_stage2_world import StageTwoBase, cid as cid2
from reference_stage3_world import ORG, StageThreeBase

from app.routes import catalogs as routes
from app.services import reference_read
from app.services.audit_service import audit_service
from app.services.catalog_export_service import catalog_export_service
from app.services.catalog_import_service import catalog_import_service, match_columns
from app.services.catalog_service import catalog_service

ADMIN = {"usuario_id": "u", "email": "u@example.test", "activo": True, "is_super_admin": True, "roles": []}


def rows_of_xlsx(content: bytes) -> list[list]:
    return [list(row) for row in load_workbook(io.BytesIO(content)).active.iter_rows(values_only=True)]


class Export(StageThreeBase):
    def setUp(self):
        super().setUp()
        self.clients, self.branches, self.target = self.scenario()
        self.sync(self.target)
        self.events = []
        patcher = mock.patch.object(audit_service, "event", lambda *a, **k: self.events.append(k.get("metadata")))
        patcher.start()
        self.addCleanup(patcher.stop)

    def export(self, format="xlsx", columns=None, filters=None):
        return routes.export_catalog_records(self.target, format=format, columns=columns, filters=filters, search=None, vigencia=None, current_user=ADMIN).body

    def test_llave_presentacion_y_estado(self):
        table = rows_of_xlsx(self.export())

        self.assertEqual(table[0], ["folio", "cliente", "cliente (presentación)", "cliente (estado)", "plaza", "plaza (presentación)", "plaza (estado)"])
        self.assertEqual(table[1], ["F1", "A1", "Acme", "OK", 10, "Centro", "OK"])
        self.assertEqual(table[4], ["F4", "D1", None, "CONFLICTO", 99, None, "NO_ENCONTRADA"])
        self.assertEqual(self.events[-1]["column_count"], 7)
        self.assertNotIn("oculto", str(table))                                              # CL-16

    def test_columnas_elegidas_y_filtro_por_presentacion(self):
        flt = json.dumps([{"field": "cliente", "by": "presentacion", "value": "acme"}])
        text = self.export(format="csv", columns="cliente", filters=flt).decode("utf-8-sig")

        self.assertEqual(list(csv.reader(io.StringIO(text))), [["cliente", "cliente (presentación)", "cliente (estado)"], ["A1", "Acme", "OK"]])

    def test_las_columnas_derivadas_no_se_pueden_pedir_sueltas(self):
        with self.assertRaises(HTTPException) as context:
            self.export(columns="cliente (estado)")

        self.assertEqual(context.exception.status_code, 400)

    def test_cuentan_para_el_maximo_de_celdas(self):
        seen = []

        with mock.patch.object(catalog_service, "export_max_rows", lambda count: seen.append(count) or 100):
            self.export()

        self.assertEqual(set(seen), {7})

    def test_la_cabecera_exportada_es_reimportable(self):
        """Las cabeceras del archivo se emparejan solo con los campos: las derivadas se ignoran y la llave queda en su columna."""

        header = rows_of_xlsx(self.export())[0]
        fields = self.w.active_fields(self.target)

        self.assertEqual(match_columns(fields, header, "", reference_read.reference_names(self.target)), [0, 1, 4])
        with self.assertRaises(HTTPException):
            match_columns(fields, header, "")                                                # sin referencias: columnas de mas = 400, como siempre


class Matching(unittest.TestCase):
    FIELDS = [{"nombre_campo": "marca", "etiqueta": "Marca", "tipo": "STRING"}, {"nombre_campo": "marca_estado", "etiqueta": "Marca estado", "tipo": "STRING"}]

    def match(self, *headers, names=("marca",)):
        return match_columns(self.FIELDS, list(headers), "", frozenset(names))

    def test_un_campo_real_con_nombre_parecido_no_se_confunde(self):
        self.assertEqual(self.match("marca", "marca (presentación)", "marca (estado)", "marca_estado"), [0, 3])
        self.assertEqual(self.match("marca", "marca_estado"), [0, 1])

    def test_solo_las_dos_cabeceras_exactas_una_vez_y_tras_su_columna(self):
        for headers in (
            ("marca", "marca (estado)", "marca (estado)", "marca_estado"),
            ("marca", "marca (nota)", "marca_estado"),
            ("marca", "otra (estado)", "marca_estado"),
            ("marca (estado)", "marca", "marca_estado"),
        ):
            with self.subTest(headers=headers), self.assertRaises(HTTPException):
                self.match(*headers)

    def test_una_etiqueta_igual_a_la_cabecera_derivada_no_se_ignora(self):
        fields = [self.FIELDS[0], {"nombre_campo": "nota", "etiqueta": "marca (estado)", "tipo": "STRING"}]

        self.assertEqual(match_columns(fields, ["marca", "marca (estado)"], "", frozenset({"marca"})), [0, 1])


class RoundTrip(StageTwoBase):
    """CL-08 (simulado): exportar a XLSX y reimportar con campos clave y `skip` no inserta ni modifica nada; la presentacion nunca escribe."""

    switch = True

    def setUp(self):
        super().setUp()
        origin, target = cid2(1), cid2(2)
        self.w.catalog(1, key="clave", extra=[("nombre", "STRING")], protected=True)
        self.w.catalog(2, extra=[("folio", "STRING")], protected=True)
        self.w.reference(target, origin, "marca")
        self.w.add(origin, "r-a", clave="A1", nombre="Uno")
        self.w.add(target, "d-1", folio="F1", marca="A1")
        self.w.add(target, "d-2", folio="F2", marca="ZZ")                 # heredado: llave inexistente
        self.target = target
        world = self.w

        def existing(catalog, table_ref, fields, field_names, key_indexes, valid_rows):
            return {tuple(str(row.get(fields[i]["nombre_campo"]) or "").strip().lower() for i in key_indexes): row["registro_id"] for row in world.rows(catalog["catalogo_id"])}

        for patcher in (
            mock.patch("app.services.catalog_import_service.lookup_existing_keys", existing),
            mock.patch.object(catalog_service, "table_exists", lambda catalog_id: True),
            mock.patch.object(reference_read, "reference_names", lambda catalog_id: frozenset({"marca"})),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def file(self) -> bytes:
        fields = [{"nombre_campo": name, "tipo": "STRING"} for name in ("folio", "marca", "marca (presentación)", "marca (estado)")]
        records = [
            {"folio": "F1", "marca": "A1", "marca (presentación)": "Uno", "marca (estado)": "OK"},
            {"folio": "F2", "marca": "ZZ", "marca (presentación)": None, "marca (estado)": "NO_ENCONTRADA"},
        ]

        return catalog_export_service.build_xlsx(fields, records)

    def test_reimportar_no_cambia_nada(self):
        before = [dict(row) for row in self.w.rows(self.target)]
        result = catalog_import_service.import_records_into_catalog(self.target, "export.xlsx", self.file(), "u-1", key_fields=["folio"], on_duplicate="skip")

        self.assertEqual((result["registros_insertados"], result.get("registros_actualizados", 0)), (0, 0))
        self.assertEqual(self.w.rows(self.target), before)


if __name__ == "__main__":
    unittest.main()
