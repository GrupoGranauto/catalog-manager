"""MOT-03: de que zona vienen las fechas y horas sin desfase de un archivo importado (CSV/XLSX antiguos y nuevos). Sin BigQuery."""

import asyncio
import datetime
import io
import os
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

import openpyxl
from openpyxl import Workbook

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.routes import catalogs as routes
    from app.services import catalog_import_service as imp
    from app.services import timestamp_source as ts
    from app.services.catalog_export_service import catalog_export_service
    from app.services.catalog_import_service import catalog_import_service

from test_import_records import ImportBase

UTC = datetime.timezone.utc


def utc(*parts, micro=0):
    return datetime.datetime(*parts, micro, tzinfo=UTC)


FIELDS = [{"nombre_campo": "NOMBRE", "tipo": "STRING"}, {"nombre_campo": "VISTO", "tipo": "TIMESTAMP"},
          {"nombre_campo": "CITA", "tipo": "DATETIME"}, {"nombre_campo": "ALTA", "tipo": "DATE"}]

# Medianoche de Hermosillo, medianoche UTC, cambios de dia/mes/ano, bisiesto y fraccion de segundo.
INSTANTS = (utc(2026, 1, 31, 21, 30), utc(2026, 1, 31, 7, 0), utc(2026, 2, 1, 6, 59, 59), utc(2026, 2, 1, 0, 0), utc(2026, 1, 1, 0, 0),
            utc(2028, 2, 29, 6, 0), utc(2026, 1, 31, 21, 30, 0, micro=123456), utc(2026, 1, 31, 21, 30, 0, micro=500000))


def record(moment):
    return {"NOMBRE": "Ana", "VISTO": moment, "CITA": datetime.datetime(2026, 1, 31, 14, 30), "ALTA": datetime.date(2026, 1, 31)}


def legacy_xlsx(records, *, creator=None, last_modified_by=None, sheet="Registros", extra_sheet=False):
    """Como exportaba la aplicacion ANTES de MOT-03: openpyxl en solo escritura, hoja «Registros», instantes en UTC sin zona."""

    book = Workbook(write_only=True)
    target = book.create_sheet(sheet)
    target.append(["NOMBRE", "VISTO", "CITA", "ALTA"])

    for row in records:
        target.append([row["NOMBRE"], row["VISTO"].replace(tzinfo=None) if row["VISTO"] else None, row["CITA"], row["ALTA"]])

    if extra_sheet:
        book.create_sheet("Otra")
    if creator is not None:
        book.properties.creator = creator
    if last_modified_by is not None:
        book.properties.lastModifiedBy = last_modified_by

    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def plain_xlsx(rows, sheet="Hoja1", creator="Ana Lopez"):
    book = Workbook()
    target = book.active
    target.title = sheet
    book.properties.creator = creator

    for row in rows:
        target.append(row)

    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def timestamps(name, content, declared=None):
    """El camino de la importacion: leer el archivo, resolver la zona y convertir como lo hace la validacion."""

    headers, rows = imp.parse_file(name, content)
    index = headers.index("VISTO")
    rows, source = ts.localize(rows, {index: "VISTO"}, name, content, declared)

    return [datetime.datetime.fromisoformat(imp.parse_value_strict(imp.cell_to_text(row[index]), "TIMESTAMP")[0]) for row in rows], source


