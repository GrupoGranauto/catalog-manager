"""A-28 (registros e imagenes): BigQuery PRIMERO, la imagen a una papelera DESPUES y con estado durable.

BigQuery (control + datos) y el FTPS son dobles con estado y con inyeccion de fallos; un registro global de llamadas
permite comprobar el orden. Nada toca GCP ni un FTP reales.
"""

import importlib.util
import inspect
import json
import sys
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from google.api_core.exceptions import NotFound

from app.routes import admin as admin_routes
from app.routes import catalogs as routes
from app.services import catalog_service as catalog_mod
from app.services import ftp_trash
from app.services import image_cleanup_service as cleanup_mod
from app.services.catalog_service import catalog_service
from app.services.ftp_service import OrgFolder, UnsafeFtpValue, ftp_service
from app.services.image_cleanup_service import ImageCleanupService, image_cleanup_service
from app.utils.auth import require_super_admin

ROOT = Path(__file__).resolve().parents[2]
MENA = "/public_html/Fotos/Mena/APV/"
MENA_ROOT = "/public_html/Fotos/Mena/"
ORG_B_ROOT = "/public_html/Fotos/Sierra/"
EDITOR = {"usuario_id": "u-editor", "email": "ed@example.invalid", "is_super_admin": False, "roles": []}
SUPER = {"usuario_id": "u-super", "email": "root@example.invalid", "is_super_admin": True, "roles": []}
TABLE = "p.d.t"


class FtpFs:
    """FTPS en memoria con directorios, rename y fallos inyectables. Registra cada llamada en `calls`."""

    def __init__(self, world):
        self.world = world
        self.dirs = {MENA: {"JUAN.png", "otra.png"}, ORG_B_ROOT + "APV/": {"foto_b.png"}}
        self.cwd_path = "/"

    def _children(self, directory):
        return {p[len(directory):].split("/")[0] for p in self.dirs if p != directory and p.startswith(directory)}

    # API de ftplib que usa ftp_trash
    def cwd(self, path):
        self.world.calls.append(("ftp", "cwd", path))

        if path not in self.dirs and not any(p.startswith(path) for p in self.dirs):
            raise Exception("550 no such directory")

        self.cwd_path = path

    def nlst(self):
        self.world.calls.append(("ftp", "nlst", self.cwd_path))

        return sorted(self.dirs.get(self.cwd_path, set()) | self._children(self.cwd_path))

    def mkd(self, path):
        self.world.calls.append(("ftp", "mkd", path))
        self.dirs.setdefault(path.rstrip("/") + "/", set())

    def rename(self, src, dst):
        self.world.calls.append(("ftp", "rename", src, dst))
        self.world.maybe_fail("ftp_rename")
        src_dir, src_name = src.rsplit("/", 1)
        dst_dir, dst_name = dst.rsplit("/", 1)
        self.dirs[src_dir + "/"].remove(src_name)
        self.dirs.setdefault(dst_dir + "/", set()).add(dst_name)

    def quit(self):
        pass

    def close(self):
        pass

    def delete(self, name):                       # NO debe usarse nunca
        self.world.calls.append(("ftp", "delete", name))
        raise AssertionError("la imagen no se borra: se mueve")

    def storbinary(self, *a, **k):
        raise AssertionError("no se sube nada")


class Job:
    def __init__(self, rows=None, affected=1):
        self._rows = rows if rows is not None else []
        self.num_dml_affected_rows = affected

    def result(self):
        return self._rows


