"""E3 / P1: alta con foto, reemplazo, renombrado y limpieza con fallos en CADA paso. Codigo real (rutas, servicio, registro, almacenamiento); BigQuery y FTPS en memoria.

    python -m unittest discover -s tests -p "test_image_operations.py" -v
"""

import asyncio
import contextlib
import io
import json
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import image_operations_world as world

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from PIL import Image

    from app.config import Settings, settings
    from app.main import app
    from app.routes import catalogs as routes
    from app.services import image_journal as journal
    from app.services import image_operation_storage as storage
    from app.services import image_operations as ops
    from app.services import record_idempotency as idem
    from app.services.audit_service import audit_service
    from app.services.bigquery_service import bigquery_service
    from app.services.catalog_import_service import catalog_import_service
    from app.services.catalog_service import CatalogIntegrityRejection, catalog_service
    from app.services.ftp_service import OrgFolder, ftp_service
    from app.services.image_cleanup_service import image_cleanup_service
    from app.utils import parallel
    from app.utils import rate_limit as rl
    from app.utils.auth import get_current_user

from test_authorization import ACTORS, arequest, user

FOLDER = "/public_html/Fotos/OrgA/fotos/"
FIELDS = [
    {"campo_id": "f1", "nombre_campo": "NOMBRE", "etiqueta": "Nombre", "tipo": "STRING", "obligatorio": True, "orden": 1, "activo": True},
    {"campo_id": "f2", "nombre_campo": "NOTA", "etiqueta": "Nota", "tipo": "STRING", "obligatorio": False, "orden": 2, "activo": True},
    {"campo_id": "f3", "nombre_campo": "FOTO", "etiqueta": "Foto", "tipo": "IMAGEN", "obligatorio": True, "orden": 3, "activo": True},
]


def picture(color="red", kind="PNG"):
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buffer, kind)

    return buffer.getvalue()


def new_key():
    return f"{int(idem._now() * 1000)}.{uuid.uuid4()}"


def operation(number, filename=None, **changes):
    values = dict(operacion_id=str(uuid.uuid4()), tipo="CREATE", organizacion_id="orgA", catalogo_id="c1", usuario_id="u", registro_id=f"r{number}", huella="h", raiz="/public_html/Fotos/OrgA/", carpeta=FOLDER,
                  campo="FOTO", archivo=filename or f"P{number}.png")

    return journal.Operation(**{**values, **changes})


