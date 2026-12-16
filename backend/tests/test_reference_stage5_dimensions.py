"""CAT-LOOKUP etapa 5: integracion con CAT-OBJETIVOS (CL-15, CL-F5). Instantaneas de dimensiones, consumidores externos de un origen y compatibilidad de los catalogos de objetivos.

Todo simulado (SQLite / BigQuery simulado): NO es BigQuery real. Sin el motor de planes de OBJ: se prueba el contrato de integracion.

    python -m unittest tests.test_reference_stage5_dimensions -v          (desde backend/, con PYTHONPATH=tests)
"""

import json
from pathlib import Path
import unittest
from unittest import mock

import reference_world as rw
from reference_world import CAT, F_CODE, F_NAME, ORG
from test_reference_key_service import Base

with mock.patch("google.cloud.bigquery.Client"):
    from app.services import objective_integrity as oi
    from app.services import objective_rules
    from app.services import reference_dimensions as rd
    from app.services import reference_keys as rk
    from app.services import reference_read
    from app.services.reference_key_service import reference_key_service

CONTRACT = {"v": 1, "catalogo_id": "11111111-1111-4111-8111-111111111111", "campo_llave_id": "22222222-2222-4222-8222-222222222222", "campo_presentacion_id": "33333333-3333-4333-8333-333333333333"}
OK = {"presentacion": "Acme", "estado": "OK"}


class Snapshots(unittest.TestCase):
    def test_congela_llave_presentacion_y_ids_del_contrato(self):
        snapshot = rd.snapshot_cell(CONTRACT, "A1", OK)

        self.assertEqual(snapshot.to_dict(), {**{k: v for k, v in CONTRACT.items()}, "llave": "A1", "presentacion": "Acme"})
        self.assertEqual(rd.from_json(snapshot.to_json()), snapshot)
        self.assertEqual(json.loads(snapshot.to_json())["v"], 1)

    def test_llave_entera(self):
        self.assertEqual(rd.snapshot_cell(CONTRACT, 10, {"presentacion": "Centro", "estado": "OK"}).llave, 10)

    def test_cl15_cambios_en_el_origen_no_alteran_lo_publicado(self):
        cell = dict(OK)
        snapshot = rd.snapshot_cell(CONTRACT, "A1", cell)
        stored = snapshot.to_json()

        cell["presentacion"] = "Acme Renombrada"                       # el origen cambia su presentacion
        cell["estado"] = "INACTIVA"                                    # y el registro se da de baja

        self.assertEqual(snapshot.presentacion, "Acme")
        self.assertEqual(rd.from_json(stored).presentacion, "Acme")
        with self.assertRaises(Exception):
            snapshot.presentacion = "otra"                             # inmutable

    def test_solo_se_congela_una_referencia_valida(self):
        for state in ("VACIA", "NO_ENCONTRADA", "CONFLICTO", "INACTIVA", None, "ok"):
            with self.subTest(state), self.assertRaises(rd.SnapshotRejected):
                rd.snapshot_cell(CONTRACT, "A1", {"presentacion": "Acme", "estado": state})

        for cell in (None, {}, {"estado": "OK"}, {"estado": "OK", "presentacion": "  "}):
            with self.subTest(cell), self.assertRaises(rd.SnapshotRejected):
                rd.snapshot_cell(CONTRACT, "A1", cell)

    def test_llave_y_contrato_invalidos(self):
        for key in (None, "", "  ", True, 1.5, ["A"]):
            with self.subTest(key), self.assertRaises(rd.SnapshotRejected):
                rd.snapshot_cell(CONTRACT, key, OK)

        with self.assertRaises(rd.SnapshotRejected):
            rd.snapshot_cell({**CONTRACT, "extra": 1}, "A1", OK)

        with self.assertRaises(rd.SnapshotRejected):
            rd.snapshot_cell({**CONTRACT, "campo_presentacion_id": CONTRACT["campo_llave_id"]}, "A1", OK)

    def test_lectura_estricta(self):
        good = rd.snapshot_cell(CONTRACT, "A1", OK).to_dict()

        for bad in ("{", "[]", {**good, "v": 2}, {**good, "extra": 1}, {k: v for k, v in good.items() if k != "llave"}, {**good, "llave": True}, {**good, "catalogo_id": "no-uuid"}, {**good, "presentacion": ""}):
            with self.subTest(str(bad)[:40]), self.assertRaises(rd.SnapshotRejected):
                rd.from_json(bad)


