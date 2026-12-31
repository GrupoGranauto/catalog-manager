"""A-29: identificadores dinamicos de BigQuery y nombres de campos reservados.

Los identificadores (proyecto / dataset / tabla / columna) no pueden ser parametros de BigQuery: se validan con una gramatica
estricta y se citan siempre. Los VALORES van siempre como parametros. Aqui se comprueba que:
  - un nombre invalido o reservado falla con 400 ANTES de llamar a BigQuery;
  - ningun texto de un cliente llega al SQL como identificador sin validar y citar;
  - un valor "malicioso" es un dato normal (parametro), no se bloquea.

    python -m unittest discover -s tests -v
"""

import os
import re
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.services import catalog_import_service as import_mod
    from app.services import catalog_service as mod
    from app.services import record_filters
    from app.services.catalog_service import catalog_service
    from app.utils import sql_identifiers as ids
    from app.utils.cache import metadata_cache

CAT = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"


def read_source(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()

INJECTIONS = [
    "x`; DROP TABLE foo; --",
    "x' OR '1'='1",
    "x); DELETE FROM foo WHERE (",
    "x -- comment",
    "x/*comment*/",
    "x\nDROP",
    "x\r\nDROP",
    "x\n",
    "project.dataset.table",
    "../x",
    "x\x00",
    "x\x00y",
    "`x`",
    "x``y",
    "x`",
    "`",
    "x;y",
    "x y",
    "x\ty",
    "Campoñ",
    "café",
    "Αbc",
    "",
    " ",
    "a" * 65,
]


def make_field(name, tipo="STRING", orden=1):
    return {"campo_id": "c-" + name, "nombre_campo": name, "etiqueta": name, "tipo": tipo,
            "obligatorio": False, "orden": orden, "activo": True}


class FakeJob:
    num_dml_affected_rows = 1

    def result(self):
        return []


class RecordingBQ:
    def __init__(self):
        self.statements = []
        self.configs = []

    def query(self, sql, job_config=None):
        self.statements.append(" ".join(sql.split()))
        self.configs.append(job_config)
        return FakeJob()

    def get_table(self, ref):
        if str(ref).endswith(".catalogos_campos"):      # CAT-LOOKUP etapa 2: metadata de llaves sin migrar
            from google.api_core.exceptions import NotFound

            raise NotFound(ref)

        raise AssertionError("no se esperaba get_table")


class Base(unittest.TestCase):
    fields = []

    def setUp(self):
        self.bq = RecordingBQ()
        self.catalog = {
            "catalogo_id": CAT, "organizacion_id": "orgA", "nombre": "A", "proyecto_bigquery": "p",
            "dataset_bigquery": "d", "tabla_bigquery": "t", "permite_imagenes": False,
            "campo_nombre_imagen": None, "ruta_imagenes": None, "activo": True,
        }
        patchers = [
            mock.patch.object(mod.bigquery_service, "client", self.bq),
            mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(self.catalog)),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: list(self.fields)),
            mock.patch.object(catalog_service, "get_catalog_organization_id", lambda cid: "orgA"),
            mock.patch.object(catalog_service, "get_organization", lambda oid: {
                "proyecto_bigquery": "p", "dataset_catalogos": "d", "ruta_ftp_base": None}),
            mock.patch.object(catalog_service, "assert_managed_table", lambda catalog: None),
            mock.patch.object(catalog_service, "assert_physical_columns", lambda *a, **k: None),     # el preflight de columnas se prueba en test_image_integrity
            mock.patch.object(catalog_service, "_assert_record_ownership", lambda *a, **k: None, create=True),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        metadata_cache.clear()
        self.addCleanup(metadata_cache.clear)

    def only_data_statements(self):
        return [s for s in self.bq.statements if s]

    def assertRejected(self, call, status=400, message=None):
        with self.assertRaises(HTTPException) as ctx:
            call()
        self.assertEqual(ctx.exception.status_code, status)
        if message:
            self.assertEqual(ctx.exception.detail, message)
        return ctx.exception


