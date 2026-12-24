"""Logo por organizacion: almacenamiento FTPS (falso), referencia interna, autorizacion, subida, reemplazo, borrado, errores y que nada interno llegue al navegador.

Sin red: FTPS y BigQuery son memorias. Nunca se escribe en produccion.

    python -m unittest discover -s tests -v
"""

import asyncio
import ftplib
import io
import json
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from PIL import Image

from test_authorization import arequest
from test_auth_security import mod  # noqa: F401  (configura el entorno de pruebas antes de importar la app)

from app.config import settings
from app.main import app
from app.routes import organizations as organizations_routes
from app.services import branding_service as bs
from app.services import branding_storage as storage
from app.services import ftp_service as ftp_mod
from app.services.audit_service import AuditAction, audit_service
from app.services.visibility import serialize_organizations
from app.utils import rate_limit as rl
from app.utils.auth import get_current_user

ROOT = Path(__file__).resolve().parents[2]
A, B = "orgA", "orgB"
BASE_A = "/public_html/Fotos/Huerpel/"
BASE_B = "/public_html/Fotos/Mena/"


def person(uid, roles=(), super_admin=False, grants=()):
    return {"usuario_id": uid, "email": f"{uid}@grupogranauto.mx", "nombre": uid, "is_super_admin": super_admin,
            "roles": [{"organizacion_id": o, "rol": r} for o, r in roles],
            "catalog_grants": [{"organizacion_id": o, "catalogo_id": c} for o, c in grants]}


SUPER = person("sa", super_admin=True)
ADMIN_A = person("admin-a", [(A, "ADMIN")])
ADMIN_B = person("admin-b", [(B, "ADMIN")])
VIEWER = person("viewer", [(A, "VIEWER")], grants=[(A, "c1")])
EDITOR = person("editor", [(A, "EDITOR")], grants=[(A, "c1")])
VIEWER_NO_CATALOG = person("viewer-nc", [(A, "VIEWER")])
NOBODY = person("nobody")


def image_bytes(fmt="PNG", size=(40, 20), color=(120, 30, 160)):
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, fmt)

    return out.getvalue()


PNG, JPG, WEBP = image_bytes("PNG"), image_bytes("JPEG"), image_bytes("WEBP")


# --- Memorias ----------------------------------------------------------------------------------------------------------------------------------

class MemoryLogos:
    """Misma semantica que LogoRepository (solo organizaciones activas)."""

    def __init__(self):
        self.orgs = {A: {"organizacion_id": A, "ruta_ftp_base": BASE_A, "logo_ruta": None},
                     B: {"organizacion_id": B, "ruta_ftp_base": BASE_B, "logo_ruta": None}}
        self.fail_set = False
        self.writes = []

    def get(self, organization_id):
        row = self.orgs.get(organization_id)

        return dict(row) if row else None

    def set_logo(self, organization_id, reference):
        if self.fail_set:
            raise RuntimeError("BigQuery no disponible: proyecto base-maestra-gn")

        self.writes.append(reference)
        self.orgs[organization_id]["logo_ruta"] = reference


class FakeFtp:
    def __init__(self, service):
        self.service = service
        self.cwdp = "/"

    def _boom(self, op):
        if op in self.service.fail:
            raise self.service.fail[op]

    def cwd(self, path):
        self._boom("cwd")
        path = path.rstrip("/") or "/"
        self.service.visited.append(path)

        if path not in self.service.dirs:
            raise ftplib.error_perm(f"550 {path}: No such file or directory")

        self.cwdp = path

    def nlst(self):
        self._boom("nlst")
        prefix = self.cwdp.rstrip("/") + "/"
        names = {p[len(prefix):] for p in self.service.files if p.startswith(prefix) and "/" not in p[len(prefix):]}
        names |= {d[len(prefix):] for d in self.service.dirs if d.startswith(prefix) and "/" not in d[len(prefix):]}

        return sorted(names)

    def mkd(self, path):
        self._boom("mkd")
        self.service.dirs.add(path.rstrip("/"))

    def storbinary(self, command, stream):
        self._boom("store")
        self.service.files[self.cwdp.rstrip("/") + "/" + command[len("STOR "):]] = stream.read()

    def retrbinary(self, command, callback):
        self._boom("retr")
        data = self.service.files[self.cwdp.rstrip("/") + "/" + command[len("RETR "):]]

        for index in range(0, len(data), 512):
            callback(data[index:index + 512])

    def delete(self, name):
        self._boom("delete")
        del self.service.files[self.cwdp.rstrip("/") + "/" + name]

    def quit(self):
        pass

    def close(self):
        pass


class FakeFtpService(ftp_mod.FTPService):
    """FTPService real (validaciones y OrgFolder incluidas) con un FTP en memoria."""

    def __init__(self):
        self.dirs = {"/", "/public_html", "/public_html/Fotos", BASE_A.rstrip("/"), BASE_B.rstrip("/")}
        self.files = {}
        self.fail = {}
        self.visited = []
        self.connections = 0

    def connect(self):
        self.connections += 1
        self._boom_connect()

        return FakeFtp(self)

    def _boom_connect(self):
        if "connect" in self.fail:
            raise self.fail["connect"]

    def logo_files(self, base=BASE_A):
        prefix = base + "_branding/"

        return sorted(p[len(prefix):] for p in self.files if p.startswith(prefix))