class Base(unittest.TestCase):
    def setUp(self):
        self.reset()
        self.actor = ACTORS["EDITOR"]
        self.catalog = {"catalogo_id": "c1", "organizacion_id": "orgA", "proyecto_bigquery": settings.google_cloud_project, "dataset_bigquery": "d", "tabla_bigquery": "t", "nombre": "Catalogo",
                        "permite_imagenes": True, "campo_nombre_imagen": "NOMBRE", "activo": True, "ruta_imagenes": FOLDER}
        self.organization = {"organizacion_id": "orgA", "ruta_ftp_base": "/public_html/Fotos/OrgA/"}
        self.fields = [dict(field) for field in FIELDS]
        self.referenced = set()
        client = mock.Mock(query=lambda *a, **k: self.bq.query(*a, **k), get_table=lambda *a, **k: self.bq.get_table(*a, **k))

        for patcher in (
            mock.patch.object(bigquery_service, "client", client),
            mock.patch.object(settings, "image_operations", "on"),
            mock.patch.object(settings, "perf_parallel_reads", False),
            mock.patch.object(journal, "_sleep", lambda seconds: None),
            mock.patch.object(ftp_service, "connect", self.connect),
            mock.patch.object(catalog_service, "get_catalog", lambda catalog_id: {**self.catalog, "catalogo_id": catalog_id}),
            mock.patch.object(catalog_service, "get_catalog_organization_id", lambda catalog_id: "orgA"),
            mock.patch.object(catalog_service, "get_organization", lambda organization_id: self.organization),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda catalog_id: [dict(f) for f in self.fields]),
            mock.patch.object(catalog_service, "get_record", self.get_record),
            mock.patch.object(catalog_service, "assert_managed_table", lambda *a, **k: None),
            mock.patch.object(catalog_service, "assert_physical_columns", lambda *a, **k: None),
            mock.patch.object(catalog_service, "update_record", self.update_record),
            mock.patch.object(image_cleanup_service, "referenced_elsewhere", self.uses),
            mock.patch.object(ops, "emit_archive", lambda row: None),
            mock.patch.object(ops, "sweep_if_due", lambda: None),
            mock.patch.object(audit_service, "event", lambda *a, **k: None),
            mock.patch.object(routes, "processing_slots", contextlib.AsyncExitStack()),            # cada peticion de la prueba tiene su propio bucle de eventos
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        app.dependency_overrides[get_current_user] = lambda: self.actor
        self.addCleanup(app.dependency_overrides.clear)
        self.addCleanup(rl.rate_limiter.reset)

    def reset(self):
        self.faults = world.Faults()
        self.bq, self.disk = world.BigQuery(self.faults), world.Disk()

    def connect(self):
        return world.Ftp(self.disk, self.faults)

    def uses(self, row):
        return row["archivo"] in self.referenced or any(r.get("FOTO") == row["archivo"] for rid, r in self.bq.records.items() if rid != row["registro_id"])

    def get_record(self, catalog_id, registro_id):
        if registro_id not in self.bq.records:
            raise HTTPException(status_code=404, detail="Registro no encontrado")

        return dict(self.bq.records[registro_id])

    def update_record(self, catalog_id, registro_id, data, user, current_record=None):
        self.faults.step("bq:update_record", lambda: self.bq.records[registro_id].update(data))

        return {"status": "ok"}

    # --- ayudas ---------------------------------------------------------------------------------------------------------------
    def request(self, method, path, fields=None, file=None, key=None, body=None):
        rl.rate_limiter.reset()
        headers = [("idempotency-key", key)] if key is not None else []

        if fields is not None:
            raw = b"".join(f'--lim\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode() for name, value in fields.items())
            raw += f'--lim\r\nContent-Disposition: form-data; name="file"; filename="{file[0]}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode() + file[1] + b"\r\n--lim--\r\n"
            headers.append(("content-type", "multipart/form-data; boundary=lim"))
        else:
            raw = json.dumps(body).encode() if body is not None else b""
            headers.append(("content-type", "application/json"))

        status, _, answer = asyncio.run(arequest(method, path, headers=headers, body=raw))

        return status, json.loads(answer)

    def create(self, key, name="ANA", content=None, filename="x.png", **extra):
        return self.request("POST", "/catalogs/c1/records/with-image", {"data": json.dumps({"NOMBRE": name, **extra})}, (filename, content or picture()), key)

    def upload(self, content=None, filename="x.png"):
        return self.request("POST", "/images/catalogs/c1/records/r1", {"field_name": "FOTO"}, (filename, content or picture("blue")))

    def state_of(self, key):
        return self.request("GET", f"/catalogs/c1/image-operations/{key}")[1]["operation"]["state"]

    def photos(self):
        return {path[len(FOLDER):]: content for path, content in self.disk.files.items() if path.startswith(FOLDER)}

    def trash(self):
        return [content for path, content in self.disk.files.items() if path.startswith("/public_html/Fotos/OrgA/_papelera/")]

    def states(self):
        return sorted(op["estado"] for op in self.bq.operations.values())

    def later(self, seconds=3600):
        self.bq.now += seconds

    def seed(self, name="ANA", photo="ANA.png", content=b"anterior"):
        self.bq.records["r1"] = {"registro_id": "r1", "NOMBRE": name, "FOTO": photo}

        if content is not None:
            self.disk.files[FOLDER + photo] = content

    def each_fault(self, prepare, action, check, least=4):
        """Repite `action` fallando antes y despues de cada paso externo, hasta que no quede ninguno por probar."""

        for after in (False, True):
            at = 1

            while True:
                self.reset()
                prepare()
                self.faults.arm(at, after)
                result = action()
                fired = self.faults.fired
                self.faults.arm(None, False)

                if fired is None:
                    break

                with self.subTest(step=at, name=fired, after=after):
                    check(result)

                at += 1

            self.assertGreater(at, least)


class Create(Base):
    def test_crea_registro_foto_y_auditoria_y_repetir_no_duplica(self):
        key = new_key()
        status, body = self.create(key)
        self.assertEqual((status, body.get("operation")), (200, {"state": "succeeded", "replayed": False}), body)
        self.assertEqual([r["FOTO"] for r in self.bq.records.values()], ["ANA.png"])
        self.assertEqual(list(self.photos()), ["ANA.png"])
        self.assertEqual((self.states(), len(self.bq.audit), self.trash()), (["COMMITTED"], 1, []))
        status, again = self.create(key)
        self.assertEqual((status, again["operation"]["replayed"], again["registro_id"]), (200, True, body["registro_id"]))
        self.assertEqual((len(self.bq.records), len(self.bq.audit)), (1, 1))

    def test_cada_fallo_se_resuelve_repitiendo_con_la_misma_clave(self):
        key = new_key()

        def check(result):
            self.assertIn(result[0], (200, 202, 500, 503), result)
            self.assertLessEqual(len(self.bq.records), 1)

            for record in self.bq.records.values():                       # nunca un registro sin su foto completa
                self.assertIn(record["FOTO"], self.photos())

            self.later()
            status, body = self.create(key)
            self.assertEqual((status, body.get("operation", {}).get("state")), (200, "succeeded"), body)
            self.assertEqual((len(self.bq.records), len(self.bq.audit), list(self.photos())), (1, 1, ["ANA.png"]))

        self.each_fault(lambda: None, lambda: self.create(key), check)

    def test_cada_fallo_abandonado_lo_deshace_la_limpieza_sin_tocar_lo_ajeno(self):
        def prepare():
            self.disk.files[FOLDER + "AJENA.png"] = b"ajena"

        def check(_):
            self.later()
            ops.sweep()
            self.assertEqual(set(self.photos()), {"AJENA.png"} | {r["FOTO"] for r in self.bq.records.values()})
            self.assertEqual(self.disk.files[FOLDER + "AJENA.png"], b"ajena")
            self.assertIn(self.states(), ([], ["ABORTED"], ["COMMITTED"]))

        self.each_fault(prepare, lambda: self.create(new_key()), check)

    def test_un_fallo_de_la_propia_limpieza_se_completa_en_la_siguiente(self):
        def prepare():
            with mock.patch.object(journal, "confirm", side_effect=journal.Unconfirmed()):
                self.create(new_key())

            self.assertEqual((self.states(), list(self.photos())), (["RESERVED"], ["ANA.png"]))
            self.later()

        def sweep():
            try:
                return ops.sweep()
            except Exception as error:  # noqa: BLE001 - la lectura inicial puede ser el paso que falla
                return error

        def check(_):
            for _ in range(3):
                self.later()
                ops.sweep()

            self.assertEqual((self.states(), self.photos(), len(self.trash())), (["ABORTED"], {}, 1))

        self.each_fault(prepare, sweep, check)

    def test_archivo_ajeno_con_el_mismo_nombre_no_se_sobrescribe(self):
        for existing in ("ANA.png", "ana.PNG"):
            self.reset()
            self.disk.files[FOLDER + existing] = b"ajena"
            status, body = self.create(new_key())
            self.assertEqual((status, body["detail"]["code"]), (409, "IMAGE_NAME_CONFLICT"))
            self.assertEqual((self.photos(), self.bq.operations, self.bq.records), ({existing: b"ajena"}, {}, {}))

    def test_archivo_ajeno_que_aparece_entre_la_comprobacion_y_la_publicacion(self):
        real = storage.Session.upload

        def upload(remote, filename, content):
            real(remote, filename, content)
            self.disk.files[FOLDER + "ANA.png"] = b"ajena"

        with mock.patch.object(storage.Session, "upload", upload):
            status, body = self.create(new_key())

        self.assertEqual((status, body["detail"]["code"]), (409, "IMAGE_NAME_CONFLICT"))
        self.assertEqual((self.photos(), self.states(), self.bq.records), ({"ANA.png": b"ajena"}, ["ABORTED"], {}))

    def test_nombre_usado_por_otro_registro_aunque_falte_el_archivo(self):
        self.referenced = {"ANA.png"}
        self.assertEqual(self.create(new_key())[1]["detail"]["code"], "IMAGE_NAME_CONFLICT")
        self.assertEqual(self.bq.operations, {})

    def test_nombre_de_otro_registro_descubierto_tras_reservar_no_publica_la_foto(self):
        """La consulta de referencias puede terminar despues de la reserva: sigue siendo obligatoria antes del nombre final, tambien al retomar."""

        self.referenced = {"ANA.png"}

        with mock.patch.object(parallel.Deferred, "ready", lambda deferred: False):
            status, body = self.create(new_key())

        self.assertEqual((status, body["detail"]["code"]), (409, "IMAGE_NAME_CONFLICT"))
        self.assertEqual((self.photos(), self.states(), self.bq.records), ({}, ["ABORTED"], {}))

        for retake in (False, True):
            with self.subTest(retake=retake):
                self.reset()
                self.referenced = set()
                key = new_key()

                with mock.patch.object(storage.Session, "upload", side_effect=OSError("corte")):
                    self.assertEqual(self.create(key)[0], 503)

                self.later()
                self.referenced = {"ANA.png"} if retake else set()
                self.assertEqual(self.create(key)[0], 409 if retake else 200)
                self.assertEqual((list(self.photos()), len(self.bq.records)), ([], 0) if retake else (["ANA.png"], 1))

    def test_fallo_de_la_consulta_de_referencias_no_publica_y_se_reintenta(self):
        key = new_key()

        with mock.patch.object(parallel.Deferred, "ready", lambda deferred: False), mock.patch.object(image_cleanup_service, "referenced_elsewhere", side_effect=RuntimeError("BigQuery")):
            self.assertEqual(self.create(key)[0], 503)

        self.assertFalse([name for name in self.photos() if not name.startswith("_tmp_")])
        self.assertEqual(self.bq.records, {})
        self.later()
        self.assertEqual(self.create(key)[0], 200)
        self.assertEqual((list(self.photos()), len(self.bq.records), len(self.bq.audit)), (["ANA.png"], 1, 1))

    def test_con_lecturas_en_paralelo_el_resultado_es_el_mismo(self):
        with mock.patch.object(settings, "perf_parallel_reads", True):
            key = new_key()
            self.assertEqual([self.create(key)[0], self.create(key)[1]["operation"]["replayed"]], [200, True])
            self.assertEqual(self.create(new_key())[0], 409)
            self.assertEqual((len(self.bq.records), len(self.photos()), len(self.bq.audit)), (1, 1, 1))

    def test_misma_clave_con_otros_datos_u_otra_foto_422(self):
        key = new_key()
        self.create(key)
        self.assertEqual(self.create(key, NOTA="otra")[0], 422)
        self.assertEqual(self.create(key, content=picture("green"))[0], 422)
        self.assertEqual(len(self.bq.records), 1)

    def test_operacion_en_curso_responde_202_y_no_escribe(self):
        key = new_key()

        with mock.patch.object(journal, "confirm", side_effect=journal.Unconfirmed()), mock.patch.object(journal, "release"):
            self.assertEqual(self.create(key)[0], 503)

        self.assertEqual(self.create(key), (202, {"operation": {"state": "in_progress"}}))
        self.assertEqual(self.state_of(key), "in_progress")
        self.later()
        self.assertEqual(self.state_of(key), "incomplete")
        self.assertEqual(self.create(key)[0], 200)
        self.assertEqual(self.state_of(key), "succeeded")

    def test_ejecucion_retrasada_no_confirma_tras_el_relevo(self):
        key, real, seen = new_key(), journal.confirm, []

        def late(commit, seat):
            if not seen:
                seen.append(1)
                self.later()
                self.assertEqual(self.retry[0], None)
                self.retry[0] = ThreadPoolExecutor(1).submit(self.create, key).result()        # el reintento toma el relevo y termina

            return real(commit, seat)

        self.retry = [None]

        with mock.patch.object(journal, "confirm", late):
            status, body = self.create(key)

        self.assertEqual(self.retry[0][0], 200)
        self.assertEqual((status, body["detail"]["code"]), (503, "IMAGE_OPERATION_UNKNOWN"))
        self.assertEqual((len(self.bq.records), len(self.bq.audit), list(self.photos())), (1, 1, ["ANA.png"]))

    def test_sin_tiempo_restante_no_se_escribe_en_el_almacenamiento(self):
        with mock.patch.object(ops, "SAFETY_SECONDS", journal.LEASE_SECONDS + 1):
            self.assertEqual(self.create(new_key())[1]["detail"]["code"], "STORAGE_UNAVAILABLE")

        self.assertEqual(self.photos(), {})

    def test_sin_fila_de_bloqueo_no_se_reserva_nada(self):
        self.bq.lock_row = False
        self.assertEqual(self.create(new_key())[0], 500)
        self.assertEqual((self.photos(), self.bq.operations, self.bq.records), ({}, {}, {}))

    def test_abortos_por_concurrencia_se_reintentan(self):
        self.bq.aborts = 4
        self.assertEqual(self.create(new_key())[0], 200)

    def test_corte_de_transporte_al_confirmar_responde_reintentable_y_no_duplica(self):
        send = journal._run

        for written in (False, True):
            with self.subTest(written=written):
                self.reset()
                key, cut = new_key(), []

                def run(sql, config):
                    if "cm_img_fence" not in sql or cut:
                        return send(sql, config)

                    cut.append(sql)

                    if written:
                        send(sql, config)

                    raise ConnectionError("corte sin clasificar")

                with mock.patch.object(journal, "_run", run), self.assertLogs("app.services.image_journal", "ERROR"):
                    first = self.create(key)

                self.assertEqual(first[0], 503, first)
                self.later(1)
                self.assertEqual(self.create(key)[0], 200)
                self.assertEqual((len(cut), self.states(), len(self.photos())), (1, ["COMMITTED"], 1))

    def test_permisos(self):
        for name, expected in (("VIEWER", 403), ("SIN_ROL", 403), ("ADMIN_OTRA_ORG", 403), ("ADMIN", 200)):
            self.reset()
            self.actor = ACTORS[name]
            self.assertEqual(self.create(new_key())[0], expected, name)

        self.actor = user("u-x", [("orgA", "EDITOR")], grants=[("orgA", "otro")])
        self.assertEqual(self.create(new_key())[0], 403)

    def test_la_clave_es_de_cada_usuario(self):
        key = new_key()
        self.create(key)
        self.actor = ACTORS["ADMIN"]
        self.assertEqual(self.state_of(key), "not_found")

    def test_entradas_invalidas_no_escriben_nada(self):
        for expected, kwargs in ((400, {"filename": "x.gif"}), (400, {"content": b"no es una imagen"}), (400, {"name": ""}), (400, {"name": "../../x"}), (400, {"DESCONOCIDO": 1})):
            self.assertEqual(self.create(new_key(), **kwargs)[0], expected, kwargs)

        self.assertEqual(self.create(None)[0], 400)
        self.assertEqual((self.bq.operations, self.photos()), ({}, {}))

    def test_el_alta_sin_archivo_no_puede_inventar_el_nombre(self):
        status, body = self.request("POST", "/catalogs/c1/records", body={"NOMBRE": "ANA", "FOTO": "ANA.png"})
        self.assertEqual((status, body["detail"]["code"]), (400, "IMAGE_REQUIRES_UPLOAD"))


class Concurrency(Base):
    """Entre instancias las colas no se comparten: se llama a la reserva y a la confirmacion SIN cola, y solo queda la garantia de BigQuery."""

    def without_queue(self):
        def direct(run):
            def call(item, seat=None):
                result = run([item])[0]

                if isinstance(result, BaseException):
                    raise result

                return result

            return call

        return mock.patch.multiple(journal, reserve=direct(journal._reserve_batch), confirm=direct(journal._confirm_batch))

    def run_many(self, calls):
        with ThreadPoolExecutor(len(calls)) as pool:
            return [future.result() for future in [pool.submit(call) for call in calls]]

    def test_misma_clave_y_mismo_nombre_a_la_vez(self):
        for instances in (False, True):
            for same_key in (True, False):
                with self.subTest(instances=instances, same_key=same_key):
                    self.reset()
                    shared = new_key()
                    calls = [lambda: self.create(shared if same_key else new_key())] * 6

                    if instances:
                        with self.without_queue():
                            results = self.run_many(calls)
                    else:
                        results = self.run_many(calls)

                    self.assertEqual((len(self.bq.records), len(self.photos()), len(self.bq.audit)), (1, 1, 1))
                    statuses = {status for status, _ in results}
                    self.assertIn(200, statuses)
                    # Con la misma clave, quien llega tarde puede ver el archivo ya publicado por su propia operacion: 409 solo si el nombre es de otra.
                    self.assertTrue(statuses <= ({200, 202} if same_key else {200, 409}), results)

    def test_seis_distintas_a_la_vez_terminan_todas(self):
        results = self.run_many([lambda n=n: self.create(new_key(), name=f"P{n}") for n in range(6)])
        self.assertEqual([status for status, _ in results], [200] * 6)
        self.assertEqual((len(self.bq.records), len(self.photos()), len(self.bq.audit)), (6, 6, 6))

    def test_el_lote_agrupa_y_uno_rechazado_no_arrastra_a_los_demas(self):
        operations = [operation(n, sha256="s", bytes=1) for n in range(3)]
        self.assertEqual([item.kind for item in journal._reserve_batch(operations)], ["new"] * 3)
        self.assertEqual(self.bq.statements, ["reserve"])
        commits = [journal.Commit(op, catalog_service.prepare_record_insert("c1", {"NOMBRE": "x", "FOTO": op.archivo}, "u", op.registro_id)) for op in operations]
        self.bq.operations[operations[1].operacion_id]["fence"] = 9
        results = journal._confirm_batch(commits)
        self.assertEqual((results[0], results[2]), (True, True))
        self.assertIsInstance(results[1], journal.FenceLost)
        self.assertEqual(set(self.bq.records), {"r0", "r2"})

    def test_un_grupo_escribe_todas_sus_altas_con_un_insert_por_tabla(self):
        operations = [operation(n, sha256="s", bytes=1) for n in range(4)]
        journal._reserve_batch(operations)
        row = audit_service.build_row(ACTORS["EDITOR"], "CREATE_RECORD", record_id="r0")
        values = [{"NOMBRE": "x"}, {"NOMBRE": "y", "NOTA": "n"}, {"NOTA": "z", "NOMBRE": "w"}, {"NOMBRE": "v"}]
        commits = [journal.Commit(op, catalog_service.prepare_record_insert("c1" if n < 3 else "c2", {**values[n], "FOTO": op.archivo}, "u", op.registro_id), audit_service.insert_parts(row))
                   for n, op in enumerate(operations)]
        sql, params = journal.confirm_script(commits)
        self.assertEqual((sql.count("INSERT INTO"), sql.count("UPDATE"), sql.count("RAISE"), sql.count("ASSERT")), (2, 1, 1, 0))          # c1 y c2 comparten tabla en esta prueba
        self.assertEqual(sql.count("DEFAULT"), 2)                                         # las dos altas sin NOTA
        names = [param.name for param in params]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(world.re.findall(r"(?<!@)@(\w+)", sql.replace("@@row_count", ""))), set(names))
        self.assertEqual(journal._confirm_batch(commits), [True] * 4)
        self.assertEqual([(r["registro_id"], r["NOMBRE"], r.get("NOTA")) for r in self.bq.records.values()], [("r0", "x", None), ("r1", "y", "n"), ("r2", "w", "z"), ("r3", "v", None)])
        self.assertEqual((len(self.bq.audit), self.states()), (4, ["COMMITTED"] * 4))

    def test_el_grupo_espera_a_quien_se_anuncio_y_no_mas_de_lo_previsto(self):
        batches = []
        queue = journal.GroupQueue(lambda batch: batches.append(sorted(batch)) or batch, threading.Lock(), 5)
        seats = [journal.Seat(queue) for _ in range(6)]

        def arrive(n):
            time.sleep(n * 0.02)
            return queue.submit(n, seats[n])

        self.run_many([lambda n=n: arrive(n) for n in range(6)])
        self.assertEqual(batches, [[0, 1, 2, 3, 4, 5]])
        started = time.monotonic()
        queue.submit(7)                                          # nadie anunciado: sin espera

        with journal.Seat(queue):
            pass                                                 # quien falla antes de entregar deja de esperarse

        queue.submit(8)
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(queue._expected, 0)
        queue._gather = 0.05

        with journal.Seat(queue):
            self.assertEqual(queue.submit(9), 9)                 # alguien anunciado que no llega: solo el tope

    def test_un_alta_que_falla_no_deja_anuncios_ni_conexiones(self):
        closed = []

        with mock.patch.object(world.Ftp, "quit", lambda ftp: closed.append(ftp)):
            for parallel_reads in (False, True):
                with mock.patch.object(settings, "perf_parallel_reads", parallel_reads):
                    for at in range(1, 8):
                        self.reset()
                        self.faults.arm(at, False)
                        connections, closed[:] = [], []

                        with mock.patch.object(ftp_service, "connect", lambda: connections.append(1) or self.connect()):
                            self.create(new_key())

                        self.assertEqual(len(connections), len(closed))
                        self.assertEqual((journal._reservations._expected, journal._confirmations._expected), (0, 0))

    def test_repetidos_dentro_del_mismo_lote(self):
        first = operation(1, "A.png")
        batch = [first, operation(1, "A.png", operacion_id=first.operacion_id), operation(2, "a.PNG")]
        self.assertEqual([item.kind for item in journal._reserve_batch(batch)], ["new", "existing", "name_taken"])

    def test_la_cola_entrega_a_cada_quien_su_resultado_y_no_se_bloquea_con_un_fallo(self):
        def run(batch):
            if "malo" in batch:
                raise ValueError("lote")

            return [item * 2 for item in batch]

        queue = journal.GroupQueue(run, threading.Lock())
        self.assertEqual(sorted(self.run_many([lambda n=n: queue.submit(n) for n in range(30)])), [n * 2 for n in range(30)])

        with self.assertRaises(ValueError):
            queue.submit("malo")

        self.assertEqual(queue.submit(4), 8)

        with mock.patch.object(journal, "QUEUE_WAIT_SECONDS", 0.01), queue._turn, self.assertRaises(journal.QueueBusy):
            queue.submit(1)

        self.assertEqual(queue._waiting, [])