class Consumers(Base):
    def setUp(self):
        super().setUp()
        self.addCleanup(lambda: [rd.unregister_consumer(name) for name in list(rd.consumers())])
        self.put(F_CODE)
        self.audit.clear()

    def test_sin_consumidores_nada_cambia(self):
        self.assertEqual(rd.consumer_counts(CAT), {})
        self.assertEqual(reference_key_service.incoming_reference_count(CAT), 0)
        self.assertEqual(self.put(None)["declarada"], False)

    def test_un_lote_publicado_bloquea_retirar_la_llave(self):
        rd.register_consumer("objetivos", lambda catalog_id: 3 if catalog_id == CAT else 0)
        error = self.rejected(rk.REFERENCE_IN_USE, None, status=409)

        self.assertEqual(error.detail["count"], 3)
        self.assertEqual(set(error.detail), {"code", "message", "count"})
        self.assertIs(self.field(F_CODE)["clave_referencia"], True)

    def test_un_lote_publicado_bloquea_eliminar_el_catalogo(self):
        rd.register_consumer("objetivos", lambda catalog_id: 1)

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            reference_key_service.assert_catalog_deletable(CAT)

        self.assertEqual((caught.exception.detail["code"], caught.exception.detail["count"]), (rk.REFERENCE_IN_USE, 1))

    def test_los_consumidores_se_suman_a_los_campos_referencia(self):
        self.w.references = [{"v": 1, "catalogo_id": CAT, "campo_llave_id": F_CODE, "campo_presentacion_id": F_NAME}]
        rd.register_consumer("objetivos", lambda catalog_id: 2)

        self.assertEqual(reference_key_service.incoming_reference_count(CAT), 3)

    def test_consumidor_sin_datos_no_bloquea(self):
        rd.register_consumer("objetivos", lambda catalog_id: 0)

        self.assertEqual(self.put(None)["declarada"], False)

    def test_un_consumidor_que_falla_o_responde_mal_bloquea_sin_cambios(self):
        def broken(catalog_id):
            raise RuntimeError("OBJ no disponible")

        for counter in (broken, lambda c: -1, lambda c: "3", lambda c: None, lambda c: True):
            with self.subTest(counter):
                rd.register_consumer("objetivos", counter)
                error = self.rejected(rk.REFERENCE_STATE_UNAVAILABLE, None, status=503)

                self.assertIs(self.field(F_CODE)["clave_referencia"], True)
                self.assertNotIn("OBJ no disponible", str(error.detail))

    def test_registro_valido(self):
        for name, counter in (("", len), ("  ", len), (None, len), ("x", None), ("x", 3)):
            with self.subTest((name, counter)), self.assertRaises(ValueError):
                rd.register_consumer(name, counter)

    def test_referencias_entrantes_informan_consumidores_solo_si_los_hay(self):
        catalog = {"catalogo_id": CAT, "organizacion_id": ORG}

        with mock.patch.object(reference_read, "schema_present", lambda: False):
            self.assertEqual(reference_read.incoming_references(catalog), {"total": 0, "data": []})

        with mock.patch.object(reference_read, "schema_present", lambda: True), mock.patch.object(reference_read, "_query", lambda *a, **k: []):
            self.assertEqual(reference_read.incoming_references(catalog), {"total": 0, "data": []})
            rd.register_consumer("objetivos", lambda catalog_id: 4)
            rd.register_consumer("otro", lambda catalog_id: 0)

            self.assertEqual(reference_read.incoming_references(catalog), {"total": 0, "data": [], "consumidores": [{"nombre": "objetivos", "total": 4}]})


