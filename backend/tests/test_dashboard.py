"""Inicio y Analisis y estadisticas: periodos, series sin huecos, totales sin inventar valores, alcance por rol, favoritos/frecuentes y presupuesto de jobs.
Sin red: el cliente de BigQuery es un doble que registra cada job.

    python -m unittest discover -s tests -p "test_dashboard.py" -v
"""

import datetime
import json
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from google.api_core.exceptions import BadRequest, NotFound

from app.services import catalog_preferences as prefs
from app.services import dashboard_service as ds
from app.services.audit_service import AuditAction

ORG = "orgA"
SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def person(uid, role, grants=(), super_admin=False):
    return {"usuario_id": uid, "is_super_admin": super_admin, "roles": [] if super_admin else [{"organizacion_id": ORG, "rol": role}],
            "catalog_grants": [{"organizacion_id": ORG, "catalogo_id": c} for c in grants]}


VIEWER = person("viewer", "VIEWER", ["c1", "c2"])
EDITOR = person("editor", "EDITOR", ["c1"])
ADMIN = person("admin", "ADMIN")
SUPER = person("super", None, super_admin=True)


def catalog(cid, name, *, active=True, bajas=False, mode="actual", dataset="raw", requested=False):
    return {"catalogo_id": cid, "nombre": name, "descripcion": f"Descripcion {name}", "proyecto_bigquery": "proj", "dataset_bigquery": dataset, "tabla_bigquery": f"t_{cid}",
            "tipo_catalogo": "normal", "modo_vigencia": mode, "conserva_bajas": bajas, "activo": active, "borrado_solicitado": requested,
            "fecha_actualizacion": datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)}


CATALOGS = [catalog("c1", "Agencias"), catalog("c2", "Bajas", bajas=True), catalog("c3", "Historico", mode="historico"), catalog("c4", "Antiguo", active=False, requested=True),
            catalog("c5", "Sin tabla")]
MODIFIED = datetime.datetime(2026, 12, 9, tzinfo=datetime.timezone.utc)
SNAPSHOTS = {
    "c1": {"state": "ready", "num_rows": 120, "modified": MODIFIED},
    "c2": {"state": "ready", "num_rows": 50, "modified": MODIFIED - datetime.timedelta(days=3)},
    "c3": {"state": "ready", "num_rows": 80, "modified": MODIFIED - datetime.timedelta(days=1)},
    "c4": {"state": "ready", "num_rows": 5, "modified": MODIFIED},
    "c5": {"state": "missing"},
}


class Result:
    def __init__(self, rows):
        self.rows = rows

    def result(self):
        return self.rows


class FakeClient:
    """Responde por la forma de la consulta y cuenta los jobs."""

    def __init__(self):
        self.jobs = []
        self.preferences = {"available": True, "rows": []}
        self.union_error = None
        self.profile_missing = False
        self.temporal_rows = []
        self.counts = {"c2": 40, "c3": 70}
        self.modifications = []
        self.organizations = [{"organizacion_id": ORG, "nombre": "Org A"}]

    def query(self, sql, job_config=None, **kwargs):
        params = {p.name: p.value if hasattr(p, "value") else list(p.values) for p in getattr(job_config, "query_parameters", None) or []}
        self.jobs.append((sql, params))

        if "e.resultado = 'SUCCESS'" in sql:
            return Result(self.modifications)

        if "FROM `" in sql and ".organizaciones`" in sql:
            return Result(self.organizations)

        if ".catalogos` c" in sql and "c.organizacion_id IN UNNEST(@organizaciones)" in sql:
            return Result([{**row, "organizacion_id": ORG} for row in CATALOGS])

        if "FROM `proj" in sql and "AS n FROM" in sql:
            if self.union_error:
                raise self.union_error

            return Result([{"catalogo_id": params[f"c{index}"], "n": self.counts[params[f"c{index}"]]} for index in range(len(params)) if params[f"c{index}"] in self.counts])

        if sql.lstrip().startswith("MERGE"):
            return Result([])

        if "preferencias_catalogo" in sql and sql.lstrip().startswith("SELECT"):
            if not self.preferences["available"]:
                raise NotFound("tabla")

            return Result(self.preferences["rows"])

        if "FROM `" in sql and ".catalogos` c" in sql and "ORDER BY c.nombre" in sql:
            return Result(CATALOGS)

        if "usuarios_activos" in sql:
            if self.profile_missing and "usuario_perfil" in sql:
                raise NotFound("usuario_perfil")

            return Result([{"usuarios_activos": 4, "usuarios_inactivos": 1, "solicitudes_usuarios": None if self.profile_missing else 2, "errores": 3,
                            "actividad": [{"accion": "CREATE_RECORD", "resultado": "SUCCESS", "fecha_evento": MODIFIED, "catalogo": "Agencias", "usuario": "Ana"}]}])

        if "DATE(fecha_evento" in sql:
            return Result(self.temporal_rows)

        if "UPPER(uo.rol)" in sql:
            return Result([{"rol": "ADMIN", "activo": True, "n": 1}, {"rol": "VIEWER", "activo": True, "n": 3}, {"rol": "VIEWER", "activo": False, "n": 1}])

        raise AssertionError(f"consulta inesperada: {sql[:120]}")