class Grammar(unittest.TestCase):
    def test_nombres_nuevos_validos(self):
        for name in ("NOMBRE", "nombre", "Campo_1", "A", "a" * 64, "APV_IMG", "fandi_img", "CAPTURISTA__IMG"):
            self.assertEqual(ids.validate_new_field_name(name), name)

    def test_inyecciones_se_rechazan_como_campo_nuevo(self):
        for text in INJECTIONS:
            with self.subTest(text=repr(text)):
                with self.assertRaises(HTTPException) as ctx:
                    ids.validate_new_field_name(text)
                self.assertEqual(ctx.exception.status_code, 400)
                self.assertEqual(ctx.exception.detail, ids.MSG_INVALID_FIELD)

    def test_no_texto_se_rechaza(self):
        for value in (None, 1, 1.5, b"abc", ["a"], {"a": 1}):
            with self.assertRaises(HTTPException):
                ids.validate_new_field_name(value)

    def test_nombre_nuevo_no_empieza_con_digito_guion_ni_guion_bajo(self):
        for text in ("1abc", "_abc", "-abc", "9"):
            with self.assertRaises(HTTPException):
                ids.validate_new_field_name(text)

    def test_nombre_nuevo_con_guion_o_punto_se_rechaza(self):
        for text in ("a-b", "a.b", "a b", "a$b", "a@b"):
            with self.assertRaises(HTTPException):
                ids.validate_new_field_name(text)

    def test_inyecciones_se_rechazan_como_columna_existente(self):
        for text in INJECTIONS:
            if text == "a" * 65:
                continue  # el largo de una columna legacy es mas amplio; la gramatica la acepta
            with self.subTest(text=repr(text)):
                with self.assertRaises(HTTPException) as ctx:
                    ids.quote_column(text)
                self.assertEqual(ctx.exception.status_code, 400)

    def test_columna_se_cita_con_comillas_invertidas(self):
        self.assertEqual(ids.quote_column("NOMBRE"), "`NOMBRE`")
        self.assertEqual(ids.quote_column("select"), "`select`")   # palabra clave: inofensiva citada

    def test_columna_legacy_con_guion_se_puede_operar_pero_no_crear(self):
        self.assertEqual(ids.quote_column("campo-viejo"), "`campo-viejo`")
        with self.assertRaises(HTTPException):
            ids.validate_new_field_name("campo-viejo")

    def test_componentes_de_tabla_se_validan_por_separado(self):
        self.assertEqual(ids.table_ref("p", "d", "t"), "p.d.t")
        self.assertEqual(ids.table_ref("mi-proyecto", "ds_1", "tabla-1"), "mi-proyecto.ds_1.tabla-1")
        for bad in ("p.d", "p`", "../x", "a b", "", "p;q", "p\nq"):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(HTTPException):
                    ids.table_ref(bad, "d", "t")
                with self.assertRaises(HTTPException):
                    ids.table_ref("p", bad, "t")
                with self.assertRaises(HTTPException):
                    ids.table_ref("p", "d", bad)

    def test_tipos_por_allowlist(self):
        for t in ids.SQL_TYPES:
            self.assertEqual(ids.sql_type(t.lower()), ids.SQL_TYPES[t])
        self.assertEqual(ids.sql_type("imagen"), "STRING")
        for bad in ("STRING); DROP TABLE x;--", "FLOAT64", "ARRAY<STRING>", "STRUCT", "", "JSON"):
            with self.assertRaises(HTTPException):
                ids.sql_type(bad)

    def test_tipos_coinciden_con_los_permitidos_por_el_servicio(self):
        self.assertEqual(set(ids.SQL_TYPES), set(mod.ALLOWED_FIELD_TYPES))