class World:
    def __init__(self):
        self.calls = []
        self.fail = {}
        self.ftp_down = False
        self.catalog = {"catalogo_id": "c1", "organizacion_id": "orgA", "proyecto_bigquery": "p", "dataset_bigquery": "d",
                        "tabla_bigquery": "t", "ruta_imagenes": None, "activo": True, "permite_imagenes": True, "campo_nombre_imagen": "APV_IMG"}
        self.records = {("c1", "r1"): {"registro_id": "r1", "FOTO": "JUAN.png"}}
        self.siblings = []                                   # catalogos hermanos {catalog, records}
        self.cleanup = {}                                    # cleanup_id -> fila
        self.fs = FtpFs(self)
        self.audit = []

    def maybe_fail(self, name):
        if self.fail.get(name, 0):
            self.fail[name] -= 1
            raise RuntimeError("530 login password=SECRETO host=ftp.interno.example SELECT * FROM x")

    # --- BigQuery ---
    def query(self, sql, job_config=None):
        text = " ".join(sql.split())
        params = {p.name: p.value for p in (job_config.query_parameters if job_config else [])}

        if text.startswith("INSERT INTO") and "imagenes_pendientes" in text:
            self.calls.append(("bq", "register"))
            self.maybe_fail("bq_register")
            self.cleanup[params["cleanup_id"]] = {**params, "estado": "AWAITING_DELETE", "intentos": 0, "stale": False}
            return Job()

        if text.startswith("UPDATE") and "imagenes_pendientes" in text:
            allowed = set(__import__("re").findall(r"'([A-Z_]+)'", text.split("estado IN", 1)[1]))
            row = self.cleanup.get(params["cleanup_id"])
            self.calls.append(("bq", f"state:{params['estado']}"))
            self.maybe_fail("bq_confirm" if params["estado"] == "PENDING" else "bq_state")

            if row and row["estado"] in allowed:
                row["estado"] = params["estado"]
                row["intentos"] += 1 if "intentos + 1" in text else 0
                return Job(affected=1)

            return Job(affected=0)

        if text.startswith("SELECT") and "imagenes_pendientes" in text:
            if "'AWAITING_DELETE'" in text:
                rows = [{k: v for k, v in r.items()} for r in self.cleanup.values() if r["estado"] == "AWAITING_DELETE" and r["stale"]]
            else:
                rows = [{k: v for k, v in r.items()} for r in self.cleanup.values() if r["estado"] in ("PENDING", "FAILED")]

            return Job(rows)

        if text.startswith("SELECT COUNT(*)"):
            self.calls.append(("bq", "references"))
            column = __import__("re").search(r"`(\w+)` = @filename", text).group(1)
            ref = __import__("re").search(r"FROM `([^`]+)`", text).group(1)
            exclude = params.get("registro_id")
            records = self.table_records(ref)
            count = sum(1 for rid, rec in records.items() if rec.get(column) == params["filename"] and rid != exclude)

            return Job([{"n": count}])

        if text.startswith("SELECT 1 AS x"):
            ref = __import__("re").search(r"FROM `([^`]+)`", text).group(1)

            return Job([{"x": 1}] if params["registro_id"] in self.table_records(ref) else [])

        raise AssertionError(f"sentencia inesperada: {text[:90]}")

    def table_records(self, ref):
        if ref == TABLE:
            return {rid: rec for (cid, rid), rec in self.records.items() if cid == "c1"}

        for sibling in self.siblings:
            if sibling["ref"] == ref:
                return sibling["records"]

        return {}