class BrandingCase(unittest.TestCase):
    def setUp(self):
        self.repo = MemoryLogos()
        self.ftp = FakeFtpService()
        self.service = bs.BrandingService(self.repo, ftp=self.ftp)
        self.events = []

        patcher = mock.patch.object(audit_service, "event", lambda actor, action, **kw: self.events.append((action, kw)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def code(self, status, func, *args, **kwargs):
        with self.assertRaises(HTTPException) as caught:
            func(*args, **kwargs)

        self.assertEqual(caught.exception.status_code, status)

        return caught.exception.detail["code"], caught.exception.detail["message"]

    def actions(self):
        return [a for a, _ in self.events]


# --- Almacenamiento y referencia ------------------------------------------------------------------------------------------------------------

class Storage(BrandingCase):
    def test_se_guarda_en_la_carpeta_branding_de_la_ruta_base_real(self):
        self.service.save(ADMIN_A, A, PNG, ".png")

        self.assertEqual(self.ftp.logo_files(), ["logo.png"])
        self.assertIn("/public_html/Fotos/Huerpel/_branding/logo.png", self.ftp.files)

    def test_se_respeta_la_ruta_base_de_cada_organizacion_sin_asumir_formato(self):
        self.repo.orgs[B]["ruta_ftp_base"] = "/public_html/Fotos/Mena/Personal/"
        self.ftp.dirs.add("/public_html/Fotos/Mena/Personal")
        self.service.save(SUPER, B, PNG, ".png")

        self.assertIn("/public_html/Fotos/Mena/Personal/_branding/logo.png", self.ftp.files)
        self.assertEqual(self.repo.orgs[B]["logo_ruta"], "_branding/logo.png")

    def test_la_ruta_base_sin_barra_final_tambien_funciona(self):
        self.repo.orgs[A]["ruta_ftp_base"] = "/public_html/Fotos/Huerpel"
        self.service.save(ADMIN_A, A, PNG, ".png")

        self.assertEqual(self.ftp.logo_files(), ["logo.png"])

    def test_bigquery_guarda_solo_la_referencia_relativa(self):
        self.service.save(ADMIN_A, A, WEBP, ".webp")
        reference = self.repo.orgs[A]["logo_ruta"]

        self.assertEqual(reference, "_branding/logo.webp")

        for forbidden in ("public_html", "ftp", "Huerpel", "http", "@", "serverneubox", settings.ftp_host):
            self.assertNotIn(forbidden, reference)

        self.assertFalse(reference.startswith("/"))

    def test_la_carpeta_se_crea_si_falta(self):
        self.assertNotIn("/public_html/Fotos/Huerpel/_branding", self.ftp.dirs)
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.assertIn("/public_html/Fotos/Huerpel/_branding", self.ftp.dirs)

    def test_solo_se_toca_la_carpeta_de_la_organizacion(self):
        self.service.save(ADMIN_A, A, PNG, ".png")

        for visited in self.ftp.visited:
            self.assertTrue(visited.startswith("/public_html/Fotos/Huerpel"), visited)

    def test_la_referencia_guardada_se_valida_estrictamente(self):
        for good in ("_branding/logo.png", "_branding/logo.jpg", "_branding/logo.webp"):
            self.assertTrue(storage.parse_logo_ref(good).startswith("logo."))

        for bad in ("../logo.png", "_branding/../logo.png", "/_branding/logo.png", "_branding/logo.php", "_branding/logo.svg", "_branding/logo.png ",
                    "_branding/LOGO.PNG", "_branding/logo.jpeg", "logo.png", "_branding/x/logo.png", "", None, 7, "ftp://host/_branding/logo.png",
                    "/public_html/Fotos/Huerpel/_branding/logo.png", "_branding\\logo.png"):
            with self.subTest(bad=bad):
                with self.assertRaises(ftp_mod.UnsafeFtpValue):
                    storage.parse_logo_ref(bad)

    def test_una_ruta_base_invalida_no_llega_al_ftp(self):
        for base in ("/etc/passwd", "/public_html/Fotos/../x/", "/public_html/Fotos/", "relativa/", "/public_html/Fotos/Hu  erpel/"):
            self.repo.orgs[A]["ruta_ftp_base"] = base

            with self.subTest(base=base):
                self.assertEqual(self.code(400, self.service.save, ADMIN_A, A, PNG, ".png")[0], "LOGO_STORAGE_NOT_CONFIGURED")

        self.assertEqual(self.ftp.connections, 0)

    def test_organizacion_sin_ruta_ftp(self):
        self.repo.orgs[A]["ruta_ftp_base"] = None

        self.assertEqual(self.code(400, self.service.save, ADMIN_A, A, PNG, ".png")[0], "LOGO_STORAGE_NOT_CONFIGURED")
        self.assertEqual(self.ftp.connections, 0)

    def test_extension_no_permitida_para_el_nombre_fisico(self):
        for extension in (".svg", ".gif", ".php", ".png.php", "", None, "/../x", ".jpeg"):
            with self.subTest(extension=extension):
                with self.assertRaises(ftp_mod.UnsafeFtpValue):
                    storage.logo_filename(extension)

    def test_el_nombre_fisico_es_siempre_logo_mas_extension(self):
        for extension in (".png", ".jpg", ".webp"):
            self.assertEqual(storage.logo_filename(extension), f"logo{extension}")


# --- Subir, reemplazar, quitar -----------------------------------------------------------------------------------------------------------

class Lifecycle(BrandingCase):
    def test_subir_actualiza_logo_ruta_y_audita_sin_rutas_ni_bytes(self):
        result = self.service.save(ADMIN_A, A, PNG, ".png")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.repo.orgs[A]["logo_ruta"], "_branding/logo.png")
        self.assertEqual(self.actions(), [AuditAction.ORG_LOGO_CHANGED])

        _, kwargs = self.events[0]
        dump = json.dumps(kwargs, default=str)

        self.assertEqual(kwargs["organization_id"], A)
        self.assertEqual(kwargs["metadata"], {"extension": ".png", "size_bytes": len(PNG), "replaced": False})

        for forbidden in ("public_html", "_branding", "ftp", "Huerpel", "base64", "PNG\\x"):
            self.assertNotIn(forbidden, dump)

    def test_reemplazar_con_otra_extension_activa_el_nuevo_y_borra_el_anterior(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.service.save(ADMIN_A, A, WEBP, ".webp")

        self.assertEqual(self.repo.orgs[A]["logo_ruta"], "_branding/logo.webp")
        self.assertEqual(self.ftp.logo_files(), ["logo.webp"])
        self.assertTrue(self.events[-1][1]["metadata"]["replaced"])

    def test_reemplazar_con_la_misma_extension_sobrescribe(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        other = image_bytes("PNG", (10, 10), (1, 2, 3))
        self.service.save(ADMIN_A, A, other, ".png")

        self.assertEqual(self.ftp.files["/public_html/Fotos/Huerpel/_branding/logo.png"], other)
        self.assertEqual(self.ftp.logo_files(), ["logo.png"])

    def test_si_falla_borrar_el_archivo_anterior_el_logo_nuevo_sigue_activo(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.ftp.fail["delete"] = ftplib.error_perm("550 /public_html/Fotos/Huerpel/_branding/logo.png: permiso denegado")

        result = self.service.save(ADMIN_A, A, WEBP, ".webp")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.repo.orgs[A]["logo_ruta"], "_branding/logo.webp")
        self.assertIn("logo.webp", self.ftp.logo_files())

        # La limpieza pendiente se resuelve en el siguiente alta (nombres fijos).
        del self.ftp.fail["delete"]
        self.service.save(ADMIN_A, A, WEBP, ".webp")
        self.assertEqual(self.ftp.logo_files(), ["logo.webp"])

    def test_si_falla_la_subida_la_organizacion_conserva_su_logo(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.ftp.fail["store"] = ftplib.error_perm("550 /public_html/Fotos/Huerpel/_branding/logo.webp: cuota excedida")

        self.assertEqual(self.code(502, self.service.save, ADMIN_A, A, WEBP, ".webp")[0], "LOGO_SAVE_FAILED")
        self.assertEqual(self.repo.orgs[A]["logo_ruta"], "_branding/logo.png")
        self.assertEqual(self.ftp.logo_files(), ["logo.png"])
        self.assertEqual(self.actions(), [AuditAction.ORG_LOGO_CHANGED])             # solo el primero

    def test_si_falla_bigquery_tras_subir_se_retira_el_archivo_nuevo_y_queda_el_anterior(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.repo.fail_set = True

        self.assertEqual(self.code(500, self.service.save, ADMIN_A, A, WEBP, ".webp")[0], "LOGO_SAVE_FAILED")
        self.assertEqual(self.repo.orgs[A]["logo_ruta"], "_branding/logo.png")
        self.assertEqual(self.ftp.logo_files(), ["logo.png"])

    def test_si_falla_bigquery_con_la_misma_extension_no_se_borra_el_logo_vigente(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.repo.fail_set = True

        self.code(500, self.service.save, ADMIN_A, A, PNG, ".png")
        self.assertEqual(self.ftp.logo_files(), ["logo.png"])
        self.assertEqual(self.repo.orgs[A]["logo_ruta"], "_branding/logo.png")

    def test_quitar_pone_logo_ruta_en_null_y_borra_el_archivo(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        result = self.service.remove(ADMIN_A, A)

        self.assertEqual(result, {"status": "ok", "removed": True})
        self.assertIsNone(self.repo.orgs[A]["logo_ruta"])
        self.assertEqual(self.ftp.logo_files(), [])
        self.assertEqual(self.actions(), [AuditAction.ORG_LOGO_CHANGED, AuditAction.ORG_LOGO_REMOVED])

        dump = json.dumps(self.events[-1][1], default=str)
        self.assertNotIn("public_html", dump)
        self.assertNotIn("_branding", dump)

    def test_si_falla_borrar_el_archivo_al_quitar_la_organizacion_no_se_rompe(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.ftp.fail["delete"] = ftplib.error_perm("550 /public_html/...")

        self.assertEqual(self.service.remove(ADMIN_A, A)["removed"], True)
        self.assertIsNone(self.repo.orgs[A]["logo_ruta"])

    def test_si_falla_bigquery_al_quitar_no_se_toca_el_archivo(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.repo.fail_set = True

        self.assertEqual(self.code(500, self.service.remove, ADMIN_A, A)[0], "LOGO_REMOVE_FAILED")
        self.assertEqual(self.ftp.logo_files(), ["logo.png"])
        self.assertEqual(self.repo.orgs[A]["logo_ruta"], "_branding/logo.png")

    def test_quitar_sin_logo_es_idempotente_y_no_audita(self):
        self.assertEqual(self.service.remove(ADMIN_A, A), {"status": "ok", "removed": False})
        self.assertEqual(self.events, [])
        self.assertEqual(self.ftp.connections, 0)

    def test_organizacion_inexistente_o_inactiva(self):
        self.assertEqual(self.code(404, self.service.save, SUPER, "nada", PNG, ".png")[0], "ORGANIZATION_NOT_FOUND")
        self.assertEqual(self.code(404, self.service.remove, SUPER, "nada")[0], "ORGANIZATION_NOT_FOUND")
        self.assertEqual(self.code(404, self.service.read, "nada")[0], "ORGANIZATION_NOT_FOUND")

    def test_cada_organizacion_tiene_su_propio_logo(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.service.save(ADMIN_B, B, JPG, ".jpg")

        self.assertEqual(self.service.read(A).content_type, "image/png")
        self.assertEqual(self.service.read(B).content_type, "image/jpeg")
        self.assertEqual(self.ftp.logo_files(BASE_A), ["logo.png"])
        self.assertEqual(self.ftp.logo_files(BASE_B), ["logo.jpg"])


# --- Lectura -------------------------------------------------------------------------------------------------------------------------------

class Reading(BrandingCase):
    def test_devuelve_bytes_con_el_content_type_correcto(self):
        for extension, data, content_type in ((".png", PNG, "image/png"), (".jpg", JPG, "image/jpeg"), (".webp", WEBP, "image/webp")):
            with self.subTest(extension=extension):
                self.service.save(ADMIN_A, A, data, extension)
                logo = self.service.read(A)

                self.assertEqual((logo.data, logo.content_type), (data, content_type))
                self.assertRegex(logo.etag, r'^"[0-9a-f]{32}"$')

    def test_sin_logo_es_404_logo_not_configured(self):
        code, message = self.code(404, self.service.read, A)

        self.assertEqual(code, "LOGO_NOT_CONFIGURED")
        self.assertNotIn("public_html", message)
        self.assertEqual(self.ftp.connections, 0)

    def test_referencia_sin_archivo_es_404_logo_not_found_y_no_se_borra_la_referencia(self):
        self.repo.orgs[A]["logo_ruta"] = "_branding/logo.png"

        with self.assertLogs("app.services.branding_service", level="WARNING") as logs:
            code, message = self.code(404, self.service.read, A)

        self.assertEqual(code, "LOGO_NOT_FOUND")
        self.assertEqual(self.repo.orgs[A]["logo_ruta"], "_branding/logo.png")      # un GET nunca repara datos
        self.assertEqual(self.repo.writes, [])
        self.assertTrue(any("inconsistencia" in line.lower() or "no esta en el FTPS" in line for line in logs.output))

        for private in ("public_html", "Huerpel", "_branding", "550"):
            self.assertNotIn(private, message)

    def test_ftps_caido_es_503_generico(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.ftp.fail["connect"] = ConnectionRefusedError("[Errno 111] svgs422.serverneubox.com.mx:21 /public_html/Fotos/Huerpel")

        with self.assertLogs("app.services.branding_service", level="ERROR"):
            code, message = self.code(503, self.service.read, A)

        self.assertEqual(code, "LOGO_UNAVAILABLE")

        for private in ("serverneubox", "public_html", "Huerpel", "Errno", "21"):
            self.assertNotIn(private, message)

    def test_error_de_ftps_550_no_se_expone(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.ftp.fail["retr"] = ftplib.error_perm("550 /public_html/Fotos/Huerpel/_branding/logo.png: Permission denied")

        with self.assertLogs("app.services.branding_service", level="ERROR"):
            code, message = self.code(503, self.service.read, A)

        self.assertNotIn("550", message)
        self.assertNotIn("public_html", message)

    def test_referencias_manipuladas_no_llegan_al_ftps(self):
        for bad in ("../../etc/passwd", "_branding/../logo.png", "/public_html/Fotos/Mena/_branding/logo.png", "_branding/logo.php", "x"):
            self.repo.orgs[A]["logo_ruta"] = bad

            with self.subTest(bad=bad):
                with self.assertLogs("app.services.branding_service", level="WARNING"):
                    self.assertEqual(self.code(404, self.service.read, A)[0], "LOGO_NOT_FOUND")

        self.assertEqual(self.ftp.connections, 0)

    def test_nunca_lee_el_logo_de_otra_organizacion(self):
        self.service.save(ADMIN_B, B, PNG, ".png")

        self.assertEqual(self.code(404, self.service.read, A)[0], "LOGO_NOT_CONFIGURED")

    def test_ruta_base_invalida_con_referencia_es_404(self):
        self.repo.orgs[A].update(logo_ruta="_branding/logo.png", ruta_ftp_base="/etc/")

        self.assertEqual(self.code(404, self.service.read, A)[0], "LOGO_NOT_FOUND")
        self.assertEqual(self.ftp.connections, 0)

    def test_archivo_mas_grande_que_el_tope_no_se_devuelve(self):
        self.repo.orgs[A]["logo_ruta"] = "_branding/logo.png"
        self.ftp.dirs.add("/public_html/Fotos/Huerpel/_branding")
        self.ftp.files["/public_html/Fotos/Huerpel/_branding/logo.png"] = b"x" * (bs.LOGO_MAX_BYTES + 1)

        with self.assertLogs("app.services.branding_service", level="ERROR"):
            self.assertEqual(self.code(503, self.service.read, A)[0], "LOGO_UNAVAILABLE")


# --- Rutas HTTP -----------------------------------------------------------------------------------------------------------------------------

def multipart(filename, data, content_type="image/png", name="file"):
    body = (f'--xyz\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n'.encode()
            + data + b"\r\n--xyz--\r\n")

    return [("content-type", "multipart/form-data; boundary=xyz")], body


class LogoCache(BrandingCase):
    """PERF-5: el logo se sirve de memoria; subir o quitar el logo lo invalida."""

    def reads(self):
        calls = {"get": 0}
        real = self.repo.get

        def counting(organization_id):
            calls["get"] += 1
            return real(organization_id)

        self.repo.get = counting
        return calls

    def test_la_segunda_lectura_no_consulta_bigquery_ni_ftps(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        calls = self.reads()
        first = self.service.read(A)
        connections = self.ftp.connections
        second = self.service.read(A)

        self.assertEqual(calls["get"], 1)
        self.assertEqual(self.ftp.connections, connections)
        self.assertEqual((second.data, second.etag), (first.data, first.etag))

    def test_subir_otro_logo_invalida_la_copia(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.assertEqual(self.service.read(A).data, PNG)

        self.service.save(ADMIN_A, A, JPG, ".jpg")
        logo = self.service.read(A)

        self.assertEqual((logo.data, logo.content_type), (JPG, "image/jpeg"))

    def test_reemplazar_con_la_misma_extension_invalida_la_copia(self):
        other = image_bytes("PNG", color=(0, 128, 255))
        self.service.save(ADMIN_A, A, PNG, ".png")
        before = self.service.read(A).etag

        self.service.save(ADMIN_A, A, other, ".png")

        self.assertNotEqual(self.service.read(A).etag, before)

    def test_quitar_el_logo_invalida_la_copia(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.service.read(A)
        self.service.remove(ADMIN_A, A)

        self.assertEqual(self.code(404, self.service.read, A)[0], "LOGO_NOT_CONFIGURED")

    def test_sin_logo_el_404_tambien_se_recuerda_hasta_que_se_sube_uno(self):
        calls = self.reads()
        self.code(404, self.service.read, A)
        self.code(404, self.service.read, A)

        self.assertEqual(calls["get"], 1)

        self.service.save(ADMIN_A, A, PNG, ".png")

        self.assertEqual(self.service.read(A).data, PNG)

    def test_si_falla_guardar_la_referencia_igual_se_invalida(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.service.read(A)
        self.repo.fail_set = True

        with self.assertLogs("app.services.branding_service", level="ERROR"):
            self.code(500, self.service.save, ADMIN_A, A, image_bytes("PNG", color=(0, 128, 255)), ".png")

        self.assertFalse(self.service._logos.get(A)[0])

    def test_un_fallo_del_ftps_no_se_recuerda(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.service._logos.clear()

        with mock.patch.object(self.service.storage, "read_logo", side_effect=OSError("ftps caido")):
            with self.assertLogs("app.services.branding_service", level="ERROR"):
                self.code(503, self.service.read, A)

        self.assertEqual(self.service.read(A).data, PNG)

    def test_cada_organizacion_tiene_su_copia(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.service.read(A)

        self.assertEqual(self.code(404, self.service.read, B)[0], "LOGO_NOT_CONFIGURED")


class Routes(BrandingCase):
    def setUp(self):
        super().setUp()
        self.actor = SUPER
        app.dependency_overrides[get_current_user] = lambda: self.actor
        rl.rate_limiter.reset()

        patcher = mock.patch.object(organizations_routes, "branding_service", self.service)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(app.dependency_overrides.clear)
        self.addCleanup(rl.rate_limiter.reset)

    def call(self, method, path, actor, headers=(), body=b""):
        self.actor = actor
        rl.rate_limiter.reset()

        return asyncio.run(arequest(method, path, headers=headers, body=body))

    def put(self, org, actor, filename="logo.png", data=PNG, content_type="image/png"):
        headers, body = multipart(filename, data, content_type)

        return self.call("PUT", f"/organizations/{org}/logo", actor, headers, body)

    # --- lectura ---

    def test_lectura_permitida_a_quien_tiene_acceso_efectivo(self):
        self.service.save(ADMIN_A, A, PNG, ".png")

        for label, actor in (("VIEWER", VIEWER), ("EDITOR", EDITOR), ("ADMIN", ADMIN_A), ("SUPER_ADMIN", SUPER)):
            with self.subTest(label):
                status, headers, body = self.call("GET", f"/organizations/{A}/logo", actor)

                self.assertEqual(status, 200)
                self.assertEqual(headers["content-type"], "image/png")
                self.assertEqual(body, PNG)

    def test_lectura_denegada_sin_acceso_efectivo(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        before = self.ftp.connections

        for label, actor in (("ADMIN otra org", ADMIN_B), ("VIEWER sin catalogos", VIEWER_NO_CATALOG), ("sin rol", NOBODY)):
            with self.subTest(label):
                status, _, body = self.call("GET", f"/organizations/{A}/logo", actor)

                self.assertEqual(status, 403)
                self.assertNotIn(b"public_html", body)
                self.assertNotIn(b"_branding", body)

        self.assertEqual(self.ftp.connections, before)                               # ni siquiera se abrio el FTPS

    def test_organizacion_ajena_403_aunque_la_url_sea_valida(self):
        self.service.save(ADMIN_B, B, PNG, ".png")

        self.assertEqual(self.call("GET", f"/organizations/{B}/logo", VIEWER)[0], 403)
        self.assertEqual(self.call("GET", f"/organizations/{B}/logo", EDITOR)[0], 403)
        self.assertEqual(self.call("GET", f"/organizations/{B}/logo", ADMIN_A)[0], 403)

    def test_sin_logo_404_sin_ruta_fisica(self):
        status, _, body = self.call("GET", f"/organizations/{A}/logo", VIEWER)
        detail = json.loads(body)["detail"]

        self.assertEqual((status, detail["code"]), (404, "LOGO_NOT_CONFIGURED"))
        self.assertNotIn(b"public_html", body)
        self.assertNotIn(b"logo_ruta", body)

    def test_archivo_ausente_404_logo_not_found(self):
        self.repo.orgs[A]["logo_ruta"] = "_branding/logo.png"

        with self.assertLogs("app.services.branding_service", level="WARNING"):
            status, _, body = self.call("GET", f"/organizations/{A}/logo", VIEWER)

        self.assertEqual((status, json.loads(body)["detail"]["code"]), (404, "LOGO_NOT_FOUND"))

    def test_ftps_caido_503_generico(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.ftp.fail["connect"] = OSError("timed out svgs422.serverneubox.com.mx")

        with self.assertLogs("app.services.branding_service", level="ERROR"):
            status, _, body = self.call("GET", f"/organizations/{A}/logo", VIEWER)

        self.assertEqual(status, 503)
        self.assertNotIn(b"serverneubox", body)

    def test_cabeceras_etag_cache_y_nosniff(self):
        self.service.save(ADMIN_A, A, WEBP, ".webp")
        status, headers, _ = self.call("GET", f"/organizations/{A}/logo", VIEWER)

        self.assertEqual((status, headers["content-type"]), (200, "image/webp"))
        self.assertEqual(headers["cache-control"], "private, no-cache")
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertTrue(headers["etag"].startswith('"'))

        # Revalidacion: mismo ETag -> 304 sin cuerpo.
        status, _, body = self.call("GET", f"/organizations/{A}/logo", VIEWER, headers=[("if-none-match", headers["etag"])])
        self.assertEqual((status, body), (304, b""))

    def test_el_etag_cambia_al_reemplazar_el_logo(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        first = self.call("GET", f"/organizations/{A}/logo", VIEWER)[1]["etag"]
        self.service.save(ADMIN_A, A, image_bytes("PNG", (8, 8), (9, 9, 9)), ".png")

        self.assertNotEqual(self.call("GET", f"/organizations/{A}/logo", VIEWER)[1]["etag"], first)

    # --- subida ---

    def test_subida_permitida_solo_a_admin_propio_y_super_admin(self):
        for label, actor in (("ADMIN", ADMIN_A), ("SUPER_ADMIN", SUPER)):
            with self.subTest(label):
                self.repo.orgs[A]["logo_ruta"] = None
                status, _, body = self.put(A, actor)

                self.assertEqual((status, json.loads(body)["status"]), (200, "ok"))
                self.assertEqual(self.repo.orgs[A]["logo_ruta"], "_branding/logo.png")

    def test_subida_denegada_a_viewer_editor_y_admin_ajeno(self):
        for label, actor in (("VIEWER", VIEWER), ("EDITOR", EDITOR), ("ADMIN otra org", ADMIN_B), ("sin rol", NOBODY)):
            with self.subTest(label):
                status, _, _ = self.put(A, actor)

                self.assertEqual(status, 403)

        self.assertIsNone(self.repo.orgs[A]["logo_ruta"])
        self.assertEqual(self.ftp.connections, 0)
        self.assertEqual(self.events and [a for a, _ in self.events if a == AuditAction.ORG_LOGO_CHANGED], [])

    def test_admin_no_puede_cambiar_el_logo_de_otra_organizacion(self):
        self.assertEqual(self.put(B, ADMIN_A)[0], 403)
        self.assertIsNone(self.repo.orgs[B]["logo_ruta"])

    def test_el_alcance_lo_calcula_el_backend_no_el_cliente(self):
        # Aunque el cuerpo diga otra organizacion, solo cuenta la de la URL y los roles del servidor.
        headers, body = multipart("logo.png", PNG)
        body = body.replace(b"--xyz--", b'--xyz\r\nContent-Disposition: form-data; name="organizacion_id"\r\n\r\norgA\r\n--xyz--')
        status, _, _ = self.call("PUT", f"/organizations/{B}/logo", ADMIN_A, headers, body)

        self.assertEqual(status, 403)
        self.assertIsNone(self.repo.orgs[A]["logo_ruta"])

    def test_extension_no_permitida_se_rechaza_sin_tocar_el_ftps(self):
        for filename, content_type in (("logo.svg", "image/svg+xml"), ("logo.gif", "image/gif"), ("logo.php", "application/x-php"),
                                       ("logo.png.php", "image/png"), ("logo", "image/png"), ("", "image/png"), ("logo.exe", "application/octet-stream")):
            with self.subTest(filename=filename):
                status, _, _ = self.put(A, ADMIN_A, filename, PNG, content_type)

                self.assertEqual(status, 400)

        self.assertEqual(self.ftp.connections, 0)
        self.assertIsNone(self.repo.orgs[A]["logo_ruta"])

    def test_svg_no_se_admite_ni_con_extension_png(self):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(1)</script></svg>'

        self.assertEqual(self.put(A, ADMIN_A, "logo.png", svg)[0], 400)
        self.assertEqual(self.put(A, ADMIN_A, "logo.svg", svg, "image/svg+xml")[0], 400)
        self.assertEqual(self.ftp.connections, 0)

    def test_el_tipo_real_manda_no_el_nombre_ni_el_content_type(self):
        for data in (b"texto plano", b"<?php system($_GET['c']); ?>", b"GIF89a\x01\x00\x01\x00", PNG[:30], b""):
            with self.subTest(data=data[:12]):
                self.assertEqual(self.put(A, ADMIN_A, "logo.png", data, "image/png")[0], 400)

        # Un JPEG con extension .png se rechaza (la firma no coincide con la extension).
        self.assertEqual(self.put(A, ADMIN_A, "logo.png", JPG, "image/png")[0], 400)
        self.assertEqual(self.ftp.connections, 0)

    def test_content_type_declarado_distinto_se_rechaza(self):
        self.assertEqual(self.put(A, ADMIN_A, "logo.png", PNG, "text/html")[0], 400)

    def test_demasiado_grande_se_rechaza_con_413_y_mensaje_de_2_mb(self):
        status, _, body = self.put(A, ADMIN_A, "logo.png", PNG + b"\0" * (bs.LOGO_MAX_BYTES + 1))

        self.assertEqual(status, 413)
        self.assertIn("2 MB", json.loads(body)["detail"])

        # Mucho mas grande: lo corta el middleware durante la recepcion.
        status, _, body = self.put(A, ADMIN_A, "logo.png", b"\0" * (bs.LOGO_MAX_REQUEST_SIZE + 1024))
        self.assertEqual(status, 413)
        self.assertIn("2 MB", json.loads(body)["detail"])
        self.assertEqual(self.ftp.connections, 0)

    def test_nombre_de_archivo_inseguro_no_afecta_el_destino(self):
        for filename in ("../../logo.png", "mi/logo.png", "..\\..\\x.png", "/etc/passwd.png", "logo.png\x00.php", "%2e%2e/logo.png", "a b c.PNG"):
            self.repo.orgs[A]["logo_ruta"] = None
            self.ftp.files.clear()

            with self.subTest(filename=filename):
                status, _, _ = self.put(A, ADMIN_A, filename)

                if status == 200:
                    self.assertEqual(self.ftp.logo_files(), ["logo.png"])
                    self.assertEqual(list(self.ftp.files), ["/public_html/Fotos/Huerpel/_branding/logo.png"])
                    self.assertEqual(self.repo.orgs[A]["logo_ruta"], "_branding/logo.png")
                else:
                    self.assertEqual(status, 400)
                    self.assertEqual(self.ftp.files, {})

    def test_jpeg_y_jpg_se_guardan_como_logo_jpg(self):
        for filename in ("a.jpg", "a.jpeg", "A.JPEG"):
            self.ftp.files.clear()

            with self.subTest(filename=filename):
                self.assertEqual(self.put(A, ADMIN_A, filename, JPG, "image/jpeg")[0], 200)
                self.assertEqual(self.ftp.logo_files(), ["logo.jpg"])
                self.assertEqual(self.repo.orgs[A]["logo_ruta"], "_branding/logo.jpg")

    def test_un_png_transparente_se_guarda_y_se_sirve_con_su_transparencia(self):
        out = io.BytesIO()
        source = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
        source.paste((120, 30, 160, 255), (10, 5, 30, 15))
        source.save(out, "PNG")

        self.assertEqual(self.put(A, ADMIN_A, "logo.png", out.getvalue())[0], 200)

        status, headers, body = self.call("GET", f"/organizations/{A}/logo", VIEWER)

        self.assertEqual((status, headers["content-type"]), (200, "image/png"))

        with Image.open(io.BytesIO(body)) as served:
            self.assertEqual(served.mode, "RGBA")
            self.assertEqual(served.getpixel((0, 0))[3], 0)
            self.assertEqual(served.getpixel((20, 10)), (120, 30, 160, 255))           # los colores del archivo no cambian: el blanco es solo visual

    def test_el_nombre_fisico_sale_del_formato_real_recodificado(self):
        # Un WEBP subido como .webp se guarda como logo.webp y se puede leer como image/webp.
        self.assertEqual(self.put(A, ADMIN_A, "x.webp", WEBP, "image/webp")[0], 200)
        self.assertEqual(self.call("GET", f"/organizations/{A}/logo", VIEWER)[1]["content-type"], "image/webp")

    def test_la_imagen_guardada_se_recodifica_sin_metadatos(self):
        exif = Image.Exif()
        exif[0x010E] = "SECRETO-GPS"
        out = io.BytesIO()
        Image.new("RGB", (20, 20), (1, 2, 3)).save(out, "JPEG", exif=exif)

        self.assertEqual(self.put(A, ADMIN_A, "logo.jpg", out.getvalue(), "image/jpeg")[0], 200)
        self.assertNotIn(b"SECRETO-GPS", self.ftp.files["/public_html/Fotos/Huerpel/_branding/logo.jpg"])

    def test_la_respuesta_de_subida_no_incluye_rutas(self):
        status, _, body = self.put(A, ADMIN_A)

        self.assertEqual(status, 200)

        for private in ("public_html", "_branding", "logo_ruta", "Huerpel", "ftp", "logo.png"):
            self.assertNotIn(private, body.decode())

    def test_fallo_del_ftps_al_subir_devuelve_mensaje_generico(self):
        self.ftp.fail["store"] = ftplib.error_perm("550 /public_html/Fotos/Huerpel/_branding/logo.png: cuota")

        with self.assertLogs("app.services.branding_service", level="ERROR"):
            status, _, body = self.put(A, ADMIN_A)

        detail = json.loads(body)["detail"]

        self.assertEqual((status, detail["code"], detail["message"]), (502, "LOGO_SAVE_FAILED", "No fue posible guardar el logo de la organización."))

        # Se busca solo en el detalle (un request_id aleatorio podria contener "550" por azar).
        for private in ("550", "public_html", "Huerpel", "cuota"):
            self.assertNotIn(private, json.dumps(detail, ensure_ascii=False))

    def test_fallo_de_conexion_al_subir_no_expone_el_servidor(self):
        self.ftp.fail["connect"] = OSError("[Errno -2] svgs422.serverneubox.com.mx")

        with self.assertLogs("app.services.branding_service", level="ERROR"):
            status, _, body = self.put(A, ADMIN_A)

        self.assertEqual(status, 502)
        self.assertNotIn(b"serverneubox", body)
        self.assertNotIn(b"Errno", body)

    # --- quitar ---

    def test_quitar_permitido_solo_a_admin_propio_y_super_admin(self):
        for label, actor, expected in (("VIEWER", VIEWER, 403), ("EDITOR", EDITOR, 403), ("ADMIN otra org", ADMIN_B, 403), ("sin rol", NOBODY, 403),
                                       ("ADMIN", ADMIN_A, 200), ("SUPER_ADMIN", SUPER, 200)):
            with self.subTest(label):
                self.service.save(SUPER, A, PNG, ".png")
                status, _, _ = self.call("DELETE", f"/organizations/{A}/logo", actor)

                self.assertEqual(status, expected)
                self.assertEqual(self.repo.orgs[A]["logo_ruta"] is None, expected == 200)

    def test_quitar_deja_la_organizacion_en_404_not_configured(self):
        self.service.save(ADMIN_A, A, PNG, ".png")
        self.assertEqual(self.call("DELETE", f"/organizations/{A}/logo", ADMIN_A)[0], 200)

        status, _, body = self.call("GET", f"/organizations/{A}/logo", VIEWER)

        self.assertEqual((status, json.loads(body)["detail"]["code"]), (404, "LOGO_NOT_CONFIGURED"))

    # --- sin filtraciones ---

    def test_get_organizations_no_expone_logo_ruta_a_viewer_ni_editor(self):
        row = {"organizacion_id": A, "nombre": "Huerpel", "codigo": "H", "activo": True, "proyecto_bigquery": "p", "dataset_catalogos": "d",
               "ruta_ftp_base": BASE_A, "url_publica_base": "https://x", "logo_ruta": "_branding/logo.png"}

        for label, actor in (("VIEWER", VIEWER), ("EDITOR", EDITOR)):
            with self.subTest(label):
                [organization] = serialize_organizations(actor, [dict(row)])

                self.assertNotIn("logo_ruta", organization)
                self.assertNotIn("ruta_ftp_base", organization)
                self.assertNotIn("_branding", json.dumps(organization))

    def test_ni_siquiera_admin_o_super_reciben_logo_ruta(self):
        row = {"organizacion_id": A, "nombre": "Huerpel", "codigo": "H", "activo": True, "ruta_ftp_base": BASE_A, "logo_ruta": "_branding/logo.png"}

        for actor in (ADMIN_A, SUPER):
            [organization] = serialize_organizations(actor, [dict(row)])

            self.assertNotIn("logo_ruta", organization)

    def test_cors_no_se_relaja(self):
        self.assertNotIn("*", settings.cors_origins_list)

        source = (ROOT / "backend" / "app" / "main.py").read_text(encoding="utf-8")

        self.assertIn('allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"]', source)
        self.assertNotIn('allow_origins=["*"]', source)

    def test_las_rutas_del_logo_estan_en_el_manifiesto_de_seguridad(self):
        from test_route_auth import ROUTE_SECURITY

        for method in ("GET", "PUT", "DELETE"):
            self.assertIn((method, "/organizations/{organization_id}/logo"), ROUTE_SECURITY)


class Sources(unittest.TestCase):
    def read(self, relative):
        return (ROOT / "backend" / "app" / relative).read_text(encoding="utf-8")

    def test_no_se_usa_base64_gcs_ni_el_filesystem_local(self):
        for name in ("services/branding_service.py", "services/branding_storage.py"):
            source = self.read(name)

            for forbidden in ("base64", "google.cloud.storage", "gcs_image_storage", "open(", "tempfile", "os.path", "pathlib"):
                self.assertNotIn(forbidden, source, f"{name}: {forbidden}")

    def test_la_validacion_de_imagen_es_la_existente_no_una_copia(self):
        routes = self.read("routes/organizations.py")

        self.assertIn("process_uploaded_image", routes)
        self.assertIn("read_upload_limited", routes)
        self.assertIn("from app.services.image_service import", routes)

    def test_el_limite_del_logo_es_2_mb_y_el_de_las_fotos_no_cambia(self):
        from app.services import image_service

        self.assertEqual(bs.LOGO_MAX_BYTES, 2 * 1024 * 1024)
        self.assertEqual(image_service.MAX_FILE_SIZE, 5 * 1024 * 1024)

    def test_la_auditoria_tiene_las_dos_acciones(self):
        self.assertEqual(AuditAction.ORG_LOGO_CHANGED.value, "ORG_LOGO_CHANGED")
        self.assertEqual(AuditAction.ORG_LOGO_REMOVED.value, "ORG_LOGO_REMOVED")

    def test_el_listado_solo_pregunta_si_hay_logo(self):
        from app.services.branding_service import HAS_LOGO_COLUMN

        self.assertEqual(HAS_LOGO_COLUMN, "IFNULL(logo_ruta, '') != '' AS tiene_logo")
        route = Path(__file__).resolve().parents[1] / "app" / "routes" / "organizations.py"
        self.assertIn("{HAS_LOGO_COLUMN}", route.read_text(encoding="utf-8"))

    def test_solo_el_servicio_de_logo_lee_la_referencia(self):
        # La columna es INTERNAL_ONLY: solo la clasifica visibility.py y solo la usa branding_service.py.
        for path in (ROOT / "backend" / "app").rglob("*.py"):
            if path.name not in ("visibility.py", "branding_service.py"):
                self.assertNotIn("logo_ruta", path.read_text(encoding="utf-8"), path.name)

    def test_no_se_toca_la_cuenta_ftp_a05(self):
        source = self.read("services/branding_storage.py")

        # No lee la configuracion de la jaula ni rota secretos: solo usa la API publica de ftp_service (connect, remote_path si existe).
        for forbidden in ("settings.ftp_chroot", "rotate_ftp", "settings.ftp_password", "settings.ftp_user", "settings.ftp_host"):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