def preference(cid, favorite=False, uses=0, days=1, recent=None):
    return {"catalogo_id": cid, "p": {"favorito": favorite, "usos": uses, "dias": days, "recientes": recent}}


class Base(unittest.TestCase):
    def setUp(self):
        ds.dashboard_cache.clear()                     # los resultados reutilizados entre pruebas darian falsos positivos
        self.addCleanup(ds.dashboard_cache.clear)
        prefs._counted_uses.clear()
        self.addCleanup(prefs._counted_uses.clear)
        self.client = FakeClient()
        self.bq = SimpleNamespace(client=self.client)
        fake_catalogs = SimpleNamespace(table_snapshot=lambda row: SNAPSHOTS[row["catalogo_id"]], _table_ref=lambda row: f"proj.{row['dataset_bigquery']}.{row['tabla_bigquery']}")

        for patcher in (mock.patch.object(ds, "bigquery_service", self.bq), mock.patch.object(prefs, "bigquery_service", self.bq), mock.patch.object(ds, "catalog_service", fake_catalogs)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def overview(self, user, role):
        return ds.dashboard_service.overview(user, ORG, role)


class Periods(unittest.TestCase):
    NOW = datetime.date(2026, 12, 11)

    def test_el_mes_actual_es_el_predeterminado(self):
        self.assertEqual(ds.resolve_period(None, current=self.NOW), {"tipo": "month", "desde": "2026-12-01", "hasta": "2026-12-11", "zona": "America/Hermosillo"})

    def test_ultimos_7_y_30_dias_incluyen_hoy(self):
        self.assertEqual(ds.resolve_period("7d", current=self.NOW)["desde"], "2026-12-05")
        self.assertEqual(ds.resolve_period("30d", current=self.NOW)["desde"], "2026-11-12")

    def test_personalizado_valida_fechas_orden_futuro_y_longitud(self):
        self.assertEqual(ds.resolve_period("custom", "2026-11-01", "2026-11-30", current=self.NOW)["hasta"], "2026-11-30")

        for start, end in (("2026-11-30", "2026-11-01"), ("2026-12-01", "2026-12-12"), ("x", "y"), (None, None), ("2025-01-01", "2026-12-11")):
            with self.subTest(start=start, end=end), self.assertRaises(HTTPException) as caught:
                ds.resolve_period("custom", start, end, current=self.NOW)

            self.assertEqual(caught.exception.status_code, 400)

    def test_un_periodo_desconocido_se_rechaza(self):
        with self.assertRaises(HTTPException):
            ds.resolve_period("year", current=self.NOW)


class Series(unittest.TestCase):
    def test_los_dias_sin_eventos_valen_cero_y_la_serie_no_tiene_huecos(self):
        first, last = datetime.date(2026, 12, 1), datetime.date(2026, 12, 5)
        rows = [
            {"dia": datetime.date(2026, 12, 2), "accion": "CREATE_RECORD", "resultado": "SUCCESS", "n": 3},
            {"dia": datetime.date(2026, 12, 2), "accion": "UPDATE_RECORD", "resultado": "SUCCESS", "n": 2},
            {"dia": datetime.date(2026, 12, 4), "accion": "DELETE_RECORD", "resultado": "SUCCESS", "n": 1},
            {"dia": datetime.date(2026, 12, 4), "accion": "IMPORT_RECORDS", "resultado": "SUCCESS", "n": 1},
            {"dia": datetime.date(2026, 12, 3), "accion": "ORG_ROLE_GRANTED", "resultado": "SUCCESS", "n": 2},
            {"dia": datetime.date(2026, 12, 3), "accion": "UPDATE_FIELD", "resultado": "SUCCESS", "n": 1},
            {"dia": datetime.date(2026, 12, 5), "accion": "DELETE_CATALOG_FAILED", "resultado": "FAILURE", "n": 2},
            {"dia": datetime.date(2026, 12, 5), "accion": "IMAGE_TRASH_PENDING", "resultado": "FAILURE", "n": 1},
            {"dia": datetime.date(2026, 12, 5), "accion": "ACCESS_REJECTED", "resultado": "REJECTED", "n": 9},
            {"dia": datetime.date(2026, 11, 30), "accion": "CREATE_RECORD", "resultado": "SUCCESS", "n": 99},        # fuera del periodo
        ]
        shaped = ds.DashboardService.shape_temporal(rows, first, last)
        days = shaped["actividad_registros"]

        self.assertEqual([day["dia"] for day in days], ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"])
        self.assertEqual((days[0]["altas"], days[1]["altas"], days[1]["cambios"], days[3]["bajas"], days[3]["importaciones"]), (0, 3, 2, 1, 1))
        self.assertEqual([day["total"] for day in shaped["actividad_administrativa"]["por_dia"]], [0, 0, 3, 0, 0])
        self.assertEqual({item["categoria"]: item["total"] for item in shaped["actividad_administrativa"]["por_categoria"]}, {"accesos": 2, "catalogos": 0, "campos": 1, "configuracion": 0})
        self.assertEqual(shaped["errores"]["total"], 3)                                                                   # los rechazos de seguridad no son errores operativos
        self.assertEqual(shaped["errores"]["por_accion"][0], {"accion": "DELETE_CATALOG_FAILED", "total": 2})

    def test_cada_accion_esta_en_una_sola_categoria_y_es_una_accion_real(self):
        groups = [*ds.RECORD_CATEGORIES.values(), *ds.ADMIN_CATEGORIES.values()]
        everything = [action for group in groups for action in group]

        self.assertEqual(len(everything), len(set(everything)))
        self.assertTrue(all(isinstance(action, AuditAction) for action in everything))
        self.assertFalse(set(everything) & ds.HIDDEN_ACTIVITY)


class Totals(Base):
    def rows(self, *ids):
        return [row for row in CATALOGS if row["catalogo_id"] in ids]

    def test_num_rows_no_cuesta_jobs_y_los_demas_van_en_un_solo_union(self):
        rows = self.rows("c1", "c2", "c3", "c5")
        totals = ds.dashboard_service.totals(rows, {row["catalogo_id"]: SNAPSHOTS[row["catalogo_id"]] for row in rows})

        self.assertEqual(totals, {"c1": 120, "c2": 40, "c3": 70, "c5": 0})
        self.assertEqual(len(self.client.jobs), 1)
        sql = self.client.jobs[0][0]
        self.assertIn("COALESCE(`_activo`, TRUE)", sql)
        self.assertIn("_vigencia_desde", sql)
        self.assertEqual(sql.count("UNION ALL"), 1)

    def test_un_fallo_del_conteo_deja_none_nunca_un_valor_inventado(self):
        self.client.union_error = RuntimeError("fallo")
        rows = self.rows("c1", "c2", "c3")
        totals = ds.dashboard_service.totals(rows, {row["catalogo_id"]: SNAPSHOTS[row["catalogo_id"]] for row in rows})

        self.assertEqual(totals, {"c1": 120, "c2": None, "c3": None})

    def test_una_tabla_ajena_o_ilegible_no_tiene_total(self):
        rows = self.rows("c1")
        totals = ds.dashboard_service.totals(rows, {"c1": {"state": "foreign"}})

        self.assertEqual(totals, {"c1": None})
        self.assertEqual(self.client.jobs, [])

    def test_datasets_distintos_no_comparten_consulta(self):
        other = catalog("c6", "Otro dataset", bajas=True, dataset="otro")
        rows = [CATALOGS[1], other]
        snapshots = {"c2": SNAPSHOTS["c2"], "c6": SNAPSHOTS["c2"]}
        self.client.counts["c6"] = 9
        ds.dashboard_service.totals(rows, snapshots)

        self.assertEqual(len(self.client.jobs), 2)


class Overview(Base):
    def test_viewer_solo_recibe_lo_suyo_y_nada_administrativo(self):
        data = self.overview(VIEWER, "VIEWER")

        self.assertNotIn("administracion", data)
        self.assertEqual(data["indicadores"], {"catalogos_disponibles": 2, "catalogos_activos": 2, "registros": 120 + 40})
        self.assertEqual(data["ultimas_modificaciones"], [])            # sin operaciones completadas no hay nada que mostrar (la fecha de la tabla ya no cuenta)

        for forbidden in ("proj", "raw", "t_c1", "proyecto_bigquery", "tabla", "dataset", "c3", "Historico", "Antiguo"):
            self.assertNotIn(forbidden, json.dumps(data, default=str))

    def test_editor_con_un_catalogo(self):
        data = self.overview(EDITOR, "EDITOR")

        self.assertEqual(data["indicadores"]["catalogos_activos"], 1)
        self.assertEqual(data["indicadores"]["registros"], 120)
        self.assertEqual(len(self.client.jobs), 3)               # catalogos + preferencias + ultimas modificaciones: nada mas

    def test_admin_recibe_administracion_y_super_admin_tambien(self):
        for user, role in ((ADMIN, "ADMIN"), (SUPER, "SUPER_ADMIN")):
            self.client.jobs.clear()
            data = self.overview(user, role)
            admin = data["administracion"]

            self.assertEqual(data["indicadores"]["catalogos_activos"], 4)
            self.assertEqual(admin["catalogos_inactivos"], 1)
            self.assertEqual(admin["usuarios"], {"activos": 4, "inactivos": 1})
            self.assertEqual(admin["solicitudes"], {"catalogos": 1, "usuarios": 2})
            self.assertEqual(admin["errores"], {"total": 3, "dias": 30})
            self.assertEqual(admin["actividad"][0]["usuario"], "Ana")
            self.assertEqual(len(self.client.jobs), 5)           # catalogos + preferencias + conteos + resumen administrativo + ultimas modificaciones

    def test_los_jobs_no_crecen_con_el_numero_de_catalogos(self):
        many = [catalog(f"x{index}", f"Catalogo {index}") for index in range(60)]

        with mock.patch.object(sys.modules[__name__], "CATALOGS", many), \
                mock.patch.object(sys.modules[__name__], "SNAPSHOTS", {row["catalogo_id"]: {"state": "ready", "num_rows": 1, "modified": MODIFIED} for row in many}):
            self.client.jobs.clear()
            self.overview(ADMIN, "ADMIN")

        self.assertLessEqual(len(self.client.jobs), 4)

    def test_sin_perfil_las_solicitudes_de_usuarios_no_se_inventan(self):
        self.client.profile_missing = True
        data = self.overview(ADMIN, "ADMIN")

        self.assertIsNone(data["administracion"]["solicitudes"]["usuarios"])

    def test_un_total_que_no_se_puede_calcular_no_se_suma(self):
        self.client.union_error = RuntimeError("fallo")
        data = self.overview(VIEWER, "VIEWER")

        self.assertIsNone(data["indicadores"]["registros"])

    def test_inicio_no_ejecuta_consultas_analiticas(self):
        self.overview(ADMIN, "ADMIN")

        self.assertFalse(any("DATE(fecha_evento" in sql or "UPPER(uo.rol)" in sql for sql, _ in self.client.jobs))


class Preferences(Base):
    def test_favoritos_y_frecuentes_sin_duplicados_y_solo_autorizados(self):
        self.client.preferences["rows"] = [
            preference("c1", favorite=True, uses=9), preference("c2", uses=5, days=2), preference("c3", uses=7, days=1), preference("c4", favorite=True, uses=9),
        ]
        data = self.overview(VIEWER, "VIEWER")

        self.assertEqual([item["catalogo_id"] for item in data["favoritos"]], ["c1"])
        self.assertEqual([item["catalogo_id"] for item in data["frecuentes"]], ["c2"])          # c1 ya es favorito; c3 y c4 no estan asignados al VIEWER

    def test_un_acceso_revocado_desaparece_de_inmediato(self):
        self.client.preferences["rows"] = [preference("c2", favorite=True, uses=3)]
        narrowed = person("viewer", "VIEWER", ["c1"])
        data = self.overview(narrowed, "VIEWER")

        self.assertEqual((data["favoritos"], data["frecuentes"]), ([], []))

    def test_reglas_de_frecuencia(self):
        authorized = {"c1", "c2", "c3", "c4", "c5", "c6"}
        items = {
            "c1": {"favorito": False, "usos": 2, "dias": 1},          # pocos usos
            "c2": {"favorito": False, "usos": 3, "dias": 61},         # demasiado antiguo
            "c3": {"favorito": False, "usos": 8, "dias": 5},
            "c4": {"favorito": False, "usos": 4, "dias": 1},
            "c5": {"favorito": False, "usos": 4, "dias": 0},
            "c6": {"favorito": False, "usos": 3, "dias": None},       # sin ultimo uso
        }
        _, frequent = prefs.split({"items": items}, authorized)

        self.assertEqual(frequent, ["c3", "c5", "c4"])

    def test_la_frecuencia_cuenta_los_accesos_de_los_ultimos_30_dias(self):
        items = {
            "c1": {"favorito": False, "usos": 40, "dias": 1, "recientes": 2},     # muchos usos antiguos pero pocos recientes
            "c2": {"favorito": False, "usos": 3, "dias": 1, "recientes": 3},
            "c3": {"favorito": False, "usos": 9, "dias": 2, "recientes": 7},
        }
        _, frequent = prefs.split({"items": items}, set(items))

        self.assertEqual(frequent, ["c3", "c2"])
        self.assertEqual((prefs.FAVORITE_LIMIT, prefs.FREQUENT_LIMIT, prefs.FREQUENT_WINDOW_DAYS), (5, 5, 30))

    def test_la_lectura_pide_la_ventana_movil_y_sin_la_columna_usa_el_acumulado(self):
        self.client.preferences["rows"] = [preference("c2", uses=4, days=3, recent=4)]
        data = prefs.read("viewer", ORG)

        self.assertIn("INTERVAL 30 DAY", self.client.jobs[-1][0])
        self.assertIn("IF(accesos IS NULL, NULL,", self.client.jobs[-1][0])          # fila anterior a la migracion: sin historial, no cero
        self.assertEqual(data["items"]["c2"]["recientes"], 4)

        real = self.client.query

        def without_column(sql, job_config=None, **kwargs):
            if "JSON_VALUE_ARRAY" in sql:
                raise BadRequest("Unrecognized name: accesos at [3:1]")

            return real(sql, job_config=job_config, **kwargs)

        self.client.query = without_column
        self.client.preferences["rows"] = [preference("c2", uses=4, days=3, recent=None)]
        fallback = prefs.read("viewer", ORG)

        self.assertIsNone(fallback["items"]["c2"]["recientes"])
        self.assertEqual(prefs.split(fallback, {"c2"})[1], ["c2"])                          # 4 usos y ultimo uso dentro de 30 dias

    def test_una_fila_migrada_sin_historial_conserva_sus_frecuentes(self):
        # Tras agregar `accesos`, las filas existentes lo tienen NULL: la lectura devuelve recientes=None y se usa el acumulado dentro de la ventana, no cero.
        self.client.preferences["rows"] = [preference("c2", uses=4, days=3, recent=None), preference("c3", uses=9, days=45, recent=None)]
        data = prefs.read("viewer", ORG)

        self.assertEqual(prefs.split(data, {"c2", "c3"})[1], ["c2"])                # c3: ultimo uso fuera de los 30 dias

    def test_contar_un_uso_guarda_la_marca_de_tiempo_y_poda_lo_anterior_a_30_dias(self):
        prefs.record_use("viewer", ORG, "c1")
        sql = self.client.jobs[-1][0]

        self.assertIn("accesos = origen.accesos_nuevos", sql)
        self.assertNotIn("destino.accesos", sql)                    # BigQuery no admite subconsultas correlacionadas en el UPDATE (validado en DEV)
        self.assertIn("INTERVAL 30 DAY", sql)
        self.assertIn("INTERVAL 30 MINUTE", sql)

    def test_el_limite_de_frecuentes(self):
        items = {f"c{index}": {"favorito": False, "usos": 10 + index, "dias": 1} for index in range(8)}

        self.assertEqual(len(prefs.split({"items": items}, set(items))[1]), prefs.FREQUENT_LIMIT)

    def test_sin_tabla_las_preferencias_no_estan_disponibles_y_el_inicio_funciona(self):
        self.client.preferences["available"] = False
        data = self.overview(VIEWER, "VIEWER")

        self.assertFalse(data["favoritos_disponibles"])
        self.assertEqual(data["favoritos"], [])

    def test_fijar_un_favorito_sin_tabla_es_503_y_contar_uso_no_falla(self):
        def missing(*args, **kwargs):
            raise NotFound("tabla")

        with mock.patch.object(prefs, "bigquery_service", SimpleNamespace(client=SimpleNamespace(query=missing))):
            with self.assertRaises(HTTPException) as caught:
                prefs.set_favorite("u", ORG, "c1", True)

            self.assertEqual(caught.exception.status_code, 503)
            prefs.record_use("u", ORG, "c1")

    def test_el_uso_se_cuenta_como_mucho_cada_30_minutos(self):
        prefs.record_use("u", ORG, "c1")
        sql, params = self.client.jobs[-1]

        self.assertIn("INTERVAL 30 MINUTE", sql)
        self.assertEqual(params, {"usuario_id": "u", "organizacion_id": ORG, "catalogo_id": "c1"})


class UseThrottle(Base):
    """PERF-4: una apertura ya contada por este proceso no lanza otra MERGE durante 30 minutos."""

    def counted(self, affected):
        real = self.client.query

        def query(sql, job_config=None, **kwargs):
            result = real(sql, job_config=job_config, **kwargs)
            result.num_dml_affected_rows = affected
            return result

        self.client.query = query

    def merges(self):
        return [sql for sql, _ in self.client.jobs if "MERGE" in sql]

    def test_una_apertura_contada_no_repite_la_merge(self):
        self.counted(1)
        prefs.record_use("u", ORG, "c1")
        prefs.record_use("u", ORG, "c1")
        prefs.record_use("u", ORG, "c1")

        self.assertEqual(len(self.merges()), 1)

    def test_si_la_merge_no_conto_la_siguiente_apertura_vuelve_a_bigquery(self):
        self.counted(0)
        prefs.record_use("u", ORG, "c1")
        prefs.record_use("u", ORG, "c1")

        self.assertEqual(len(self.merges()), 2)

    def test_el_filtro_es_por_persona_organizacion_y_catalogo(self):
        self.counted(1)
        prefs.record_use("u", ORG, "c1")
        prefs.record_use("u", ORG, "c2")
        prefs.record_use("otra", ORG, "c1")
        prefs.record_use("u", "otra-org", "c1")

        self.assertEqual(len(self.merges()), 4)

    def test_el_filtro_vence_con_la_espera_de_30_minutos(self):
        self.assertEqual(prefs._counted_uses.default_ttl, prefs.USE_COOLDOWN_MINUTES * 60)

    def test_sin_tabla_no_se_recuerda_la_apertura(self):
        def missing(*args, **kwargs):
            raise NotFound("tabla")

        with mock.patch.object(prefs, "bigquery_service", SimpleNamespace(client=SimpleNamespace(query=missing))):
            prefs.record_use("u", ORG, "c1")

        self.assertFalse(prefs._counted_uses.get(("u", ORG, "c1"))[0])


class Analytics(Base):
    PERIOD = {"tipo": "month", "desde": "2026-12-01", "hasta": "2026-12-03", "zona": "America/Hermosillo"}

    def test_viewer_solo_recibe_la_distribucion_y_no_se_ejecutan_consultas_temporales(self):
        data = ds.dashboard_service.analytics(VIEWER, ORG, "VIEWER", self.PERIOD)

        self.assertFalse(data["tiene_metricas_temporales"])
        self.assertNotIn("administracion", data)
        self.assertEqual([(item["nombre"], item["registros"]) for item in data["distribucion_registros"]], [("Agencias", 120), ("Bajas", 40)])
        self.assertFalse(any("DATE(fecha_evento" in sql for sql, _ in self.client.jobs))

    def test_admin_recibe_las_series_y_el_periodo_llega_como_parametros(self):
        self.client.temporal_rows = [{"dia": datetime.date(2026, 12, 2), "accion": "CREATE_RECORD", "resultado": "SUCCESS", "n": 4}]
        data = ds.dashboard_service.analytics(ADMIN, ORG, "ADMIN", self.PERIOD)
        temporal = next(params for sql, params in self.client.jobs if "DATE(fecha_evento" in sql)

        self.assertTrue(data["tiene_metricas_temporales"])
        self.assertEqual(temporal, {"organizacion_id": ORG, "desde": datetime.date(2026, 12, 1), "hasta": datetime.date(2026, 12, 3)})
        self.assertEqual([day["altas"] for day in data["administracion"]["actividad_registros"]], [0, 4, 0])
        self.assertEqual(data["administracion"]["usuarios"][1], {"rol": "VIEWER", "activos": 3, "inactivos": 1})
        self.assertLessEqual(len(self.client.jobs), 4)

    def test_la_distribucion_no_depende_del_periodo(self):
        other = {**self.PERIOD, "desde": "2026-11-01"}
        first = ds.dashboard_service.analytics(VIEWER, ORG, "VIEWER", self.PERIOD)["distribucion_registros"]
        second = ds.dashboard_service.analytics(VIEWER, ORG, "VIEWER", other)["distribucion_registros"]

        self.assertEqual(first, second)

    def test_un_total_no_calculable_viaja_como_none(self):
        self.client.union_error = RuntimeError("fallo")
        data = ds.dashboard_service.analytics(VIEWER, ORG, "VIEWER", self.PERIOD)

        self.assertEqual([item["registros"] for item in data["distribucion_registros"]], [120, None])


def event(cid, name, action, who, when):
    return {"accion": action, "fecha_evento": when, "catalogo_id": cid, "catalogo": name, "usuario": who}


class RecentModifications(Base):
    WHEN = datetime.datetime(2026, 12, 10, 9, 30, tzinfo=datetime.timezone.utc)

    def test_solo_operaciones_completadas_de_catalogos_autorizados_con_responsable(self):
        self.client.modifications = [event("c1", "Agencias", "CREATE_RECORD", "Ana", self.WHEN), event("c2", "Bajas", "IMPORT_RECORDS", "Beto", self.WHEN)]
        data = self.overview(VIEWER, "VIEWER")
        sql, params = next(job for job in self.client.jobs if "e.resultado = 'SUCCESS'" in job[0])

        self.assertEqual(params["catalogos"], ["c1", "c2"])                                  # el alcance del VIEWER, no todos los de la organizacion
        self.assertIn("e.resultado = 'SUCCESS'", sql)                                         # un intento fallido nunca es una modificacion
        self.assertNotIn("FAILURE", sql)
        self.assertEqual(
            [(item["catalogo"], item["operacion"], item["responsable"]) for item in data["ultimas_modificaciones"]],
            [("Agencias", "altas", "Ana"), ("Bajas", "importaciones", "Beto")],
        )
        self.assertEqual(data["ultimas_modificaciones"][0]["fecha"], self.WHEN.isoformat())
        self.assertNotIn("proj", json.dumps(data, default=str))

    def test_admin_las_ve_de_toda_la_organizacion_y_son_cinco_como_maximo(self):
        self.overview(ADMIN, "ADMIN")
        sql, params = next(job for job in self.client.jobs if "e.resultado = 'SUCCESS'" in job[0])

        self.assertNotIn("catalogos", params)
        self.assertIn("LIMIT 5", sql)

    def test_un_viewer_sin_catalogos_activos_no_consulta_la_auditoria(self):
        self.overview(person("viewer", "VIEWER", ["c4"]), "VIEWER")                       # c4 esta inactivo

        self.assertFalse(any("e.resultado = 'SUCCESS'" in job[0] for job in self.client.jobs))


class CacheAndRefresh(Base):
    def test_el_resultado_se_reutiliza_y_la_actualizacion_manual_lo_recalcula(self):
        self.overview(VIEWER, "VIEWER")
        first = len(self.client.jobs)
        self.client.jobs.clear()
        again = self.overview(VIEWER, "VIEWER")

        self.assertEqual(len(self.client.jobs), 1)                                          # solo las preferencias (siempre frescas); catalogos, conteos y modificaciones no
        self.assertGreater(first, 1)
        self.client.jobs.clear()
        refreshed = ds.dashboard_service.overview(VIEWER, ORG, "VIEWER", refresh=True)

        self.assertEqual(len(self.client.jobs), first)
        self.assertEqual(again["indicadores"], refreshed["indicadores"])
        self.assertTrue(refreshed["actualizado"])

    def test_la_cache_no_se_comparte_entre_alcances_distintos(self):
        self.overview(VIEWER, "VIEWER")
        self.client.jobs.clear()
        data = self.overview(EDITOR, "EDITOR")

        self.assertEqual(data["indicadores"]["catalogos_activos"], 1)                       # no recibe lo calculado para el VIEWER (2 catalogos)
        self.assertGreater(len(self.client.jobs), 1)

    def test_un_acceso_retirado_cambia_la_clave_y_no_sirve_datos_viejos(self):
        self.overview(VIEWER, "VIEWER")
        narrowed = person("viewer", "VIEWER", ["c1"])
        data = self.overview(narrowed, "VIEWER")

        self.assertEqual(data["indicadores"]["catalogos_activos"], 1)

    def test_los_favoritos_se_leen_siempre_frescos(self):
        self.overview(VIEWER, "VIEWER")
        self.client.preferences["rows"] = [preference("c1", favorite=True)]
        data = self.overview(VIEWER, "VIEWER")

        self.assertEqual([item["catalogo_id"] for item in data["favoritos"]], ["c1"])


class General(Base):
    def general(self, user, **kwargs):
        return ds.dashboard_service.general(user, **kwargs)

    def test_viewer_recibe_solo_indicadores_comunes_y_una_tarjeta_por_organizacion(self):
        data = self.general(VIEWER)

        self.assertEqual(data["indicadores"], {"organizaciones": 1, "catalogos_disponibles": 2, "catalogos_activos": 2, "registros": 160})
        self.assertEqual(data["organizaciones"], [{"organizacion_id": ORG, "nombre": "Org A", "catalogos": 2, "registros": 160}])
        self.assertNotIn("administracion", data)
        self.assertNotIn("proj", json.dumps(data, default=str))

    def test_admin_recibe_los_indicadores_administrativos_con_una_sola_consulta(self):
        data = self.general(ADMIN)

        self.assertEqual(data["indicadores"]["catalogos_activos"], 4)
        self.assertEqual(data["administracion"]["catalogos_inactivos"], 1)
        self.assertEqual(data["administracion"]["usuarios"], {"activos": 4, "inactivos": 1})
        self.assertEqual(data["administracion"]["solicitudes"], {"catalogos": 1, "usuarios": 2})
        self.assertEqual(data["administracion"]["errores"], {"total": 3, "dias": 30})
        self.assertEqual(sum(1 for job in self.client.jobs if "usuarios_activos" in job[0]), 1)
        self.assertEqual(self.client.jobs[next(i for i, job in enumerate(self.client.jobs) if "usuarios_activos" in job[0])][1]["organizaciones"], [ORG])

    def test_los_usuarios_se_cuentan_una_vez_en_una_sola_consulta_para_todas_las_organizaciones(self):
        self.client.organizations = [{"organizacion_id": "orgA", "nombre": "Org A"}, {"organizacion_id": "orgB", "nombre": "Org B"}]
        person_admin = {"usuario_id": "admin", "is_super_admin": False, "roles": [{"organizacion_id": "orgA", "rol": "ADMIN"}, {"organizacion_id": "orgB", "rol": "ADMIN"}], "catalog_grants": []}

        with mock.patch.object(ds.dashboard_service, "catalog_rows_many", lambda ids: [{**row, "organizacion_id": "orgA"} for row in CATALOGS]):
            self.general(person_admin)

        summary = [job for job in self.client.jobs if "usuarios_activos" in job[0]]

        self.assertEqual(len(summary), 1)
        self.assertEqual(summary[0][1]["organizaciones"], ["orgA", "orgB"])
        self.assertIn("SELECT DISTINCT uo.usuario_id", summary[0][0])                           # una persona en varias organizaciones cuenta una vez

    def test_sin_organizaciones_visibles_no_hay_consultas_de_catalogos(self):
        nobody = {"usuario_id": "x", "is_super_admin": False, "roles": [], "catalog_grants": []}
        data = self.general(nobody)

        self.assertEqual(data["indicadores"], {"organizaciones": 0, "catalogos_disponibles": 0, "catalogos_activos": 0, "registros": 0})
        self.assertEqual(self.client.jobs, [])

    def test_super_admin_ve_todas_y_la_cache_se_recalcula_con_refresh(self):
        self.general(SUPER)
        first = len(self.client.jobs)
        self.client.jobs.clear()
        self.general(SUPER)

        self.assertEqual(len(self.client.jobs), 0)
        self.general(SUPER, refresh=True)

        self.assertEqual(len(self.client.jobs), first)

    def test_un_total_que_no_se_puede_calcular_es_nulo_y_no_se_suma_como_cero(self):
        self.client.union_error = RuntimeError("fallo")
        data = self.general(VIEWER)

        self.assertIsNone(data["indicadores"]["registros"])
        self.assertIsNone(data["organizaciones"][0]["registros"])


class FavoriteLimit(unittest.TestCase):
    def call(self, favorites, target="cNuevo", user=VIEWER):
        from app.routes import dashboard as route

        items = {catalog_id: {"favorito": True, "usos": 0, "dias": None, "recientes": None} for catalog_id in favorites}
        saved = []

        with mock.patch.object(route, "authorize_catalog"), \
                mock.patch.object(route.catalog_preferences, "read", return_value={"available": True, "items": items}), \
                mock.patch.object(route.catalog_preferences, "set_favorite", side_effect=lambda *args: saved.append(args)):
            return route.add_favorite(ORG, target, user), saved

    def test_hasta_cinco_favoritos_por_organizacion(self):
        everyone = person("admin", "ADMIN")
        result, saved = self.call(["a", "b", "c", "d"], user=everyone)

        self.assertEqual(result["favorito"], True)
        self.assertEqual(len(saved), 1)

    def test_el_sexto_se_rechaza_con_un_mensaje_amigable_y_no_se_guarda(self):
        everyone = person("admin", "ADMIN")

        with self.assertRaises(HTTPException) as caught:
            self.call(["a", "b", "c", "d", "e"], user=everyone)

        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.detail, prefs.MSG_FAVORITE_LIMIT)
        self.assertNotRegex(caught.exception.detail, r"(?i)bigquery|dataset|tabla")

    def test_volver_a_fijar_uno_ya_fijado_no_cuenta_dos_veces(self):
        everyone = person("admin", "ADMIN")
        result, saved = self.call(["a", "b", "c", "d", "e"], target="e", user=everyone)

        self.assertEqual(len(saved), 1)

    def test_los_favoritos_de_catalogos_sin_acceso_no_cuentan(self):
        narrowed = person("viewer", "VIEWER", ["c1", "c2"])
        result, saved = self.call(["x1", "x2", "x3", "x4", "x5", "c1"], target="c2", user=narrowed)

        self.assertEqual(len(saved), 1)


class Migration(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(SCRIPTS))

        import migrate_dashboard_schema as migration

        self.migration = migration

    def test_es_aditiva_y_el_dry_run_no_ejecuta(self):
        client = mock.Mock()
        described = {"preferencias_catalogo": None, "catalogos_campos": {"campo_id": "STRING"}}

        with mock.patch.object(self.migration, "describe", side_effect=lambda c, table: described[table.rsplit(".", 1)[1]]):
            result = self.migration.run(client, False, out=lambda *_: None, dataset="base-maestra-gn.catalog_manager_dev")

        client.query.assert_not_called()
        self.assertEqual(len(result["statements"]), 2)
        self.assertNotRegex(" ".join(result["statements"]), r"\b(DROP|DELETE|INSERT|UPDATE|TRUNCATE)\b")
        self.assertIn("ADD COLUMN IF NOT EXISTS descripcion STRING", result["statements"][1])
        self.assertTrue(all("`base-maestra-gn.catalog_manager_dev." in statement for statement in result["statements"]))

    def test_si_todo_existe_no_hay_nada_que_hacer_y_un_esquema_distinto_detiene(self):
        columns = dict(self.migration.PREFERENCE_COLUMNS)
        existing = {"preferencias_catalogo": columns, "catalogos_campos": {"descripcion": "STRING"}}

        with mock.patch.object(self.migration, "describe", side_effect=lambda c, table: existing[table.rsplit(".", 1)[1]]):
            self.assertEqual(self.migration.run(mock.Mock(), False, out=lambda *_: None)["statements"], [])

        existing["preferencias_catalogo"] = {**columns, "usos": "STRING"}

        with mock.patch.object(self.migration, "describe", side_effect=lambda c, table: existing[table.rsplit(".", 1)[1]]), self.assertRaises(SystemExit):
            self.migration.run(mock.Mock(), False, out=lambda *_: None)

    def test_una_tabla_creada_antes_sin_accesos_solo_agrega_esa_columna(self):
        columns = {name: kind for name, kind in self.migration.PREFERENCE_COLUMNS.items() if name != "accesos"}
        existing = {"preferencias_catalogo": columns, "catalogos_campos": {"descripcion": "STRING"}}

        with mock.patch.object(self.migration, "describe", side_effect=lambda c, table: existing[table.rsplit(".", 1)[1]]):
            statements = self.migration.run(mock.Mock(), False, out=lambda *_: None, dataset="base-maestra-gn.catalog_manager_dev")["statements"]

        self.assertEqual(len(statements), 1)
        self.assertRegex(statements[0], r"^ALTER TABLE `base-maestra-gn\.catalog_manager_dev\.preferencias_catalogo` ADD COLUMN IF NOT EXISTS accesos STRING$")

    def test_no_toca_produccion_sin_el_entorno_explicito(self):
        import _environment

        with mock.patch("builtins.print"), self.assertRaises(SystemExit):
            _environment.control_dataset(None, True, "migrate_dashboard_schema")


if __name__ == "__main__":
    unittest.main()