class Base(unittest.TestCase):
    def setUp(self):
        self.w = World()
        w = self.w
        siblings_catalogs = lambda org, active: ([w.catalog] if active else []) + [s["catalog"] for s in w.siblings if active]

        def delete_record(catalog_id, registro_id):
            w.calls.append(("bq", "delete_record"))
            w.maybe_fail("bq_delete_record")

            if (catalog_id, registro_id) not in w.records:
                raise HTTPException(status_code=404, detail="Registro no encontrado")

            del w.records[(catalog_id, registro_id)]

            return {"status": "ok", "registro_id": registro_id}

        def connect():
            w.calls.append(("ftp", "connect"))

            if w.ftp_down:
                raise ConnectionError("530 login password=SECRETO host=ftp.interno.example")

            return w.fs

        def image_files(catalog_id, registro_id):
            record = w.records.get((catalog_id, registro_id))

            if record is None:
                raise HTTPException(status_code=404, detail="Registro no encontrado")

            return [{"field_name": "FOTO", "filename": str(record["FOTO"])}] if record.get("FOTO") else []

        def fields(catalog_id):
            return [{"campo_id": "1", "nombre_campo": "FOTO", "tipo": "IMAGEN", "activo": True}]

        patchers = [
            mock.patch.object(routes, "authorize_catalog", lambda user, cid, perm, **kw: SimpleNamespace(catalog=dict(w.catalog), organization_id="orgA")),
            mock.patch.object(catalog_mod.bigquery_service, "client", w),
            mock.patch.object(catalog_service, "get_organization", lambda oid: {"ruta_ftp_base": MENA}),
            mock.patch.object(catalog_service, "get_record_image_files", image_files),
            mock.patch.object(catalog_service, "delete_record", delete_record),
            mock.patch.object(catalog_service, "get_catalogs", siblings_catalogs),
            mock.patch.object(catalog_service, "get_catalog_fields", fields),
            mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: dict(w.catalog) if cid == "c1" else None),
            mock.patch.object(catalog_service, "assert_managed_table", lambda catalog, fresh=False: None),
            mock.patch.object(ftp_service, "connect", connect),
            mock.patch.object(routes.audit_service, "event", lambda actor, action, **kw: w.audit.append({"accion": getattr(action, "value", action), "actor": actor, **kw})),
            mock.patch.object(admin_routes.audit_service, "event", lambda actor, action, **kw: w.audit.append({"accion": getattr(action, "value", action), "actor": actor, **kw})),
        ]

        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

    def delete(self, rid="r1"):
        return routes.delete_catalog_record(catalog_id="c1", registro_id=rid, current_user=EDITOR)

    def ftp_calls(self):
        return [c for c in self.w.calls if c[0] == "ftp"]

    def states(self):
        return [r["estado"] for r in self.w.cleanup.values()]

    def trash_files(self):
        return self.w.fs.dirs.get(MENA_ROOT + "_papelera/", set())


# ---------------------------------------------------------------------------
# 1) Orden: BigQuery primero
# ---------------------------------------------------------------------------
class Order(Base):
    def test_el_delete_de_bigquery_ocurre_antes_que_cualquier_operacion_ftps(self):
        self.delete()

        calls = self.w.calls
        first_ftp = next(i for i, c in enumerate(calls) if c[0] == "ftp")

        self.assertLess(calls.index(("bq", "delete_record")), first_ftp)
        self.assertEqual(calls[0], ("bq", "register"))                      # la intencion durable va antes del DELETE...
        self.assertLess(calls.index(("bq", "register")), calls.index(("bq", "delete_record")))
        self.assertNotIn("delete", {c[1] for c in self.ftp_calls()})        # ...y el FTPS jamas borra

    def test_regresion_la_ruta_no_vuelve_a_poner_el_ftps_antes_de_bigquery(self):
        source = inspect.getsource(routes.delete_catalog_record)

        self.assertLess(source.index("delete_record("), source.index("process_all("))
        self.assertLess(source.index("register_intent("), source.index("delete_record("))
        self.assertNotIn("delete_image", source)
        self.assertNotIn("ftp_service.", source)                            # la ruta ya no habla con el FTPS directamente

    def test_la_papelera_mueve_no_borra_y_no_hay_purga(self):
        source = inspect.getsource(ftp_trash)

        self.assertNotIn(".delete(", source)
        self.assertNotRegex(source.lower(), r"rmd|rmtree|purge|retention")