class Replace(Base):
    def test_otra_extension_retira_la_anterior_a_la_papelera(self):
        self.seed()
        self.assertEqual(self.upload(picture("blue", "JPEG"), "y.jpg")[0], 200)
        self.assertEqual((list(self.photos()), self.trash(), self.states()), (["ANA.jpg"], [b"anterior"], ["COMMITTED"]))
        self.assertEqual((self.bq.records["r1"]["FOTO"], len(self.bq.audit)), ("ANA.jpg", 1))

    def test_mismo_nombre_conserva_la_anterior_en_la_papelera(self):
        self.seed()
        self.assertEqual(self.upload()[0], 200)
        self.assertEqual((list(self.photos()), self.trash()), (["ANA.png"], [b"anterior"]))
        self.assertNotEqual(self.photos()["ANA.png"], b"anterior")

    def test_primera_foto_y_foto_compartida(self):
        self.seed(photo=None, content=None)
        self.assertEqual(self.upload()[0], 200)
        self.assertEqual(list(self.photos()), ["ANA.png"])
        self.reset()
        self.seed(photo="COMUN.png")
        self.referenced = {"COMUN.png"}
        self.assertEqual(self.upload()[0], 200)
        self.assertEqual(set(self.photos()), {"ANA.png", "COMUN.png"})

    def test_cada_fallo_conserva_una_foto_valida_y_se_resuelve(self):
        for filename, kind in (("y.png", "PNG"), ("y.jpg", "JPEG")):
            for retry in (True, False):
                new = picture("blue", kind)

                def check(result, retry=retry, filename=filename, new=new):
                    self.assertIn(result[0], (200, 409, 500, 503), result)
                    self.later()

                    if retry:
                        status, body = self.upload(new, filename)
                        self.assertEqual(status, 200, body)

                    for _ in range(2):
                        self.later()
                        ops.sweep()

                    current = self.bq.records["r1"]["FOTO"]
                    self.assertEqual(list(self.photos()), [current])
                    self.assertTrue(set(self.states()) <= {"COMMITTED", "ABORTED"}, self.states())

                    if "COMMITTED" in self.states():
                        self.assertIn(b"anterior", self.trash())
                    else:
                        self.assertEqual(self.photos(), {"ANA.png": b"anterior"})

                self.each_fault(self.seed, lambda filename=filename, new=new: self.upload(new, filename), check)

    def test_registro_cambiado_mientras_tanto_no_se_pisa(self):
        self.seed()
        real = journal.confirm

        def confirm(commit, seat):
            self.bq.records["r1"]["FOTO"] = "OTRA.png"
            return real(commit, seat)

        with mock.patch.object(journal, "confirm", confirm):
            self.assertEqual(self.upload(picture("blue", "JPEG"), "y.jpg")[0], 409)

        self.assertEqual((self.bq.records["r1"]["FOTO"], list(self.photos()), self.states()), ("OTRA.png", ["ANA.png"], ["ABORTED"]))

    def test_archivo_ajeno_no_se_reemplaza(self):
        self.seed(photo="VIEJA.png")
        self.disk.files[FOLDER + "ANA.png"] = b"ajena"
        self.assertEqual(self.upload()[0], 409)
        self.assertEqual(self.photos(), {"VIEJA.png": b"anterior", "ANA.png": b"ajena"})