class Reserved(unittest.TestCase):
    def test_lista_real(self):
        self.assertEqual(
            set(ids.INTERNAL_COLUMNS),
            {"registro_id", "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por"},
        )
        for name in ("_PARTITIONTIME", "_PARTITIONDATE", "_TABLE_SUFFIX", "_FILE_NAME", "_ROW_TIMESTAMP"):
            self.assertIn(name, ids.RESERVED_FIELD_NAMES)

    def test_las_columnas_internas_son_las_que_usa_el_codigo(self):
        source = read_source(mod.__file__)
        for name in ids.INTERNAL_COLUMNS:
            self.assertIn(name, source)

    def test_cada_reservado_se_rechaza_en_cualquier_combinacion_de_mayusculas(self):
        for name in ids.INTERNAL_COLUMNS + ids.BIGQUERY_PSEUDOCOLUMNS:
            for variant in (name, name.upper(), name.lower(), name.title(), name.swapcase()):
                with self.subTest(variant=variant):
                    self.assertTrue(ids.is_reserved(variant))
                    with self.assertRaises(HTTPException) as ctx:
                        ids.validate_new_field_name(variant)
                    self.assertEqual(ctx.exception.status_code, 400)
                    self.assertIn(
                        ctx.exception.detail, (ids.MSG_RESERVED_FIELD, ids.MSG_INVALID_FIELD)
                    )

    def test_internas_dan_mensaje_de_reservado(self):
        for name in ids.INTERNAL_COLUMNS:
            with self.assertRaises(HTTPException) as ctx:
                ids.validate_new_field_name(name.upper())
            self.assertEqual(ctx.exception.detail, ids.MSG_RESERVED_FIELD)

    def test_pseudocolumnas_se_rechazan_por_gramatica_y_por_lista(self):
        for name in ids.BIGQUERY_PSEUDOCOLUMNS:
            self.assertIsNone(ids.FIELD_NAME.fullmatch(name))
            self.assertIn(name, ids.RESERVED_FIELD_NAMES)

    def test_ID_no_es_reservado(self):
        # ID es un campo de negocio existente (catalogo real); la columna interna es registro_id.
        self.assertFalse(ids.is_reserved("ID"))
        self.assertEqual(ids.validate_new_field_name("ID"), "ID")

    def test_nombres_reales_de_produccion_cumplen_la_politica(self):
        real = ["ID", "AGENCIA", "TELEFONO", "CAPTURISTA", "EMAIL", "FOTO", "CAPTURISTA__IMG", "CAPTURISTA_IMG",
                "NOMBRE", "NUM_EMPLEADO", "APV_IMG", "APV_R", "ACTIVO", "AGENCIA_R_M", "fandi_img", "EDAD",
                "FECHA_NACIMIENTO", "ASESOR_IMG"]
        for name in real:
            self.assertEqual(ids.validate_new_field_name(name), name)
            self.assertFalse(ids.is_reserved(name))


class CreateField(Base):
    fields = [make_field("Campo", orden=1), make_field("FOTO", "IMAGEN", orden=2)]

    def create(self, name, tipo="STRING", orden=9):
        return catalog_service.create_catalog_field(CAT, name, name, tipo, False, orden, "u")

    def test_invalido_o_inyeccion_falla_antes_de_bigquery(self):
        for text in INJECTIONS:
            with self.subTest(text=repr(text)):
                self.assertRejected(lambda: self.create(text), 400, ids.MSG_INVALID_FIELD)
        self.assertEqual(self.bq.statements, [])

    def test_reservado_falla_antes_de_bigquery(self):
        for name in ids.INTERNAL_COLUMNS + ids.BIGQUERY_PSEUDOCOLUMNS:
            for variant in (name, name.upper()):
                with self.subTest(variant=variant):
                    self.assertRejected(lambda: self.create(variant), 400)
        self.assertEqual(self.bq.statements, [])

    def test_reservado_en_minusculas_da_el_mensaje_claro(self):
        self.assertRejected(lambda: self.create("registro_id"), 400, ids.MSG_RESERVED_FIELD)
        self.assertRejected(lambda: self.create("Fecha_Creacion"), 400, ids.MSG_RESERVED_FIELD)

    def test_duplicado_sin_distinguir_mayusculas(self):
        for variant in ("Campo", "campo", "CAMPO", "cAMPO"):
            with self.subTest(variant=variant):
                self.assertRejected(lambda: self.create(variant), 409)
        self.assertEqual(self.bq.statements, [])

    def test_colision_con_campo_imagen_auxiliar(self):
        for variant in ("FOTO", "foto", "Foto"):
            with self.subTest(variant=variant):
                self.assertRejected(lambda: self.create(variant), 409)
        self.assertEqual(self.bq.statements, [])

    def test_tipo_invalido_falla_antes_de_bigquery(self):
        for tipo in ("FLOAT64", "STRING); DROP TABLE x;--", "ARRAY<STRING>", ""):
            with self.subTest(tipo=tipo):
                self.assertRejected(lambda: self.create("Nuevo", tipo), 400)
        self.assertEqual(self.bq.statements, [])

    def test_nombre_valido_inserta_el_nombre_como_parametro(self):
        self.bq.get_table = lambda ref: (_ for _ in ()).throw(mod.NotFound(ref))        # el catalogo aun no tiene tabla fisica
        self.create("NuevoCampo")
        self.assertEqual(len(self.bq.statements), 1)
        sql = self.bq.statements[0]
        self.assertNotIn("NuevoCampo", sql)
        params = {p.name: p.value for p in self.bq.configs[0].query_parameters}
        self.assertEqual(params["nombre_campo"], "NuevoCampo")

    def test_no_se_corrige_en_silencio(self):
        # "Mi Campo" no se convierte en MI_CAMPO: se rechaza.
        self.assertRejected(lambda: self.create("Mi Campo"), 400)
        self.assertEqual(self.bq.statements, [])