# ---------------------------------------------------------------------------
# 2) Casos de exito y de fallo
# ---------------------------------------------------------------------------
class Outcomes(Base):
    def test_bigquery_falla_el_registro_permanece_la_imagen_intacta_y_no_se_llama_al_ftp(self):
        self.w.fail["bq_delete_record"] = 1

        with self.assertRaises(RuntimeError):
            self.delete()

        self.assertIn(("c1", "r1"), self.w.records)
        self.assertEqual(self.ftp_calls(), [])
        self.assertIn("JUAN.png", self.w.fs.dirs[MENA])
        self.assertEqual(self.states(), ["CANCELLED"])                       # la intencion se cancela

    def test_bigquery_y_ftps_ok_el_registro_se_elimina_y_la_imagen_va_a_la_papelera(self):
        result = self.delete()

        self.assertNotIn(("c1", "r1"), self.w.records)
        self.assertNotIn("JUAN.png", self.w.fs.dirs[MENA])                   # el path activo queda vacio
        self.assertIn("otra.png", self.w.fs.dirs[MENA])                      # el resto no se toca
        self.assertEqual(len(self.trash_files()), 1)
        self.assertEqual(self.states(), ["COMPLETED"])
        self.assertEqual(result["deleted_images"], ["JUAN.png"])
        self.assertEqual(result["pending_images"], [])

    def test_el_nombre_en_la_papelera_es_un_uuid_sin_datos_del_cliente(self):
        self.delete()
        (name,) = self.trash_files()

        stem, extension = name.rsplit(".", 1)

        self.assertEqual(extension, "png")
        self.assertEqual(uuid.UUID(stem).hex, stem)
        self.assertNotIn("JUAN", name)

    def test_ftps_falla_despues_del_delete_la_imagen_sigue_en_su_sitio_y_queda_pendiente_durable(self):
        self.w.ftp_down = True

        result = self.delete()                                               # el DELETE del registro no se deshace ni falla

        self.assertNotIn(("c1", "r1"), self.w.records)
        self.assertIn("JUAN.png", self.w.fs.dirs[MENA])                      # imagen original intacta
        self.assertEqual(self.states(), ["FAILED"])                          # estado durable en BigQuery, no en memoria
        self.assertEqual(result["pending_images"], ["JUAN.png"])
        self.assertEqual(result["deleted_images"], [])
        self.assertIn("IMAGE_TRASH_PENDING", [a["accion"] for a in self.w.audit])

    def test_el_rename_falla_la_imagen_original_queda_intacta(self):
        self.w.fail["ftp_rename"] = 1

        result = self.delete()

        self.assertIn("JUAN.png", self.w.fs.dirs[MENA])
        self.assertEqual(self.trash_files(), set())
        self.assertEqual(result["pending_images"], ["JUAN.png"])

    def test_el_error_del_ftps_no_se_devuelve_al_cliente_ni_a_la_auditoria(self):
        self.w.ftp_down = True
        result = self.delete()
        dumped = json.dumps(result) + json.dumps(self.w.audit, default=str)

        for private in ("SECRETO", "ftp.interno", "530", "SELECT", "password"):
            self.assertNotIn(private, dumped)

    def test_registro_sin_imagen_completa_sin_llamar_al_ftp_ni_escribir_la_tabla_de_limpieza(self):
        self.w.records[("c1", "r1")]["FOTO"] = None
        self.w.ftp_down = True                                               # aunque el FTPS este caido

        result = self.delete()

        self.assertNotIn(("c1", "r1"), self.w.records)
        self.assertEqual(self.ftp_calls(), [])
        self.assertNotIn(("bq", "register"), self.w.calls)
        self.assertEqual(self.w.cleanup, {})
        self.assertEqual(result["pending_images"], [])

    def test_si_no_se_puede_dejar_constancia_durable_no_se_borra_nada(self):
        self.w.fail["bq_register"] = 1

        with self.assertRaises(RuntimeError):
            self.delete()

        self.assertIn(("c1", "r1"), self.w.records)                          # ni el registro ni la imagen
        self.assertNotIn(("bq", "delete_record"), self.w.calls)
        self.assertEqual(self.ftp_calls(), [])

    def test_registro_inexistente_es_404_sin_efectos(self):
        with self.assertRaises(HTTPException) as ctx:
            self.delete("r-no-existe")

        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(self.w.cleanup, {})
        self.assertEqual(self.ftp_calls(), [])