class Rename(Base):
    def edit(self, name="EVA"):
        return self.request("PUT", "/catalogs/c1/records/r1", body={"NOMBRE": name})

    def test_renombra_archivo_y_registro(self):
        self.seed()
        self.assertEqual(self.edit(), (200, {"status": "ok"}))
        self.assertEqual((self.photos(), self.bq.records["r1"]["FOTO"], self.states()), ({"EVA.png": b"anterior"}, "EVA.png", ["COMMITTED"]))

    def test_destino_ocupado_no_guarda_nada(self):
        self.seed()
        self.disk.files[FOLDER + "EVA.png"] = b"ajena"
        self.assertEqual(self.edit()[0], 409)
        self.assertEqual((self.bq.records["r1"]["NOMBRE"], self.photos()), ("ANA", {"ANA.png": b"anterior", "EVA.png": b"ajena"}))

    def test_sin_archivo_el_registro_conserva_el_nombre_anterior(self):
        self.seed(content=None)
        self.assertEqual(self.edit()[0], 200)
        self.assertEqual((self.bq.records["r1"]["FOTO"], self.states()), ("ANA.png", ["ABORTED"]))

    def test_cada_fallo_termina_con_registro_y_archivo_de_acuerdo(self):
        def check(result):
            for _ in range(3):
                self.later()
                ops.sweep()

            record = self.bq.records["r1"]
            self.assertEqual(self.photos(), {record["FOTO"]: b"anterior"})
            self.assertEqual(record["FOTO"], f"{record['NOMBRE']}.png")
            self.assertTrue(set(self.states()) <= {"COMMITTED", "ABORTED"}, self.states())

            if result[0] == 200:
                self.assertEqual(record["FOTO"], "EVA.png")

        self.each_fault(self.seed, self.edit, check)