class Evidence(unittest.TestCase):
    def test_exportacion_nueva_declara_hermosillo(self):
        content = catalog_export_service.build_xlsx(FIELDS, [record(INSTANTS[0])])

        self.assertEqual(ts.file_zone("a.xlsx", content), "America/Hermosillo")
        self.assertEqual(openpyxl.load_workbook(io.BytesIO(content)).properties.keywords, ts.MARKER)

    def test_la_plantilla_declara_hermosillo_tambien_despues_de_editarla(self):
        content = catalog_import_service.build_template({}, [{"nombre_campo": "VISTO", "tipo": "TIMESTAMP"}])
        book = openpyxl.load_workbook(io.BytesIO(content))
        book["Plantilla"].append([datetime.datetime(2026, 1, 31, 14, 30)])
        book.properties.lastModifiedBy = "Ana"
        buffer = io.BytesIO()
        book.save(buffer)

        self.assertEqual(ts.file_zone("plantilla.xlsx", buffer.getvalue()), "America/Hermosillo")

    def test_una_exportacion_anterior_no_se_reconoce_sola(self):
        """El nombre de la hoja y el autor `openpyxl` los puede tener cualquier archivo: se pide la zona."""

        content = legacy_xlsx([record(INSTANTS[0])])

        self.assertIsNone(ts.file_zone("export_2026-12-01.xlsx", content))

        with self.assertRaises(HTTPException) as raised:
            timestamps("a.xlsx", content)

        self.assertEqual(raised.exception.detail["code"], ts.ZONE_REQUIRED_CODE)

    def test_sin_evidencia_fiable_no_hay_zona(self):
        rows = [record(INSTANTS[0])]
        cases = {
            "exportacion anterior sin tocar": legacy_xlsx(rows),
            "editada en Excel": legacy_xlsx(rows, last_modified_by="Ana"),
            "otro autor": legacy_xlsx(rows, creator="Ana Lopez"),
            "otra hoja": legacy_xlsx(rows, sheet="Hoja1"),
            "hoja agregada": legacy_xlsx(rows, extra_sheet=True),
            "libro propio": plain_xlsx([["VISTO"], [datetime.datetime(2026, 1, 31, 14, 30)]]),
            "libro de openpyxl con otra hoja": plain_xlsx([["VISTO"]], creator="openpyxl"),
        }

        for label, content in cases.items():
            with self.subTest(label):
                self.assertIsNone(ts.file_zone("a.xlsx", content))

        self.assertIsNone(ts.file_zone("a.csv", b"VISTO\n2026-01-31 14:30:00\n"))
        self.assertIsNone(ts.file_zone("a.xlsx", b"no es un xlsx"))

    def test_zona_declarada(self):
        self.assertEqual(ts.resolve("a.csv", b"", "UTC"), ("UTC", "declarada"))
        self.assertEqual(ts.resolve("a.csv", b"", ""), (None, None))

        with self.assertRaises(HTTPException) as raised:
            ts.resolve("a.csv", b"", "America/Mexico_City")

        self.assertEqual(raised.exception.status_code, 400)

    def test_una_declaracion_no_contradice_al_archivo(self):
        new = catalog_export_service.build_xlsx(FIELDS, [record(INSTANTS[0])])

        with self.assertRaises(HTTPException):
            ts.resolve("a.xlsx", new, "UTC")

        self.assertEqual(ts.resolve("a.xlsx", new, "America/Hermosillo"), ("America/Hermosillo", "archivo"))

    def test_en_una_exportacion_anterior_manda_la_zona_declarada(self):
        content = legacy_xlsx([record(INSTANTS[0])])

        for declared in ("UTC", "America/Hermosillo"):
            self.assertEqual(ts.resolve("a.xlsx", content, declared), (declared, "declarada"))


