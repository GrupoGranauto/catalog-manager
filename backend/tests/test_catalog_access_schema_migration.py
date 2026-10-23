"""Migracion aditiva del modelo de acceso por catalogo (scripts/migrate_catalog_access_schema.py). Sin red: un cliente de BigQuery simulado.

    python -m unittest discover -s tests -v
"""

import importlib.util
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

from google.api_core.exceptions import NotFound

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
SCRIPT = SCRIPTS / "migrate_catalog_access_schema.py"


def load_script():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))

    spec = importlib.util.spec_from_file_location("migrate_catalog_access_schema", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


mig = load_script()

ORG_COLUMNS = {"organizacion_id": "STRING", "nombre": "STRING", "codigo": "STRING", "proyecto_bigquery": "STRING", "dataset_catalogos": "STRING",
               "activo": "BOOL", "fecha_creacion": "TIMESTAMP", "fecha_actualizacion": "TIMESTAMP", "ruta_ftp_base": "STRING", "url_publica_base": "STRING"}


class FakeClient:
    """Interpreta solo las sentencias que emite el script; guarda todo lo ejecutado."""

    def __init__(self):
        self.tables = {mig.ORGANIZATIONS: dict(ORG_COLUMNS), mig.USER_ORGANIZATION: {"rol": "STRING", "activo": "BOOL"}}
        self.rows = {mig.ORGANIZATIONS: 11}
        self.assignments = {"admin": 6, "editor": 0, "viewer": 0}
        self.executed = []

    def get_table(self, name):
        if name not in self.tables:
            raise NotFound("no existe")

        return SimpleNamespace(schema=[SimpleNamespace(name=k, field_type=v) for k, v in self.tables[name].items()])

    def query(self, sql):
        create = re.match(r"CREATE TABLE IF NOT EXISTS `([^`]+)`", sql)
        alter = re.match(r"ALTER TABLE `([^`]+)` ADD COLUMN IF NOT EXISTS (\w+) (\w+)", sql)
        counted = re.match(r"SELECT COUNT\(\*\) AS n FROM `([^`]+)`", sql)
        result = []

        if create:
            self.executed.append(sql)
            if create.group(1) not in self.tables:
                self.tables[create.group(1)] = dict(re.findall(r"^  (\w+) (\w+)", sql, re.MULTILINE))
                self.rows[create.group(1)] = 0
        elif alter:
            self.executed.append(sql)
            self.tables[alter.group(1)].setdefault(alter.group(2), alter.group(3))
        elif counted:
            result = [{"n": self.rows.get(counted.group(1), 0)}]
        elif sql.startswith("SELECT COUNTIF"):
            result = [self.assignments]
        else:
            raise AssertionError(f"sentencia inesperada: {sql[:60]}")

        return SimpleNamespace(result=lambda: result)


def quiet(client, apply):
    lines = []

    return mig.run(client, apply, out=lines.append), "\n".join(lines)


class DryRun(unittest.TestCase):
    def test_dry_run_no_modifica_nada(self):
        client = FakeClient()
        before = {k: dict(v) for k, v in client.tables.items()}

        report, text = quiet(client, apply=False)

        self.assertEqual(client.executed, [])
        self.assertEqual(client.tables, before)
        self.assertEqual(len(report["statements"]), 3)
        self.assertIn("Dry-run", text)
        self.assertNotIn("POSTCHECK", text)

    def test_el_precheck_muestra_lo_que_creara(self):
        _, text = quiet(FakeClient(), apply=False)

        for table in ("usuario_catalogo", "organizacion_dominios"):
            self.assertIn(f"catalog_manager.{table}: exists=False action=CREATE", text)
        self.assertIn("organizaciones.logo_ruta: exists=False action=ADD COLUMN", text)


class Apply(unittest.TestCase):
    def test_la_primera_aplicacion_crea_solo_lo_ausente(self):
        client = FakeClient()

        report, text = quiet(client, apply=True)

        self.assertEqual(len(client.executed), 3)
        self.assertEqual(client.tables[mig.ORGANIZATIONS]["logo_ruta"], "STRING")
        for table in mig.TABLES:
            self.assertEqual(list(client.tables[table]), list(mig.TABLES[table][0]))
        self.assertIn("POSTCHECK", text)
        self.assertTrue(report["preserved"])

    def test_la_segunda_aplicacion_no_hace_nada(self):
        client = FakeClient()
        quiet(client, apply=True)
        executed = len(client.executed)
        snapshot = {k: dict(v) for k, v in client.tables.items()}

        report, text = quiet(client, apply=True)

        self.assertEqual(len(client.executed), executed)
        self.assertEqual(client.tables, snapshot)
        self.assertEqual(report["statements"], [])
        self.assertIn("Nada que hacer", text)

    def test_acepta_los_nombres_de_tipo_que_informa_la_api_real(self):
        client = FakeClient()
        quiet(client, apply=True)
        for table in mig.TABLES:
            client.tables[table] = {k: ("BOOLEAN" if v == "BOOL" else v) for k, v in client.tables[table].items()}
        executed = len(client.executed)

        report, text = quiet(client, apply=True)

        self.assertEqual(report["statements"], [])
        self.assertEqual(len(client.executed), executed)
        self.assertIn("Nada que hacer", text)
        self.assertTrue(mig.same_type("BOOLEAN", "BOOL"))
        self.assertFalse(mig.same_type("STRING", "BOOL"))

    def test_las_filas_y_el_esquema_existentes_se_conservan(self):
        client = FakeClient()

        report, _ = quiet(client, apply=True)

        self.assertEqual(report["before"]["organizaciones"], 11)
        self.assertEqual(report["after"]["organizaciones"], 11)
        for name, kind in ORG_COLUMNS.items():
            self.assertEqual(client.tables[mig.ORGANIZATIONS][name], kind)

    def test_las_tablas_nuevas_nacen_vacias(self):
        client = FakeClient()

        report, _ = quiet(client, apply=True)

        self.assertEqual(report["rows"], {table: 0 for table in mig.TABLES})

    def test_las_asignaciones_actuales_no_cambian(self):
        client = FakeClient()

        report, _ = quiet(client, apply=True)

        self.assertEqual(report["before"]["asignaciones"], {"ADMIN": 6, "EDITOR": 0, "VIEWER": 0})
        self.assertEqual(report["after"]["asignaciones"], report["before"]["asignaciones"])


class Safety(unittest.TestCase):
    def test_nunca_se_emiten_sentencias_destructivas_ni_de_datos(self):
        client = FakeClient()
        quiet(client, apply=True)

        for statement in client.executed:
            self.assertRegex(statement, r"^(CREATE TABLE IF NOT EXISTS|ALTER TABLE .* ADD COLUMN IF NOT EXISTS)")
            for forbidden in ("DROP", "OR REPLACE", "TRUNCATE", "INSERT", "UPDATE ", "DELETE", "MERGE"):
                self.assertNotIn(forbidden, statement.upper())

    def test_no_se_altera_una_tabla_existente_con_otro_esquema(self):
        client = FakeClient()
        client.tables[next(iter(mig.TABLES))] = {"usuario_catalogo_id": "STRING"}

        with self.assertRaises(SystemExit):
            quiet(client, apply=True)

        self.assertEqual(client.executed, [])

    def test_un_tipo_distinto_detiene_la_migracion(self):
        client = FakeClient()
        client.tables[mig.ORGANIZATIONS]["logo_ruta"] = "INT64"

        with self.assertRaises(SystemExit):
            quiet(client, apply=True)

    def test_escribir_exige_environment_production_y_bdccenter(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn("require_environment", source)
        self.assertEqual(mig.ACCOUNT, "bdccenter@grupogranauto.mx")
        self.assertEqual(mig.PROJECT, "base-maestra-gn")
        with self.assertRaises(SystemExit):
            from _environment import require_environment

            require_environment(None, True)

    def test_el_esquema_sigue_el_modelo_aprobado(self):
        usuario_catalogo = mig.TABLES[f"{mig.DATASET}.usuario_catalogo"][0]
        dominios = mig.TABLES[f"{mig.DATASET}.organizacion_dominios"][0]

        self.assertEqual(list(usuario_catalogo), ["usuario_catalogo_id", "usuario_id", "organizacion_id", "catalogo_id", "activo", "creado_por",
                                                  "fecha_creacion", "fecha_actualizacion"])
        self.assertNotIn("rol", usuario_catalogo)                     # el rol vive solo en usuario_organizacion
        self.assertEqual(list(dominios), ["organizacion_dominio_id", "organizacion_id", "dominio", "activo", "principal", "creado_por",
                                          "fecha_creacion", "fecha_actualizacion"])
        self.assertEqual(mig.NULLABLE, {"creado_por", "fecha_actualizacion"})
        self.assertIn("creado_por STRING,", mig.ddl(f"{mig.DATASET}.usuario_catalogo"))
        self.assertIn("usuario_id STRING NOT NULL", mig.ddl(f"{mig.DATASET}.usuario_catalogo"))

    def test_no_inserta_dominios_ni_asignaciones(self):
        source = SCRIPT.read_text(encoding="utf-8")

        for forbidden in ("grupohuerpel", "INSERT INTO", "usuario_catalogo_id', "):
            self.assertNotIn(forbidden, source)

    def test_no_toca_la_logica_de_autorizacion(self):
        # usuario_catalogo lo consulta solo la resolucion de identidad (AuthService.get_user_catalog_grants); los dominios y el logo aun no.
        backend = ROOT / "backend" / "app"

        for path in backend.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if path.name not in ("auth_service.py", "access_service.py"):
                self.assertNotIn("usuario_catalogo", text, path.name)
            if path.name != "email_domains.py":                  # el servicio de dominios es el unico que lee/escribe esa tabla
                self.assertNotIn("organizacion_dominios", text, path.name)
            if path.name not in ("visibility.py", "branding_service.py"):   # visibility la clasifica INTERNAL_ONLY (nunca sale); branding_service es el unico que la lee/escribe
                self.assertNotIn("logo_ruta", text, path.name)


if __name__ == "__main__":
    unittest.main()