class ConsumerProtocol(Base):
    """Protocolo de controles (CL-F5): la publicacion de un lote debe tomar los controles de la organizacion y del catalogo origen; un consumidor con expresion SQL se evalua dentro de la
    transaccion de retiro de la llave (misma consulta de entrantes), asi que una publicacion concurrente se ve o espera. Consumidores sinteticos."""

    SQL = "(SELECT COUNT(*) FROM `p.d.lotes_publicados` l WHERE l.catalogo_origen_id = @catalogo_id)"

    def setUp(self):
        super().setUp()
        self.addCleanup(lambda: [rd.unregister_consumer(name) for name in list(rd.consumers())])
        self.put(F_CODE)
        self.audit.clear()
        self.published = 0

    def publish(self, catalog_id):
        return self.published if catalog_id == CAT else 0

    def test_la_expresion_sql_se_integra_en_la_consulta_de_entrantes_una_sola_vez(self):
        before = reference_key_service._incoming_sql()

        rd.register_consumer("objetivos", self.publish, sql=self.SQL)
        self.published = 2

        self.assertNotEqual(reference_key_service._incoming_sql(), before)
        self.assertIn(self.SQL, reference_key_service._incoming_sql())
        self.assertEqual(reference_key_service.incoming_reference_count(CAT), 2)          # una vez, no dos (consulta + Python)

        rd.unregister_consumer("objetivos")

        self.assertEqual(reference_key_service._incoming_sql(), before)                   # sin consumidores: el texto de siempre

    def test_publicacion_concurrente_con_sql_aborta_el_retiro_dentro_de_la_transaccion(self):
        rd.register_consumer("objetivos", self.publish, sql=self.SQL)
        original = reference_key_service.incoming_reference_count

        def count_then_publish(catalog_id):
            value = original(catalog_id)
            self.published += 1                                                              # OBJ publica DESPUES de la comprobacion previa

            return value

        with mock.patch.object(reference_key_service, "incoming_reference_count", count_then_publish):
            self.rejected(rk.REFERENCE_IN_USE, None)

        self.assertIs(self.field(F_CODE)["clave_referencia"], True)

    def test_limite_documentado_un_consumidor_sin_sql_no_se_ve_dentro_de_la_transaccion(self):
        rd.register_consumer("objetivos", self.publish)
        original = reference_key_service.incoming_reference_count

        def count_then_publish(catalog_id):
            value = original(catalog_id)
            self.published += 1

            return value

        with mock.patch.object(reference_key_service, "incoming_reference_count", count_then_publish):
            self.put(None)                                                                   # la ventana existe: por eso OBJ debe registrar `sql` y publicar bajo los controles

        self.assertIs(self.field(F_CODE)["clave_referencia"], False)

    def test_un_lote_ya_publicado_bloquea_con_o_sin_sql(self):
        for sql in (None, self.SQL):
            with self.subTest(sql=sql):
                rd.register_consumer("objetivos", self.publish, sql=sql)
                self.published = 1
                error = self.rejected(rk.REFERENCE_IN_USE, None, status=409)

                self.assertEqual(error.detail["count"], 1)

    def test_expresion_sql_invalida_se_rechaza(self):
        for sql in ("SELECT 1", "(SELECT COUNT(*) FROM t); DROP TABLE t", "(SELECT COUNT(*) FROM t)", "(SELECT COUNT(*) FROM t WHERE x = @catalogo_id) -- fin", "(SELECT COUNT(*) FROM t /* x */ WHERE x = @catalogo_id)", 5):
            with self.subTest(sql), self.assertRaises(ValueError):
                rd.register_consumer("objetivos", self.publish, sql=sql)


class ObjectiveCatalogs(unittest.TestCase):
    """Un campo REFERENCIA es un campo normal y activo de su tipo fisico: las reglas de objetivos no cambian."""

    FIELDS = [{"campo_id": "a", "tipo": "STRING"}, {"campo_id": "b", "tipo": "DATE"}, {"campo_id": "c", "tipo": "NUMERIC"}]

    def test_un_catalogo_de_objetivos_simple_no_cambia(self):
        self.assertTrue(objective_rules.summary(self.FIELDS)["is_valid"])
        self.assertEqual(objective_rules.summary(self.FIELDS[:2])["missing_types"], [oi.NUMERIC])

    def test_una_dimension_de_texto_cuenta_como_campo_normal(self):
        dimension = {"campo_id": "d", "tipo": "STRING", "es_referencia": True, "referencia": CONTRACT}

        self.assertEqual(objective_rules.summary(self.FIELDS + [dimension])["counts"]["STRING"], 2)
        self.assertIsNone(objective_rules.removal_problem(self.FIELDS + [dimension], "a"))           # queda otro STRING: se puede quitar el primero
        self.assertIsNotNone(objective_rules.removal_problem(self.FIELDS, "a"))                      # sin la dimension, es el ultimo

    def test_una_dimension_entera_no_sustituye_a_un_numeric(self):
        dimension = {"campo_id": "d", "tipo": "INT64", "es_referencia": True}

        self.assertEqual(objective_rules.summary(self.FIELDS[:2] + [dimension])["missing_types"], [oi.NUMERIC])

    def test_un_catalogo_de_objetivos_nunca_es_origen(self):
        source = Path("app/services/reference_key_service.py").read_text(encoding="utf-8")

        self.assertIn('catalog.get("tipo_catalogo") != "normal"', source)


if __name__ == "__main__":
    unittest.main()