class CreateCatalog(Base):
    def create(self, naming):
        return catalog_service.create_catalog(
            "orgA", "Nombre", "desc", "tabla_x", permite_imagenes=True, campo_nombre_imagen=naming, user="u")

    def test_campo_nombre_imagen_invalido_no_deja_catalogo_huerfano(self):
        for text in ("x`; DROP TABLE foo; --", "registro_id", "FECHA_CREACION", "_PARTITIONTIME", "a b", "1x", "x" * 70):
            with self.subTest(text=text):
                self.assertRejected(lambda: self.create(text), 400)
        self.assertEqual(self.bq.statements, [], "ningun INSERT de catalogo antes de validar")


class RecordSql(Base):
    fields = [make_field("NOMBRE", orden=1), make_field("legacy-col", orden=2),
              make_field("FOTO", "IMAGEN", orden=3), make_field("EDAD", "INT64", orden=4)]

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(
            catalog_service, "_data_job_config",
            lambda op, catalog, params, kind="query": mock.Mock(query_parameters=params),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def last(self):
        return self.bq.statements[-1]

    def test_insert_cita_columnas_y_usa_parametros_posicionales(self):
        evil = "Robert'); DROP TABLE students;--"
        catalog_service.create_record(CAT, {"NOMBRE": evil, "legacy-col": "v", "EDAD": 5}, user="u")
        sql = self.last()
        self.assertIn("INSERT INTO `p.d.t`", sql)
        self.assertIn("( `registro_id`, `NOMBRE`, `legacy-col`, `EDAD`, `fecha_creacion`", sql)
        self.assertNotIn("Robert", sql)
        self.assertNotIn("DROP", sql)
        names = re.findall(r"@(\w+)", sql)
        for name in names:
            self.assertRegex(name, r"^[A-Za-z0-9_]+$")
        params = {p.name: p.value for p in self.bq.configs[-1].query_parameters} if self.bq.configs[-1] else {}
        self.assertIn(evil, params.values())

    def test_update_cita_columnas_y_el_valor_es_parametro(self):
        evil = "x' OR '1'='1"
        catalog_service.update_record(CAT, "rid-1", {"NOMBRE": evil, "legacy-col": "v"}, user="u")
        sql = self.last()
        self.assertIn("`NOMBRE` = @field_0", sql)
        self.assertIn("`legacy-col` = @field_1", sql)
        self.assertIn("`fecha_actualizacion` = CURRENT_TIMESTAMP()", sql)
        self.assertIn("`actualizado_por` = @actualizado_por", sql)
        self.assertNotIn("OR '1'", sql)

    def test_update_con_clave_no_declarada_se_rechaza_antes_de_bigquery(self):
        for key in ("NOMBRE`=1;--", "registro_id", "fecha_creacion", "x -- c", "../x", "x\x00"):
            with self.subTest(key=repr(key)):
                self.assertRejected(lambda: catalog_service.update_record(CAT, "r", {key: "v"}, user="u"))
        self.assertEqual(self.bq.statements, [])

    def test_insert_con_claves_no_declaradas_se_rechaza_antes_de_bigquery(self):
        for key in ("registro_id", "fecha_creacion", "evil`; DROP", "x -- c", "../x", "x\x00"):
            with self.subTest(key=repr(key)):
                self.assertRejected(lambda: catalog_service.create_record(CAT, {"NOMBRE": "Ana", key: "x"}, user="u"))
        self.assertEqual(self.bq.statements, [])
    def test_imagen_cita_la_columna(self):
        catalog_service.update_image_field(CAT, "rid-1", "FOTO", "ana.png", user="u")
        self.assertIn("SET `FOTO` = @filename", self.last())

    def test_imagen_con_nombre_de_columna_invalido_falla_antes_de_bigquery(self):
        for text in ("FOTO`; DROP", "x y", "../x", "FOTO\x00"):
            with self.subTest(text=repr(text)):
                self.assertRejected(lambda: catalog_service.update_image_field(CAT, "rid", text, "a.png", user="u"))
        self.assertEqual(self.bq.statements, [])


class PhysicalTable(Base):
    def test_create_table_cita_columnas(self):
        self.fields = [make_field("NOMBRE"), make_field("EDAD", "INT64", 2), make_field("FOTO", "IMAGEN", 3)]
        self.bq.get_table = lambda ref: (_ for _ in ()).throw(mod.NotFound(ref))
        catalog_service.create_physical_table(CAT)
        sql = [s for s in self.bq.statements if s.upper().startswith("CREATE")][0]
        self.assertIn("`registro_id` STRING NOT NULL", sql)
        self.assertIn("`NOMBRE` STRING", sql)
        self.assertIn("`EDAD` INT64", sql)
        self.assertIn("`FOTO` STRING", sql)

    def test_campo_heredado_que_choca_con_columna_interna_no_crea_tabla(self):
        for name in ("registro_id", "FECHA_CREACION", "Creado_Por"):
            with self.subTest(name=name):
                self.fields = [make_field(name)]
                self.assertRejected(lambda: catalog_service.create_physical_table(CAT), 400, ids.MSG_RESERVED_FIELD)
        self.assertEqual(self.bq.statements, [])

    def test_tipo_arbitrario_no_llega_al_ddl(self):
        self.fields = [make_field("NOMBRE", "STRING); DROP TABLE x;--")]
        self.assertRejected(lambda: catalog_service.create_physical_table(CAT))
        self.assertEqual(self.bq.statements, [])

    def test_nombre_de_tabla_con_punto_o_comilla_falla(self):
        for bad in ("t.x", "t`", "t;", "../t", "t u"):
            with self.subTest(bad=bad):
                self.catalog["tabla_bigquery"] = bad
                self.fields = [make_field("NOMBRE")]
                self.assertRejected(lambda: catalog_service.create_physical_table(CAT))
        self.assertEqual(self.bq.statements, [])


class Filters(unittest.TestCase):
    FIELDS = [make_field("NOMBRE"), make_field("EDAD", "INT64", 2), make_field("legacy-col", "STRING", 3)]

    def test_busqueda_y_filtros_son_parametros(self):
        evil = "x' OR '1'='1"
        cond = record_filters.build_condition(
            self.FIELDS, evil, [{"field": "EDAD", "min": 1, "max": 9}, {"field": "NOMBRE", "value": evil}])
        sql = cond.sql
        self.assertNotIn("OR '1'", sql)
        self.assertNotIn(evil, sql)
        self.assertIn("`NOMBRE`", sql)
    def test_columna_citada_y_validada(self):
        self.assertEqual(record_filters.column("legacy-col"), "`legacy-col`")
        for text in INJECTIONS:
            if text == "a" * 65:
                continue
            with self.subTest(text=repr(text)):
                with self.assertRaises(HTTPException):
                    record_filters.column(text)

    def test_filtro_sobre_campo_inexistente_o_con_inyeccion_se_rechaza(self):
        for key in ("NOMBRE`; DROP", "no_existe", "registro_id", "x -- c", "../x", "x\x00"):
            with self.subTest(key=repr(key)):
                with self.assertRaises(HTTPException) as ctx:
                    record_filters.build_condition(self.FIELDS, None, [{"field": key, "value": "a"}])
                self.assertEqual(ctx.exception.status_code, 400)

    def test_no_hay_operadores_libres(self):
        # Los filtros son estructurados (from/to, min/max, value, values): una clave "op" del cliente no existe ni se usa.
        for op in ("OR 1=1", "; DROP", "LIKE", "<>"):
            built = record_filters.build_condition(self.FIELDS, None, [{"field": "NOMBRE", "op": op, "value": "a"}])
            self.assertNotIn(op, built.sql)
    def test_el_codigo_no_tiene_order_by_dirigido_por_el_cliente(self):
        # Cada ORDER BY es texto fijo del servidor: ningun f-string interpola una variable tras ORDER BY.
        for path in (mod.__file__, record_filters.__file__, import_mod.__file__):
            source = read_source(path)

            # La unica excepcion es el orden por columna de la lista: la expresion la construye `order_clause` (campo del catalogo y sentido validados), nunca el texto del cliente.
            allowed = 'ORDER BY {f"{ordering}, " if ordering else ""}'
            if path == mod.__file__:
                self.assertEqual(source.count(allowed), 1)
                self.assertEqual(re.findall(r"\bordering(?:, \w+)? = (\S+)", source), ["None", "order_clause(reference_read.annotate_fields(self.get_catalog_fields(catalog_id),"])
                source = source.replace(allowed, "ORDER BY ")

            self.assertIsNone(re.search(r"ORDER BY\s*\{", source), path)


class Imports(unittest.TestCase):
    def test_cabeceras_peligrosas_se_convierten_en_nombres_validos(self):
        used = set()
        headers = ["x`; DROP TABLE foo; --", "x' OR '1'='1", "x/*comment*/", "x\nDROP", "project.dataset.table", "../x",
                   "x\x00", "9 cuentas", "", None, "a" * 200, "café ñ"]
        out = [import_mod.sanitize_field_name(h, used) for h in headers]
        for name in out:
            self.assertEqual(ids.validate_new_field_name(name), name)
        self.assertEqual(len(set(n.upper() for n in out)), len(out))

    def test_cabecera_reservada_se_renombra_sin_chocar(self):
        used = set()
        names = [import_mod.sanitize_field_name(h, used) for h in
                 ("registro_id", "Fecha Creacion", "fecha_actualizacion", "creado_por", "ACTUALIZADO_POR", "_PARTITIONTIME")]
        for name in names:
            self.assertFalse(ids.is_reserved(name), name)
        self.assertEqual(names[0], "REGISTRO_ID_2")

    def test_duplicados_sin_distinguir_mayusculas(self):
        used = set()
        names = [import_mod.sanitize_field_name(h, used) for h in ("Campo", "campo", "CAMPO")]
        self.assertEqual(names, ["CAMPO", "CAMPO_2", "CAMPO_3"])

    def test_el_sufijo_respeta_el_maximo(self):
        used = set()
        names = [import_mod.sanitize_field_name("a" * 80, used) for _ in range(12)]
        for name in names:
            self.assertLessEqual(len(name), 64)
        self.assertEqual(len(set(names)), 12)

    def test_foto_auxiliar_no_choca_con_cabecera_foto(self):
        used = set()
        first = import_mod.sanitize_field_name("FOTO", used)
        second = import_mod.sanitize_field_name("FOTO", used)
        self.assertNotEqual(first, second)


class SourceInventory(unittest.TestCase):
    """Ningun identificador de columna entra en SQL sin pasar por quote_column (inventario de A-29)."""

    def test_no_quedan_columnas_sin_citar_en_dml_ddl(self):
        for path in (mod.__file__, import_mod.__file__):
            source = read_source(path)
            for pattern in (r'f"\{field_name\} = @', r'f"\{name\} STRING NOT NULL', r'f"ADD COLUMN \{name\}',
                            r'f"\{name\} \{bq_type\}'):
                self.assertIsNone(re.search(pattern, source), f"{path}: {pattern}")

    def test_la_regla_de_identificadores_vive_en_un_solo_lugar(self):
        for path in (mod.__file__, record_filters.__file__, import_mod.__file__):
            source = read_source(path)
            self.assertNotIn("A-Za-z0-9_-]+", source, path)


if __name__ == "__main__":
    unittest.main()