class Switch(Base):
    def test_apagado_por_omision_e_invalido_equivale_a_off(self):
        self.assertEqual(Settings.model_fields["image_operations"].default, "off")

        with mock.patch.object(settings, "image_operations", "cualquier cosa"), mock.patch.dict(ops._warned, invalid_mode=False), self.assertLogs(ops.logger, "WARNING") as logs:
            self.assertEqual(ops.mode(), "off")

        self.assertNotIn("cualquier", " ".join(logs.output))

    def test_apagado_no_toca_el_registro_de_operaciones(self):
        with mock.patch.object(settings, "image_operations", "off"):
            self.assertNotIn("image_create", self.request("GET", "/catalogs/c1/schema")[1].get("capabilities", {}))
            self.assertEqual(self.create(new_key())[0], 409)
            self.assertFalse(ops.name_reserved(OrgFolder("/public_html/Fotos/OrgA/", FOLDER), "ANA.png"))
            self.assertEqual(ops.sweep(), {"completed": 0, "undone": 0, "failed": 0, "skipped": 0})

        self.assertEqual(self.bq.statements, [])

    def test_drenado_no_crea_pero_retoma_consulta_y_protege(self):
        key = new_key()

        with mock.patch.object(journal, "confirm", side_effect=journal.Unconfirmed()):
            self.create(key)

        with mock.patch.object(settings, "image_operations", "drain"):
            self.assertNotIn("image_create", self.request("GET", "/catalogs/c1/schema")[1].get("capabilities", {}))
            self.assertEqual(self.create(new_key(), name="OTRA")[0], 503)
            self.assertTrue(ops.name_reserved(OrgFolder("/public_html/Fotos/OrgA/", FOLDER), "ana.PNG"))
            self.later()
            self.assertEqual(self.create(key)[0], 200)

        self.assertEqual(len(self.bq.records), 1)

    def test_solo_catalogos_compatibles(self):
        self.assertTrue(self.request("GET", "/catalogs/c1/schema")[1]["capabilities"]["image_create"])

        for change in ({"proyecto_bigquery": "otro"}, {"permite_imagenes": False}, {"campo_nombre_imagen": None}, {"modo_vigencia": "historico"}):
            self.assertFalse(ops.compatible({**self.catalog, **change}, self.fields), change)

        self.assertFalse(ops.compatible(self.catalog, [*self.fields, {**self.fields[2], "campo_id": "f4", "nombre_campo": "FOTO2"}]))