class Instants(unittest.TestCase):
    """Exportar (antes o despues de MOT-03) y volver a importar conserva EXACTAMENTE el instante."""

    def test_archivos_nuevos(self):
        for name, build in (("a.csv", catalog_export_service.build_csv), ("a.xlsx", catalog_export_service.build_xlsx)):
            for moment in INSTANTS:
                with self.subTest(name=name, moment=moment):
                    values, _ = timestamps(name, build(FIELDS, [record(moment)]))
                    self.assertEqual(values, [moment])

    def test_xlsx_anterior_con_utc_declarado_conserva_el_instante_hasta_el_milisegundo(self):
        for moment in INSTANTS:
            with self.subTest(moment=moment):
                values, notice = timestamps("a.xlsx", legacy_xlsx([record(moment)]), "UTC")
                # Excel guarda milisegundos: la parte menor ya se habia perdido al exportar el archivo antiguo.
                self.assertEqual(values, [moment.replace(microsecond=moment.microsecond // 1000 * 1000)])
                self.assertEqual(notice, {"zona": "UTC", "origen": "declarada"})

    def test_un_archivo_propio_informa_su_zona(self):
        _, notice = timestamps("a.xlsx", catalog_export_service.build_xlsx(FIELDS, [record(INSTANTS[0])]))

        self.assertEqual(notice, {"zona": "America/Hermosillo", "origen": "archivo"})

    def test_csv_anterior_traia_desfase_y_no_necesita_evidencia(self):
        content = b"NOMBRE,VISTO\nAna,2026-01-31 21:30:00+00:00\nBea,2026-01-31 14:30:00-07:00\nCeci,2026-01-31T21:30:00Z\n"
        values, source = timestamps("export_antiguo.csv", content)

        self.assertEqual(values, [utc(2026, 1, 31, 21, 30)] * 3)
        self.assertIsNone(source)

    def test_cambio_de_dia_al_importar_una_fecha_sola(self):
        old, _ = timestamps("a.xlsx", legacy_xlsx([record(utc(2026, 2, 1, 0, 0))]), "UTC")
        self.assertEqual(old, [utc(2026, 2, 1, 0, 0)])                      # medianoche UTC: sigue siendo el 31 en Hermosillo, no se mueve

        declared, _ = timestamps("a.csv", b"VISTO\n2026-01-31\n", "America/Hermosillo")
        self.assertEqual(declared, [utc(2026, 1, 31, 7, 0)])

    def test_zona_declarada_para_un_csv_sin_desfase(self):
        content = b"VISTO\n2026-01-31 14:30:00\n"

        self.assertEqual(timestamps("a.csv", content, "America/Hermosillo")[0], [utc(2026, 1, 31, 21, 30)])
        self.assertEqual(timestamps("a.csv", content, "UTC")[0], [utc(2026, 1, 31, 14, 30)])

    def test_un_desfase_explicito_manda_sobre_la_zona_declarada(self):
        content = b"VISTO\n2026-01-31 14:30:00-07:00\n2026-01-31 14:30:00\n"

        self.assertEqual(timestamps("a.csv", content, "UTC")[0], [utc(2026, 1, 31, 21, 30), utc(2026, 1, 31, 14, 30)])

    def test_dos_viajes_no_acumulan_desfase(self):
        moment = utc(2026, 1, 31, 21, 30)
        first, _ = timestamps("a.xlsx", legacy_xlsx([record(moment)]), "UTC")
        second, _ = timestamps("a.xlsx", catalog_export_service.build_xlsx(FIELDS, [record(first[0])]))
        third, _ = timestamps("a.csv", catalog_export_service.build_csv(FIELDS, [record(second[0])]))

        self.assertEqual([first, second, third], [[moment]] * 3)


class Ambiguous(unittest.TestCase):
    def test_sin_zona_se_responde_con_codigo_estable_y_un_mensaje_visible(self):
        content = b"NOMBRE,VISTO\n" + b"".join(b"A,2026-01-31 14:30:00\n" for _ in range(5000))
        headers, rows = imp.parse_file("a.csv", content)

        with self.assertRaises(HTTPException) as raised:
            ts.localize(rows, {1: "VISTO"}, "a.csv", content)

        detail = raised.exception.detail
        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(detail["code"], "IMPORT_SOURCE_ZONE_REQUIRED")
        self.assertIn("No se importó nada", detail["message"])
        self.assertIn("fila 2; en total 5000", detail["message"])
        self.assertLessEqual(len(detail["message"]), 300)                    # la web descarta los textos mas largos

    def test_el_mensaje_no_manda_copiar_los_datos_a_ningun_archivo(self):
        """Copiar a la plantilla unas horas en UTC las desplazaria 7 horas."""

        self.assertNotIn("plantilla", ts.ZONE_REQUIRED_MESSAGE.lower())
        self.assertNotIn("copia", ts.ZONE_REQUIRED_MESSAGE.lower())

    def test_solo_las_columnas_timestamp_y_solo_valores_de_fecha(self):
        content = b"NOMBRE,VISTO,CITA,ALTA\n2026-01-31 10:00:00,,2026-01-31 14:30:00,2026-01-31\nx,no es fecha,,\n"
        _, rows = imp.parse_file("a.csv", content)
        out, source = ts.localize(rows, {1: "VISTO"}, "a.csv", content)

        self.assertEqual(out, rows)                                         # nada que resolver: ni DATE ni DATETIME cambian
        self.assertIsNone(source)

    def test_no_modifica_las_filas_originales(self):
        content = b"VISTO\n2026-01-31 14:30:00\n"
        _, rows = imp.parse_file("a.csv", content)
        before = [list(row) for row in rows]
        ts.localize(rows, {0: "VISTO"}, "a.csv", content, "UTC")

        self.assertEqual(rows, before)

    def test_sin_columnas_timestamp_la_zona_declarada_igual_se_valida(self):
        with self.assertRaises(HTTPException):
            ts.localize([], {}, "a.csv", b"", "Marte/Olimpo")


FIELD_VISTO = {"nombre_campo": "VISTO", "etiqueta": "Visto", "tipo": "TIMESTAMP", "obligatorio": False}


class ImportFlow(ImportBase):
    """La importacion y la vista previa de un catalogo existente: nada se escribe sin zona."""

    def setUp(self):
        super().setUp()
        self.fields = list(self.fields) + [FIELD_VISTO]
        patcher = mock.patch.object(catalog_import_service, "mandatory_fields", return_value=set())
        patcher.start()
        self.addCleanup(patcher.stop)

    def mapping(self):
        names = [f["nombre_campo"] for f in self.fields]
        mapping = {name: None for name in names}
        mapping[names[0]], mapping["VISTO"] = 0, 1
        return mapping

    def sent_values(self):
        return [value for _, params in self.client.calls if params for value in params.values()]

    def writes(self):
        return [sql for sql, _ in self.client.calls if not sql.strip().startswith("SELECT")]

    def test_ambiguo_no_escribe_ni_en_la_vista_previa_ni_al_importar(self):
        content = b"a,b\nuno,2026-01-31 14:30:00\n"

        for run in (lambda: catalog_import_service.preview_records("c1", "a.csv", content, "u", mapping=self.mapping()),
                    lambda: catalog_import_service.import_records_into_catalog("c1", "a.csv", content, "u", mapping=self.mapping())):
            with self.assertRaises(HTTPException) as raised:
                run()

            self.assertEqual(raised.exception.detail["code"], ts.ZONE_REQUIRED_CODE)

        self.assertEqual(self.writes(), [])

    def test_con_zona_declarada_importa(self):
        content = b"a,b\nuno,2026-01-31 14:30:00\n"
        result = catalog_import_service.import_records_into_catalog("c1", "a.csv", content, "u", mapping=self.mapping(), source_zone="UTC")

        self.assertEqual(result["registros_insertados"], 1)
        self.assertEqual(result["zona_origen"], {"zona": "UTC", "origen": "declarada"})
        self.assertIn(utc(2026, 1, 31, 14, 30), self.sent_values())

    def test_la_zona_elegida_vale_en_vista_previa_revision_e_importacion(self):
        content = legacy_xlsx_two_columns(datetime.datetime(2026, 1, 31, 21, 30))
        notice = {"zona": "UTC", "origen": "declarada"}

        with self.assertRaises(HTTPException):
            catalog_import_service.preview_records("c1", "a.xlsx", content, "u", mapping=self.mapping())

        preview = catalog_import_service.preview_records("c1", "a.xlsx", content, "u", mapping=self.mapping(), source_zone="UTC")
        self.assertEqual(preview["validacion"]["zona_origen"], notice)
        result = catalog_import_service.import_records_into_catalog("c1", "a.xlsx", content, "u", mapping=self.mapping(), source_zone="UTC")
        self.assertEqual(result["zona_origen"], notice)
        self.assertIn(utc(2026, 1, 31, 21, 30), self.sent_values())


def legacy_xlsx_two_columns(moment):
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Registros")
    sheet.append(["a", "b"])
    sheet.append(["uno", moment])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


class CreateFromFile(unittest.TestCase):
    CSV = b"nombre,visto\nAna,2026-01-31 14:30:00\n"
    COLUMNS = [{"indice": 0, "nombre_campo": "NOMBRE", "tipo": "STRING"}, {"indice": 1, "nombre_campo": "VISTO", "tipo": "TIMESTAMP"}]

    def create(self, **kwargs):
        with mock.patch.object(imp.catalog_service, "create_catalog", side_effect=AssertionError("no debe crearse")) as created:
            try:
                catalog_import_service.import_from_file("o", "n", "", "t", False, None, "a.csv", self.CSV, "u", **kwargs)
            finally:
                self.assertEqual(created.call_count, 0)

    def test_sin_zona_no_se_crea_el_catalogo(self):
        for kwargs in ({"field_types": {"VISTO": "TIMESTAMP"}}, {"columns": self.COLUMNS}):
            with self.subTest(kwargs=list(kwargs)), self.assertRaises(HTTPException) as raised:
                self.create(**kwargs)

            self.assertEqual(raised.exception.detail["code"], ts.ZONE_REQUIRED_CODE)

    def test_sin_columnas_una_fecha_ilegible_o_fuera_de_rango_no_crea_el_catalogo(self):
        """Ese camino no valida fila por fila: enviaria el texto tal cual (BigQuery podria leerlo como UTC) o dejaria el catalogo a medias."""

        for value in (b"2026-1-31 14:30:00", b"9999-12-31 23:59:59", b"9999-12-31 23:59:59-07:00", b"manana"):
            with self.subTest(value=value), mock.patch.object(imp.catalog_service, "create_catalog", side_effect=AssertionError("no debe crearse")) as created:
                with self.assertRaises(HTTPException) as raised:
                    catalog_import_service.import_from_file("o", "n", "", "t", False, None, "a.csv", b"visto\n" + value + b"\n", "u",
                                                            field_types={"VISTO": "TIMESTAMP"}, source_zone="America/Hermosillo")

                self.assertEqual(raised.exception.status_code, 400)
                self.assertEqual(created.call_count, 0)

    def test_la_vista_previa_tambien_la_pide_y_acepta_la_declarada(self):
        with self.assertRaises(HTTPException):
            catalog_import_service.preview_file("a.csv", self.CSV, self.COLUMNS)

        result = catalog_import_service.preview_file("a.csv", self.CSV, self.COLUMNS, source_zone="America/Hermosillo")
        self.assertEqual(result["validacion"]["registros_a_insertar"], 1)


class ExtremeDates(unittest.TestCase):
    """Fechas en los limites: error de validacion controlado al leer, nunca un 500; lo ya guardado se sigue exportando."""

    def test_al_leer_se_rechazan_con_un_error_de_fila(self):
        for text in ("9999-12-31 23:59:59", "9999-12-31 17:00:00", "9999-12-31 23:59:59-07:00", "0001-01-01 00:00:00+00:00", "0001-01-01 00:00:00+05:00"):
            with self.subTest(text=text), self.assertRaises(ValueError) as raised:
                imp.parse_value_strict(text, "TIMESTAMP")

            self.assertIn("fuera del rango", str(raised.exception))

    def test_el_ultimo_instante_admitido(self):
        self.assertEqual(imp.parse_value_strict("9999-12-31 16:59:59", "TIMESTAMP")[0], "9999-12-31 23:59:59+00:00")

    def test_la_vista_previa_de_un_archivo_no_falla(self):
        columns = [{"indice": 0, "nombre_campo": "VISTO", "tipo": "TIMESTAMP"}]
        result = catalog_import_service.preview_file("a.csv", b"visto\n9999-12-31 23:59:59\n2026-01-31 14:30:00\n", columns, source_zone="America/Hermosillo")

        self.assertEqual((result["validacion"]["registros_a_insertar"], result["validacion"]["filas_omitidas"]), (1, 1))

    def test_un_valor_guardado_en_el_limite_se_exporta_sin_cambiar_el_instante(self):
        for moment in (utc(1, 1, 1, 0, 0), utc(9999, 12, 31, 23, 59, 59)):
            for name, build in (("a.csv", catalog_export_service.build_csv), ("a.xlsx", catalog_export_service.build_xlsx)):
                with self.subTest(moment=moment, name=name):
                    content = build(FIELDS, [record(moment)])
                    headers, rows = imp.parse_file(name, content)
                    cell = rows[0][headers.index("VISTO")]

                    if moment.year == 1:
                        self.assertEqual(datetime.datetime.fromisoformat(str(cell)), moment)     # sin hora local: se escribe en UTC con desfase
                    else:
                        self.assertTrue(str(cell).startswith("9999-12-31 16:59:59"))


    def test_un_instante_anterior_a_1900_no_pierde_el_dia_al_exportar(self):
        for moment in (utc(1900, 1, 1, 0, 0), utc(1899, 12, 31, 12, 0), utc(1900, 1, 1, 7, 0)):
            for name, build in (("a.csv", catalog_export_service.build_csv), ("a.xlsx", catalog_export_service.build_xlsx)):
                with self.subTest(moment=moment, name=name):
                    headers, rows = imp.parse_file(name, build(FIELDS, [record(moment)]))
                    text = imp.parse_value_strict(imp.cell_to_text(rows[0][headers.index("VISTO")]), "TIMESTAMP")[0]

                    self.assertEqual(datetime.datetime.fromisoformat(text), moment)


class Routes(unittest.TestCase):
    """`zona_origen` llega al servicio solo cuando se envia."""

    def call(self, route, service_name, **kwargs):
        seen = {}

        async def read(file):
            return b"x"

        with mock.patch.object(routes, "authorize_organization"), mock.patch.object(routes, "read_import_upload", read), \
                mock.patch.object(routes.catalog_import_service, service_name, lambda **kw: seen.update(kw) or {}):
            asyncio.run(route(file=mock.Mock(filename="a.csv"), current_user={"usuario_id": "u"}, **kwargs))

        return seen

    def test_preview_file(self):
        self.assertNotIn("source_zone", self.call(routes.preview_catalog_file, "preview_file", organization_id="o", columns=None))
        self.assertEqual(self.call(routes.preview_catalog_file, "preview_file", organization_id="o", columns=None, zona_origen="UTC")["source_zone"], "UTC")


if __name__ == "__main__":
    unittest.main()