# ---------------------------------------------------------------------------
# 3) Reintento durable, reinicio y varias instancias
# ---------------------------------------------------------------------------
class Retry(Base):
    def test_reintento_mueve_la_imagen_y_completa_incluso_con_una_instancia_nueva(self):
        self.w.ftp_down = True
        self.delete()

        self.assertEqual(self.states(), ["FAILED"])

        self.w.ftp_down = False                                              # el FTPS se recupera
        fresh_instance = ImageCleanupService()                              # sin ningun estado en memoria (reinicio / otra instancia)
        summary = fresh_instance.process_pending()

        self.assertEqual(summary["COMPLETED"], 1)
        self.assertEqual(self.states(), ["COMPLETED"])
        self.assertNotIn("JUAN.png", self.w.fs.dirs[MENA])
        self.assertEqual(len(self.trash_files()), 1)

    def test_la_ruta_de_reintento_es_solo_super_admin_y_no_recibe_parametros(self):
        by_key = {(m, r.path): r for r in admin_routes.router.routes for m in getattr(r, "methods", ())}
        route = by_key[("POST", "/admin/image-cleanup/retry")]

        self.assertIn(require_super_admin, [d.call for d in route.dependant.dependencies] + [admin_routes.router.dependencies[0].dependency])
        self.assertEqual([p.name for p in route.dependant.query_params + route.dependant.body_params], [])

    def test_el_reintento_por_la_ruta_procesa_lo_pendiente(self):
        self.w.ftp_down = True
        self.delete()
        self.w.ftp_down = False

        summary = admin_routes.retry_image_cleanup(current_user=SUPER)

        self.assertEqual((summary["processed"], summary["COMPLETED"]), (1, 1))

    def test_ya_en_la_papelera_es_idempotente_no_se_vuelve_a_mover(self):
        self.delete()
        (row,) = self.w.cleanup.values()
        renames = [c for c in self.ftp_calls() if c[1] == "rename"]
        row["estado"] = "PENDING"                                            # simula un reintento tras perder la confirmacion

        state = image_cleanup_service.process(row)

        self.assertEqual(state, "COMPLETED")
        self.assertEqual([c for c in self.ftp_calls() if c[1] == "rename"], renames)     # ningun rename adicional

    def test_imagen_ausente_estado_explicito_y_no_se_toca_ningun_otro_archivo(self):
        self.w.fs.dirs[MENA].discard("JUAN.png")
        self.w.fs.dirs[MENA].add("JUAN2.png")                                # nombre parecido
        before = {k: set(v) for k, v in self.w.fs.dirs.items()}

        self.delete()

        self.assertEqual(self.states(), ["MISSING"])
        self.assertEqual({k: v for k, v in self.w.fs.dirs.items() if k != MENA_ROOT + "_papelera/"},
                         {k: v for k, v in before.items() if k != MENA_ROOT + "_papelera/"})
        self.assertEqual([c for c in self.ftp_calls() if c[1] == "rename"], [])

    def test_crash_entre_el_delete_y_la_confirmacion_se_reconcilia_a_pendiente_y_se_completa(self):
        self.w.fail["bq_confirm"] = 1                                        # el DELETE ya ocurrio; la confirmacion falla

        self.delete()

        self.assertNotIn(("c1", "r1"), self.w.records)
        self.assertEqual(self.states(), ["AWAITING_DELETE"])
        self.assertIn("JUAN.png", self.w.fs.dirs[MENA])                      # la imagen no se toco

        next(iter(self.w.cleanup.values()))["stale"] = True                  # pasaron los minutos de espera
        summary = ImageCleanupService().process_pending()

        self.assertEqual(summary["reconciled"]["PENDING"], 1)
        self.assertEqual(self.states(), ["COMPLETED"])

    def test_crash_antes_del_delete_el_registro_vive_y_la_intencion_se_cancela_sin_mover_nada(self):
        self.w.fail["bq_delete_record"] = 1
        self.w.fail["bq_state"] = 1                                          # la cancelacion tambien falla

        with self.assertRaises(RuntimeError):
            self.delete()

        self.assertEqual(self.states(), ["AWAITING_DELETE"])
        next(iter(self.w.cleanup.values()))["stale"] = True
        summary = ImageCleanupService().process_pending()

        self.assertEqual(summary["reconciled"]["CANCELLED"], 1)
        self.assertEqual(self.states(), ["CANCELLED"])
        self.assertIn("JUAN.png", self.w.fs.dirs[MENA])                      # el registro sigue vivo: su imagen no se mueve
        self.assertEqual(self.ftp_calls(), [])