class RequiredImage(Base):
    def test_d8_solo_se_retira_con_e3_activa_en_la_unica_imagen(self):
        optional = {**self.fields[2], "obligatorio": False}
        check = catalog_service._assert_image_not_required
        check(optional, "IMAGEN", True, True)

        for args in ((optional, "IMAGEN", True, False), (None, "IMAGEN", True, True)):
            with self.assertRaises(CatalogIntegrityRejection):
                check(*args)

    def test_segunda_imagen_bloqueada_si_la_actual_es_obligatoria(self):
        with self.assertRaises(CatalogIntegrityRejection):
            catalog_service._assert_single_required_image(self.fields, True)

        catalog_service._assert_single_required_image(self.fields, False)

        with mock.patch.object(settings, "image_operations", "off"):
            catalog_service._assert_single_required_image(self.fields, True)

    def test_d4_la_importacion_se_rechaza_completa_en_cualquier_modo(self):
        for mode in ("off", "on"):
            with mock.patch.object(settings, "image_operations", mode):
                for call in (catalog_import_service.preview_records, catalog_import_service.import_records_into_catalog):
                    with self.assertRaises(HTTPException) as caught:
                        call("c1", "a.csv", b"NOMBRE\nANA\n", "u")

                    self.assertEqual((caught.exception.status_code, caught.exception.detail), (400, ops.MSG_IMPORT_REQUIRED))

        self.assertEqual(self.bq.statements, [])


if __name__ == "__main__":
    unittest.main()