# ---------------------------------------------------------------------------
# 4) Seguridad de rutas, otra organizacion, imagen compartida
# ---------------------------------------------------------------------------
class Safety(Base):
    def test_valores_con_traversal_o_rutas_nunca_llegan_al_ftp(self):
        for value in ("../../Sierra/APV/foto_b.png", "a/b.png", "..\\x.png", "/etc/passwd", "c:evil.png", "x.exe", ""):
            with self.subTest(value=value):
                self.setUp()
                self.w.records[("c1", "r1")]["FOTO"] = value
                result = self.delete()

                self.assertEqual(self.ftp_calls(), [])
                self.assertNotIn(("bq", "register"), self.w.calls)
                self.assertEqual(result["pending_images"], [])

                if value:
                    self.assertEqual(result["rejected_images"], ["FOTO"])

    def test_el_registro_de_la_organizacion_a_no_toca_la_organizacion_b(self):
        self.w.records[("c1", "r1")]["FOTO"] = "foto_b.png"                  # mismo nombre que un archivo de B
        before_b = set(self.w.fs.dirs[ORG_B_ROOT + "APV/"])

        self.delete()

        self.assertEqual(self.w.fs.dirs[ORG_B_ROOT + "APV/"], before_b)
        self.assertTrue(all(c[2].startswith(MENA_ROOT) for c in self.ftp_calls() if c[1] in ("cwd", "mkd")))
        self.assertEqual(self.states(), ["MISSING"])                         # no esta en la carpeta de A: nada que mover

    def test_una_fila_de_limpieza_manipulada_hacia_otra_organizacion_no_mueve_nada(self):
        self.w.ftp_down = True
        self.delete()
        self.w.ftp_down = False
        (row,) = self.w.cleanup.values()
        row["raiz"], row["carpeta"] = ORG_B_ROOT, ORG_B_ROOT + "APV/"
        row["archivo"] = "foto_b.png"
        before_b = set(self.w.fs.dirs[ORG_B_ROOT + "APV/"])

        self.assertEqual(image_cleanup_service.process(row), "FAILED")
        self.assertEqual(self.w.fs.dirs[ORG_B_ROOT + "APV/"], before_b)
        self.assertEqual([c for c in self.ftp_calls() if c[1] == "rename"], [])

    def test_una_carpeta_guardada_insegura_se_rechaza_antes_de_conectar(self):
        row = {"cleanup_id": str(uuid.uuid4()), "registro_id": "r1", "organizacion_id": "orgA", "catalogo_id": "c1", "archivo": "JUAN.png",
               "carpeta": "/public_html/Fotos/Mena/../Sierra/", "raiz": MENA_ROOT, "destino": "x.png", "estado": "PENDING"}
        self.w.cleanup[row["cleanup_id"]] = {**row, "intentos": 0, "stale": False}

        self.assertEqual(image_cleanup_service.process(row), "FAILED")
        self.assertEqual(self.ftp_calls(), [])

    def test_imagen_compartida_con_otro_registro_vivo_no_se_mueve(self):
        self.w.records[("c1", "r2")] = {"registro_id": "r2", "FOTO": "JUAN.png"}   # otro registro usa el mismo archivo

        result = self.delete("r1")

        self.assertIn("JUAN.png", self.w.fs.dirs[MENA])
        self.assertEqual(self.states(), ["SKIPPED_SHARED"])
        self.assertEqual(result["shared_images"], ["JUAN.png"])
        self.assertEqual([c for c in self.ftp_calls() if c[1] == "rename"], [])

        self.delete("r2")                                                    # al borrar el ultimo registro, ahora si

        self.assertNotIn("JUAN.png", self.w.fs.dirs[MENA])
        self.assertEqual(sorted(self.states()), ["COMPLETED", "SKIPPED_SHARED"])

    def test_imagen_compartida_con_un_catalogo_hermano_de_la_misma_carpeta(self):
        sibling = {"catalogo_id": "c2", "organizacion_id": "orgA", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t2",
                   "ruta_imagenes": None, "activo": True}
        self.w.siblings.append({"catalog": sibling, "ref": "p.d.t2", "records": {"x1": {"FOTO": "JUAN.png"}}})

        self.delete()

        self.assertIn("JUAN.png", self.w.fs.dirs[MENA])
        self.assertEqual(self.states(), ["SKIPPED_SHARED"])

    def test_un_archivo_nuevo_con_el_mismo_nombre_de_otro_registro_no_se_mueve_en_el_reintento(self):
        self.w.ftp_down = True
        self.delete()                                                        # cleanup FAILED para JUAN.png
        self.w.ftp_down = False
        self.w.records[("c1", "r9")] = {"registro_id": "r9", "FOTO": "JUAN.png"}   # otro registro sube un archivo con ese nombre

        summary = ImageCleanupService().process_pending()

        self.assertEqual(summary["SKIPPED_SHARED"], 1)
        self.assertIn("JUAN.png", self.w.fs.dirs[MENA])


# ---------------------------------------------------------------------------
# 5) Papelera: rutas, colisiones, A-21, migracion
# ---------------------------------------------------------------------------
class TrashModule(unittest.TestCase):
    def test_la_papelera_es_de_la_misma_organizacion_y_valida(self):
        folder = ftp_service.resolve_folder(MENA, None)
        trash = ftp_trash.trash_folder(folder)

        self.assertEqual(trash.root, folder.root)
        self.assertEqual(trash.path, MENA_ROOT + "_papelera/")
        self.assertIsInstance(trash, OrgFolder)

    def test_nombres_peligrosos_se_rechazan(self):
        folder = ftp_service.resolve_folder(MENA, None)
        world = World()

        for bad in ("../x.png", "a/b.png", "..\\x.png", "/etc/passwd", "c:x.png"):
            with self.subTest(name=bad):
                with self.assertRaises(UnsafeFtpValue):
                    ftp_trash.trash_image(folder, bad, "d.png", service=SimpleNamespace(_folder=lambda f: f, connect=lambda: world.fs))

                with self.assertRaises(UnsafeFtpValue):
                    ftp_trash.trash_image(folder, "ok.png", bad, service=SimpleNamespace(_folder=lambda f: f, connect=lambda: world.fs))

        self.assertEqual(world.calls, [])

    def test_una_colision_en_la_papelera_no_sobrescribe(self):
        world = World()
        world.fs.dirs[MENA_ROOT + "_papelera/"] = {"d.png"}
        folder = ftp_service.resolve_folder(MENA, None)

        with self.assertRaises(FileExistsError):
            ftp_trash.trash_image(folder, "JUAN.png", "d.png", service=SimpleNamespace(_folder=lambda f: f, connect=lambda: world.fs))

        self.assertIn("JUAN.png", world.fs.dirs[MENA])
        self.assertEqual([c for c in world.calls if c[1] == "rename"], [])

    def test_compatible_con_la_jaula_del_ftps(self):
        # Con FTP_CHROOT=/public_html/Fotos (A-05) toda ruta pasa por `remote_path`: la papelera sigue dentro de la jaula. Se simula
        # `remote_path` (create=True: no depende de que A-05 este presente) y se comprueba que ftp_trash la usa en CADA ruta.
        world = World()
        jail = "/public_html/Fotos/"
        world.fs.dirs = {"/Mena/APV/": {"JUAN.png"}}
        service = SimpleNamespace(_folder=lambda f: f, connect=lambda: world.fs, remote_path=lambda path: "/" + path[len(jail):])

        outcome = ftp_trash.trash_image(ftp_service.resolve_folder(MENA, None), "JUAN.png", "d.png", service=service)

        self.assertEqual(outcome, ftp_trash.MOVED)
        self.assertEqual(world.fs.dirs["/Mena/_papelera/"], {"d.png"})
        paths = [c[2] for c in world.calls if c[1] in ("cwd", "mkd")] + [p for c in world.calls if c[1] == "rename" for p in c[2:]]

        self.assertTrue(all(p.startswith("/Mena/") for p in paths), paths)
        self.assertFalse(any("public_html" in p for p in paths))
    def test_la_tabla_de_limpieza_pasa_la_guardia_de_entorno_a21(self):
        from app import environments as env
        from app.config import Settings

        dev = Settings(_env_file=None, environment="development", catalog_manager_dataset="catalog_manager_dev", ftp_host="localhost",
                       ftp_user="u", ftp_password="p")
        prod = Settings(_env_file=None, environment="production", catalog_manager_dataset="catalog_manager", ftp_host="ftp.example.com",
                        ftp_user="u", ftp_password="p", cors_origins="https://catalogos.example.com")

        env.check_sql(dev, "SELECT 1 FROM `base-maestra-gn.catalog_manager_dev.imagenes_pendientes`")
        env.check_sql(prod, "SELECT 1 FROM `base-maestra-gn.catalog_manager.imagenes_pendientes`")

        with self.assertRaises(env.EnvironmentViolation):
            env.check_sql(dev, "SELECT 1 FROM `base-maestra-gn.catalog_manager.imagenes_pendientes`")

    def test_el_servicio_no_menciona_borrado_ni_purga(self):
        source = inspect.getsource(cleanup_mod)

        self.assertNotRegex(source.lower(), r"\.delete\(|purge|rmd\(|rmtree")


class Migration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scripts = ROOT / "scripts"

        if str(scripts) not in sys.path:
            sys.path.insert(0, str(scripts))

        spec = importlib.util.spec_from_file_location("migrate_image_cleanup_table", scripts / "migrate_image_cleanup_table.py")
        cls.mig = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mig)

    def test_ddl_solo_crea_si_no_existe_y_no_destruye(self):
        self.assertIn("CREATE TABLE IF NOT EXISTS", self.mig.DDL)
        self.assertNotRegex(self.mig.DDL.upper(), r"DROP|DELETE|REPLACE|TRUNCATE")

        for column in ("cleanup_id", "registro_id", "organizacion_id", "catalogo_id", "archivo", "carpeta", "raiz", "destino", "estado",
                       "intentos", "creado", "actualizado"):
            self.assertIn(column, self.mig.DDL)

    def test_escribir_exige_production_y_bdccenter(self):
        source = (ROOT / "scripts" / "migrate_image_cleanup_table.py").read_text(encoding="utf-8")

        self.assertIn("require_environment", source)
        self.assertEqual(self.mig.ACCOUNT, "bdccenter@grupogranauto.mx")
        self.assertEqual(self.mig.PROJECT, "base-maestra-gn")

    def test_estados_documentados_coinciden_con_el_servicio(self):
        text = (ROOT / "docs" / "eliminacion-registros-imagenes.md").read_text(encoding="utf-8")

        for state in ("AWAITING_DELETE", "PENDING", "COMPLETED", "MISSING", "SKIPPED_SHARED", "FAILED", "CANCELLED"):
            self.assertIn(state, text)
            self.assertTrue(hasattr(cleanup_mod, state))

        for needle in ("_papelera", "d214526", "borrado_estado", "imagenes_pendientes", "migrate_image_cleanup_table", "A-05", "purga"):
            self.assertIn(needle, text, needle)


if __name__ == "__main__":
    unittest.main()
