"""Usuarios y perfil: identidad unica, rol global, puestos, fotografia privada, proveedores y cambio de correo (todo en memoria; sin FTPS, Firebase ni BigQuery reales)."""

import base64
import io
import json
import sys
import unittest
from datetime import timedelta
from ftplib import error_perm
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from google.api_core.exceptions import NotFound
from PIL import Image

from app.config import Settings, settings
from app.services import audit_service as audit_mod
from app.services import user_profile as profile_mod
from app.services.access_service import AccessService
from app.services.auth_service import auth_service
from app.utils.cache import user_cache
from app.services.email_login import UsernameLogin
from app.services.identity_gateway import IdentityGateway, validate_password
from app.services.email_domains import email_domain_service
from app.services.job_titles import JobTitleService
from app.services.private_photo_storage import PrivatePhotoStorage, UnsafePhotoReference, new_reference, organization_segment, parts_of
from app.services.user_profile import UserProfileService, process_photo, utc_now, validate_name, validate_phone, validate_username
from app.utils.rate_limit import SlidingWindowLimiter
from test_access_admin import A as ORG_A, ADMIN_A, B as ORG_B, SUPER, MemoryRepo


CLAVE = "".join(("muestra", "-", "1234"))                    # valor sintetico, solo para estas pruebas


def data_url(fmt="PNG", size=(600, 300), kind="png", exif=False):
    image = Image.new("RGB", size, "red")
    out = io.BytesIO()
    meta = Image.Exif()

    if exif:
        meta[0x010E] = "ubicacion secreta"

    image.save(out, format=fmt, exif=meta)

    return f"data:image/{kind};base64," + base64.b64encode(out.getvalue()).decode()


class FakeRepo:
    def __init__(self, missing=False):
        self.rows, self.names_updated, self.emails_updated, self.missing = {}, [], [], missing
        self.organizations = {"u1": [{"organizacion_id": "o1", "nombre": "Uno SA", "ruta_ftp_base": "/public_html/Fotos/Granauto/APV/"},
                                     {"organizacion_id": "o2", "nombre": "Dos SA", "ruta_ftp_base": "/public_html/Fotos/Mena/APV/"}]}

    def _check(self):
        if self.missing:
            raise NotFound("usuario_perfil")

    def get(self, usuario_id, columns=None):
        self._check()

        return dict(self.rows.get(usuario_id, {}))

    def summaries(self, ids):
        self._check()

        return {i: dict(self.rows[i]) for i in ids if i in self.rows}

    def upsert(self, usuario_id, values):
        self._check()
        self.rows.setdefault(usuario_id, {}).update(values)

    def username_owner(self, name):
        self._check()

        return next((i for i, row in self.rows.items() if row.get("nombre_usuario") == name), None)

    def claim_username(self, usuario_id, name):
        if self.username_owner(name) not in (None, usuario_id):
            return False

        self.upsert(usuario_id, {"nombre_usuario": name})

        return True

    def pending_email_change(self, uid, email):
        found = [{"usuario_id": i, "cambio_correo_expira": r.get("cambio_correo_expira")} for i, r in self.rows.items()
                 if r.get("cambio_correo_uid") == uid and r.get("cambio_correo_nuevo") == email]

        return found[0] if len(found) == 1 else None

    def expired_previous(self, now):
        return [{"usuario_id": i, "foto_anterior": r["foto_anterior"]} for i, r in self.rows.items()
                if r.get("foto_anterior") and r["foto_anterior_expira"] < now]

    def user_organizations(self, usuario_id):
        return self.organizations.get(usuario_id, [])

    def update_user_name(self, usuario_id, nombre):
        self.names_updated.append((usuario_id, nombre))

    def update_user_email(self, usuario_id, email):
        self.emails_updated.append((usuario_id, email))


class FakeStorage:
    def __init__(self):
        self.files, self.fail = {}, set()

    def upload(self, reference, content):
        if "upload" in self.fail:
            raise OSError("ftp caido")

        self.files[reference] = content

    def read(self, reference):
        return self.files.get(reference)

    def delete(self, reference):
        if "delete" in self.fail:
            raise OSError("ftp caido")

        self.files.pop(reference, None)

        return True


class FakeTitles:
    def names(self):
        return {"p1": "Gerente"}

    def name_of(self, puesto_id):
        return self.names().get(puesto_id)

    def require_active(self, puesto_id):
        if puesto_id != "p1":
            raise HTTPException(status_code=400, detail="El puesto no existe o está inactivo.")

        return puesto_id


def service(missing=False):
    return UserProfileService(FakeRepo(missing), FakeStorage(), FakeTitles())


def person(**extra):
    return {"usuario_id": "u1", "email": "uno@grupogranauto.mx", "nombre": "Uno", "is_super_admin": False,
            "roles": [{"organizacion_id": "o1", "rol": "ADMIN"}], "catalog_grants": [], **extra}


class Audited(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(audit_mod.audit_service, "event")
        self.events = patcher.start()
        self.addCleanup(patcher.stop)

        # Dominios de organizaciones: ninguno activo. Sin esto, los dominios que no estan en la lista global consultaban BigQuery y las pruebas que lo
        # necesitan solo pasaban si otro modulo habia dejado un doble instalado (dependencia del orden de ejecucion).
        patcher = mock.patch.object(email_domain_service.repo, "is_active_domain", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def patch_settings(self, **values):
        for name, value in values.items():
            patcher = mock.patch.object(settings, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def assert_status(self, status, function, *args, **kwargs):
        with self.assertRaises(HTTPException) as caught:
            function(*args, **kwargs)

        self.assertEqual(caught.exception.status_code, status, caught.exception.detail)

        return caught.exception.detail


class Validation(Audited):
    def test_nombre_telefono_y_nombre_de_usuario(self):
        self.assertEqual(validate_name("  Ana   Ruiz "), "Ana Ruiz")
        self.assertEqual(validate_phone("+52 (662) 123-4567"), "+52 (662) 123-4567")
        self.assertEqual(validate_username(" Ana.Ruiz-2 "), "ana.ruiz-2")
        self.assertIsNone(validate_username(""))

        for function, bad in ((validate_phone, "123"), (validate_name, "a" * 121), (validate_username, "ana@x.mx"), (validate_username, "ab"),
                              (validate_username, "con espacio"), (validate_username, ".punto")):
            with self.subTest(bad), self.assertRaises(HTTPException):
                function(bad)

    def test_foto_png_cuadrada_sin_metadatos_y_de_hasta_512(self):
        image = Image.open(io.BytesIO(process_photo(data_url(size=(900, 700), exif=True))))

        self.assertEqual((image.format, image.size, dict(image.getexif())), ("PNG", (512, 512), {}))
        self.assertEqual(Image.open(io.BytesIO(process_photo(data_url(size=(40, 20))))).size, (20, 20))

    def test_foto_rechaza_jpg_falsos_png_y_mas_de_1024_kb(self):
        big = "data:image/png;base64," + base64.b64encode(b"x" * (1024 * 1024 + 1)).decode()
        jpeg_as_png = "data:image/png;base64," + data_url("JPEG", kind="jpeg").split(",", 1)[1]

        for bad in (data_url("JPEG", kind="jpeg"), jpeg_as_png, "data:image/png;base64,bm8gZXM=", "data:image/png;base64,@@@", big, "https://x/y.png"):
            with self.subTest(bad[:40]), self.assertRaises(HTTPException):
                process_photo(bad)

    def test_contrasena(self):
        self.assertEqual(validate_password("abcdefg1"), "abcdefg1")

        for bad in ("abc1", "abcdefgh", "12345678", "a1" * 70):
            with self.subTest(bad[:12]), self.assertRaises(HTTPException):
                validate_password(bad)


class Availability(unittest.TestCase):
    """La disponibilidad del almacenamiento de perfiles se consulta a lo mas una vez por minuto, con y sin la tabla."""

    class Clock:
        now = 1000.0

        def __call__(self):
            return self.now

    def setUp(self):
        self.clock = self.Clock()
        patcher = mock.patch.object(profile_mod.time, "monotonic", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def counted(self, missing):
        svc = service(missing)
        calls = []
        original = svc.repo.get
        svc.repo.get = lambda *args, **kwargs: (calls.append(1), original(*args, **kwargs))[1]

        return svc, calls

    def test_con_la_tabla_disponible_se_consulta_una_vez_por_minuto(self):
        svc, calls = self.counted(missing=False)

        self.assertTrue(all(svc.available() for _ in range(20)))
        self.assertEqual(len(calls), 1)

        self.clock.now += UserProfileService.AVAILABILITY_TTL_SECONDS + 1

        self.assertTrue(svc.available())
        self.assertEqual(len(calls), 2)

    def test_sin_la_tabla_no_se_consulta_en_cada_interaccion_y_se_recupera_al_migrar(self):
        svc, calls = self.counted(missing=True)

        self.assertFalse(any(svc.available() for _ in range(20)))
        self.assertEqual(len(calls), 1)

        # Se migra la tabla: tras el minuto la funcion vuelve sola, sin reiniciar.
        svc.repo.missing = False
        self.clock.now += UserProfileService.AVAILABILITY_TTL_SECONDS + 1

        self.assertTrue(svc.available())

    def test_un_error_inesperado_no_se_toma_por_tabla_ausente(self):
        svc = service()
        svc.repo.get = mock.Mock(side_effect=RuntimeError("fallo real"))

        with self.assertRaises(RuntimeError):
            svc.available()


class Storage(unittest.TestCase):
    class Ftp:
        def __init__(self, home="/home/cuenta"):
            self.home, self.made, self.files = home, [], {}

        def pwd(self):
            return self.home

        def mkd(self, path):
            self.made.append(path)

        def storbinary(self, command, stream):
            self.files[command[5:]] = stream.read()

        def retrbinary(self, command, write):
            if command[5:] not in self.files:
                raise error_perm("550")

            write(self.files[command[5:]])

        def delete(self, path):
            if self.files.pop(path, None) is None:
                raise error_perm("550")

        def quit(self):
            pass

    def storage(self, ftp):
        return PrivatePhotoStorage(mock.Mock(connect=lambda: ftp))

    def test_la_carpeta_sale_de_la_ruta_de_la_organizacion(self):
        self.assertEqual(organization_segment("/public_html/Fotos/Granauto/APV/"), "Granauto")

        for bad in (None, "", "/public_html/Fotos/", "/otra/Fotos/Granauto/", "/public_html/Fotos/../x/"):
            with self.subTest(bad):
                self.assertIsNone(organization_segment(bad))

    def test_todo_queda_fuera_de_public_html(self):
        ftp = self.Ftp()
        storage = self.storage(ftp)
        reference = new_reference("Granauto", "u1")
        storage.upload(reference, b"png")

        self.assertEqual(list(ftp.files), [f"/home/cuenta/FotosPrivadas/{reference}"])
        self.assertTrue(all("public_html" not in path for path in ftp.made + list(ftp.files)))
        self.assertEqual(storage.read(reference), b"png")
        self.assertTrue(storage.delete(reference))
        self.assertIsNone(storage.read(reference))
        self.assertTrue(storage.delete(reference))                                 # ya no estaba

    def test_sesion_dentro_de_public_html_o_referencia_manipulada_no_escriben(self):
        ftp = self.Ftp("/home/cuenta/public_html/Fotos")

        with self.assertRaises(UnsafePhotoReference):
            self.storage(ftp).upload(new_reference("Granauto", "u1"), b"png")

        self.assertEqual((ftp.made, ftp.files), ([], {}))

        for bad in ("../x.png", "Granauto/Usuarios/../" + "a" * 32 + ".png", "Granauto/Usuarios/u1/x.php", "/Granauto/Usuarios/u1/" + "a" * 32 + ".png"):
            with self.subTest(bad), self.assertRaises(UnsafePhotoReference):
                parts_of(bad)


class Photos(Audited):
    def setUp(self):
        super().setUp()
        self.service = service()
        self.repo, self.files = self.service.repo, self.service.storage.files

    def upload(self):
        self.service.set_photo(person(), "u1", data_url())

        return self.repo.rows["u1"]["foto"]

    def test_sin_organizacion_y_ruta_invalida_tienen_avisos_distintos(self):
        for organizations, text in (([], "organización asignada para"),
                                    ([{"organizacion_id": "o1", "nombre": "Demo", "ruta_ftp_base": "DemoDev"}], "ruta de imágenes válida")):
            self.service.repo.organizations["u1"] = organizations
            with self.assertRaises(HTTPException) as error:
                self.service.set_photo(person(), "u1", data_url())
            self.assertEqual(error.exception.status_code, 409)
            self.assertIn(text, error.exception.detail)

    def test_un_super_admin_sin_organizaciones_guarda_en_la_carpeta_fija(self):
        self.repo.organizations = {}

        with mock.patch.object(settings, "super_admin_emails", "uno@grupogranauto.mx"):
            self.service.set_photo(person(), "u1", data_url())
            self.assertTrue(self.repo.rows["u1"]["foto"].startswith("Granauto/Usuarios/u1/"))
            self.service.set_photo(person(usuario_id="otra"), "u2", data_url(), email="Uno@grupogranauto.mx")
            self.assertTrue(self.repo.rows["u2"]["foto"].startswith("Granauto/Usuarios/u2/"))

            # La excepcion es de la persona de la foto, no de quien la sube.
            with self.assertRaises(HTTPException) as error:
                self.service.set_photo(person(), "u3", data_url(), email="otra@grupogranauto.mx")

            self.assertEqual(error.exception.status_code, 409)

    def test_se_guarda_en_la_primera_organizacion_y_solo_quedan_actual_y_anterior(self):
        first, second, third = self.upload(), self.upload(), self.upload()

        self.assertTrue(first.startswith("Granauto/Usuarios/u1/"))
        self.assertEqual(sorted(self.files), sorted([second, third]))
        self.assertEqual((self.repo.rows["u1"]["foto"], self.repo.rows["u1"]["foto_anterior"]), (third, second))

    def test_restaurar_dentro_de_72_horas_y_no_despues(self):
        first, second = self.upload(), self.upload()
        self.service.restore_photo(person(), "u1")
        self.assertEqual((self.repo.rows["u1"]["foto"], self.repo.rows["u1"]["foto_anterior"]), (first, second))

        later = utc_now() + timedelta(hours=73)

        with mock.patch.object(profile_mod, "utc_now", lambda: later):
            self.assert_status(404, self.service.restore_photo, person(), "u1")
            self.assertEqual(self.service.purge_expired(False), {"vencidas": 1, "eliminadas": 0})
            self.assertEqual(self.service.purge_expired(True), {"vencidas": 1, "eliminadas": 1})

        self.assertEqual(list(self.files), [first])
        self.assertIsNone(self.repo.rows["u1"]["foto_anterior"])

    def test_quitar_permite_restaurar(self):
        first = self.upload()
        self.service.remove_photo(person(), "u1")
        self.assertEqual((self.repo.rows["u1"]["foto"], self.repo.rows["u1"]["foto_anterior"]), (None, first))
        self.service.restore_photo(person(), "u1")
        self.assertEqual((self.repo.rows["u1"]["foto"], self.repo.rows["u1"]["foto_anterior"]), (first, None))

    def test_sin_organizacion_tabla_o_ftps_no_queda_nada_a_medias(self):
        self.repo.organizations = {}
        self.assert_status(409, self.service.set_photo, person(), "u1", data_url())

        self.service = service()
        self.service.storage.fail.add("upload")
        self.assert_status(503, self.service.set_photo, person(), "u1", data_url())
        self.assertEqual(self.service.repo.rows, {})

        missing = service(missing=True)
        self.assert_status(503, missing.set_photo, person(), "u1", data_url())
        self.assertEqual(missing.storage.files, {})

    def test_si_fallan_los_metadatos_se_borra_el_archivo_recien_subido(self):
        self.repo.upsert = mock.Mock(side_effect=RuntimeError("bq"))

        with self.assertRaises(RuntimeError):
            self.upload()

        self.assertEqual(self.files, {})

    def test_si_no_se_puede_purgar_se_conserva_la_referencia_para_reintentar(self):
        self.upload(), self.upload()
        self.service.storage.fail.add("delete")
        later = utc_now() + timedelta(hours=73)

        with mock.patch.object(profile_mod, "utc_now", lambda: later):
            self.assertEqual(self.service.purge_expired(True), {"vencidas": 1, "eliminadas": 0})

        self.assertIsNotNone(self.repo.rows["u1"]["foto_anterior"])

    def test_la_ruta_solo_entrega_la_propia_con_cache_privada(self):
        from app.routes import me as me_mod

        reference = self.upload()
        me_mod._PHOTOS.clear()

        with mock.patch.object(me_mod, "user_profile_service", self.service):
            response = me_mod.get_photo(person(), None)
            self.assertEqual((response.media_type, response.body), ("image/png", self.files[reference]))
            self.assertEqual((response.headers["cache-control"], response.headers["vary"]), ("private, no-cache", "Authorization"))
            self.assertEqual(me_mod.get_photo(person(), response.headers["etag"]).status_code, 304)
            self.assert_status(404, me_mod.get_photo, person(usuario_id="otra"), response.headers["etag"])


class OwnProfile(Audited):
    def setUp(self):
        super().setUp()
        self.service = service()

    def test_perfil_de_solo_lectura_sin_rol(self):
        self.service.repo.rows["u1"] = {"nombre_usuario": "uno", "puesto_id": "p1"}
        profile = self.service.get(person())

        self.assertEqual((profile["nombre_usuario"], profile["puesto"], profile["organizaciones"]), ("uno", "Gerente", ["Uno SA", "Dos SA"]))
        self.assertNotRegex(json.dumps(profile), r'"rol|ADMIN|Fotos')

    def test_el_telefono_exige_verificacion_y_se_puede_borrar(self):
        self.assert_status(403, self.service.update, person(), telefono="662 123 4567")
        self.assert_status(403, self.service.update, person(), telefono="662 123 4567", verified_phone="+526620000000")
        self.assertNotIn("u1", self.service.repo.rows)

        self.service.update(person(), telefono="+52 662 123 4567", verified_phone="+526621234567")
        self.assertEqual(self.service.repo.rows["u1"]["telefono"], "+52 662 123 4567")
        self.service.update(person(), telefono="+52 662 123 4567")                  # sin cambio no pide verificar otra vez
        self.service.update(person(), telefono="")
        self.assertIsNone(self.service.repo.rows["u1"]["telefono"])

    def test_la_ultima_organizacion_sin_acceso_vigente_se_ignora(self):
        self.service.repo.rows["u1"] = {"ultima_organizacion_id": "ajena"}

        self.assertIsNone(self.service.get(person())["ultima_organizacion_id"])


class EmailChange(Audited):
    def setUp(self):
        super().setUp()
        self.service = service()
        self.patch_settings(profile_email_change_enabled=True)

    def request(self, email="nuevo@grupogranauto.mx", taken=False, user=None):
        return self.service.request_email_change(user or person(), lambda: "uid-1", email, taken=lambda _: taken)

    def test_con_una_eliminacion_pendiente_el_correo_no_cambia(self):
        self.request()
        self.service.repo.rows["u1"]["borrado_solicitado_por"] = "sa"
        self.assertFalse(self.service.apply_email_change("uid-1", "nuevo@grupogranauto.mx"))
        self.assertEqual(self.service.repo.emails_updated, [])
        self.assertEqual(self.service.repo.rows["u1"]["cambio_correo_uid"], "uid-1")

    def test_solo_se_aplica_con_el_mismo_uid_una_vez_y_dentro_del_plazo(self):
        self.request()

        self.assertFalse(self.service.apply_email_change("otro-uid", "nuevo@grupogranauto.mx"))
        self.assertTrue(self.service.apply_email_change("uid-1", "nuevo@grupogranauto.mx"))
        self.assertEqual(self.service.repo.emails_updated, [("u1", "nuevo@grupogranauto.mx")])
        self.assertFalse(self.service.apply_email_change("uid-1", "nuevo@grupogranauto.mx"))

        self.request()
        later = utc_now() + timedelta(hours=25)

        with mock.patch.object(profile_mod, "utc_now", lambda: later):
            self.assertFalse(self.service.apply_email_change("uid-1", "nuevo@grupogranauto.mx"))

    def test_rechaza_dominio_ajeno_correo_en_uso_super_admin_y_funcion_apagada(self):
        self.assert_status(400, self.request, "nuevo@gmail.com")
        self.assert_status(400, self.request, taken=True)
        self.assert_status(403, self.request, user=person(is_super_admin=True))
        self.patch_settings(profile_email_change_enabled=False)
        self.assert_status(404, self.request)
        self.assertFalse(self.service.apply_email_change("uid-1", "nuevo@grupogranauto.mx"))

    def test_al_aplicar_el_cambio_se_olvida_la_sesion_del_correo_anterior(self):
        self.request()
        user_cache.set("token-anterior", {"email": "anterior"})

        self.assertFalse(self.service.apply_email_change("otro-uid", "nuevo@grupogranauto.mx"))
        self.assertTrue(user_cache.get("token-anterior")[0])        # un correo sin cambio pedido no vacia nada

        self.assertTrue(self.service.apply_email_change("uid-1", "nuevo@grupogranauto.mx"))
        self.assertFalse(user_cache.get("token-anterior")[0])


class Providers(Audited):
    CLAIMS = {"email": "uno@grupogranauto.mx", "email_verified": True}

    def identity(self, provider, **extra):
        return auth_service.validate_identity({**self.CLAIMS, "firebase": {"sign_in_provider": provider}, **extra})

    def test_por_omision_solo_google(self):
        self.assertEqual(self.identity("google.com"), "uno@grupogranauto.mx")

        for provider in ("password", "microsoft.com", "phone", "anonymous", "custom"):
            with self.subTest(provider), self.assertRaises(HTTPException):
                self.identity(provider)

    def test_habilitados_siguen_exigiendo_correo_verificado_y_dominio(self):
        self.patch_settings(auth_sign_in_providers="google.com,password,phone,microsoft.com")
        self.assertEqual(self.identity("password"), "uno@grupogranauto.mx")

        for extra in ({"email_verified": False}, {"email": None}, {"email": "x@gmail.com"}):
            with self.subTest(extra), self.assertRaises(HTTPException):
                self.identity("password", **extra)

    def test_configuracion_invalida_no_arranca(self):
        for bad in ("", "google.com,facebook.com"):
            with self.subTest(bad), self.assertRaises(Exception):
                Settings(auth_sign_in_providers=bad)

        for bad in ("public_html", "a/b", "..", ""):
            with self.subTest(bad), self.assertRaises(Exception):
                Settings(ftp_private_photos_dir=bad)


class Identities(Audited):
    def setUp(self):
        super().setUp()
        self.patch_settings(auth_sign_in_providers="google.com,password", firebase_web_api_key="clave-publica")

    def gateway(self, status=200, body=None):
        session = mock.Mock()
        session.post.return_value = mock.Mock(status_code=status, json=lambda: body or {})

        return IdentityGateway(session, token_provider=lambda: "t"), session

    def test_el_alta_de_contrasena_nunca_marca_verificado_ni_cambia_cuentas_existentes(self):
        gateway, session = self.gateway()
        gateway.create_account("ana@grupogranauto.mx", CLAVE)
        self.assertIs(session.post.call_args.kwargs["json"]["emailVerified"], False)
        self.assertTrue(session.post.call_args.args[0].endswith("/accounts"))       # nunca accounts:update

        gateway, _ = self.gateway(400, {"error": {"message": "EMAIL_EXISTS"}})
        self.assert_status(409, gateway.create_account, "ana@grupogranauto.mx", CLAVE)

    def test_inicio_por_nombre_de_usuario_sin_revelar_cuentas(self):
        profiles = service()
        profiles.repo.rows["u1"] = {"nombre_usuario": "ana"}
        users = mock.Mock()
        users.get_user.return_value = {"email": "ana@grupogranauto.mx", "activo": True}
        identities = mock.Mock()
        identities.verify_password.side_effect = lambda email, password: password == "buena1234"
        login = UsernameLogin(profiles, identities, users, SlidingWindowLimiter())

        self.assertEqual(login.resolve("Ana", "buena1234", "1.1.1.1"), "ana@grupogranauto.mx")
        wrong = self.assert_status(401, login.resolve, "ana", "mala", "2.2.2.2")
        self.assertEqual(self.assert_status(401, login.resolve, "nadie", "buena1234", "2.2.2.2"), wrong)

        users.get_user.return_value = {"email": "ana@grupogranauto.mx", "activo": False}
        self.assert_status(401, login.resolve, "ana", "buena1234", "3.3.3.3")

        statuses = []

        for _ in range(10):
            try:
                login.resolve("otro", "x", "4.4.4.4")
            except HTTPException as error:
                statuses.append(error.status_code)

        self.assertEqual(statuses[-1], 429)

    def test_sin_proveedor_responde_404(self):
        self.patch_settings(auth_sign_in_providers="google.com")
        self.assert_status(404, IdentityGateway.require_password_enabled)


class JobTitles(Audited):
    class Repo:
        def __init__(self):
            self.rows = {}

        def list(self):
            return [dict(row) for row in self.rows.values()]

        def save(self, puesto_id, nombre, activo, actor):
            self.rows[puesto_id] = {"puesto_id": puesto_id, "nombre": nombre, "activo": activo}

    def test_alta_renombre_baja_sin_duplicados(self):
        titles = JobTitleService(self.Repo())
        puesto_id = titles.create(ADMIN_A, "  Gerente  ")["data"][0]["puesto_id"]

        self.assert_status(409, titles.create, ADMIN_A, "gerente")
        self.assert_status(400, titles.create, ADMIN_A, "   ")
        titles.update(ADMIN_A, puesto_id, "Gerencia", False)
        self.assert_status(400, titles.require_active, puesto_id)
        self.assert_status(404, titles.update, ADMIN_A, "no-existe", "X", True)


class Registration(Audited):
    def setUp(self):
        super().setUp()
        self.repo = MemoryRepo()
        self.profiles = service()
        self.profiles.repo.organizations = {}
        self.identities = mock.Mock()
        self.service = AccessService(self.repo, self.profiles, FakeTitles(), self.identities)

        def create_pending(email):
            user = self.repo.find_user_by_email(email)

            if user:
                return {**user, "created": False}

            self.repo.users["u-nueva"] = {"usuario_id": "u-nueva", "email": email, "nombre": email, "activo": True}
            self.profiles.repo.organizations["u-nueva"] = [{"organizacion_id": ORG_A, "nombre": "A", "ruta_ftp_base": "/public_html/Fotos/Granauto/APV/"}]

            return {**self.repo.users["u-nueva"], "created": True}

        patcher = mock.patch.object(auth_service, "create_pending_user", create_pending)
        patcher.start()
        self.addCleanup(patcher.stop)

    def catalog(self, org):
        return self.repo.list_catalogs([org])[0]["catalogo_id"]

    def full(self, **extra):
        return {"nombre": "Nueva", "nombre_usuario": "nueva", "puesto_id": "p1", "foto": data_url(), "password": CLAVE,
                "accesos": [{"organizacion_id": ORG_A, "rol": "ADMIN"}], **extra}

    def test_son_obligatorios_nombre_usuario_puesto_contrasena_y_acceso_pero_no_telefono_ni_foto(self):
        self.patch_settings(auth_sign_in_providers="google.com,password", firebase_web_api_key="clave-publica")

        for field in ("nombre", "nombre_usuario", "puesto_id", "password", "accesos"):
            with self.subTest(field), self.assertRaises(HTTPException) as caught:
                self.service.create_full_user(SUPER, "nueva@grupogranauto.mx", **self.full(**{field: None}))

            self.assertEqual(caught.exception.detail["code"], "FIELDS_REQUIRED")

        self.assertNotIn("u-nueva", self.repo.users)

    def test_la_fotografia_es_opcional_en_el_alta(self):
        result = self.service.create_full_user(SUPER, "nueva@grupogranauto.mx", **self.full(foto=None))

        self.assertEqual((result["created"], result["avisos"]), (True, []))
        self.assertIsNone(self.profiles.repo.rows["u-nueva"].get("foto"))
        self.assertEqual(self.profiles.storage.files, {})

    def test_alta_completa(self):
        result = self.service.create_full_user(
            ADMIN_A, "nueva@grupogranauto.mx", nombre="Nueva", nombre_usuario="nueva", puesto_id="p1", foto=data_url(), password=CLAVE,
            accesos=[{"organizacion_id": ORG_A, "rol": "ADMIN"}])

        row = self.profiles.repo.rows["u-nueva"]
        self.assertEqual((result["created"], result["avisos"], row["nombre_usuario"], row["puesto_id"]), (True, [], "nueva", "p1"))
        self.assertTrue(row["foto"].startswith("Granauto/Usuarios/u-nueva/"))
        self.identities.create_account.assert_called_once_with("nueva@grupogranauto.mx", CLAVE)

    def test_nada_se_escribe_si_algo_no_es_valido(self):
        self.profiles.repo.rows["otra"] = {"nombre_usuario": "ocupado"}

        for extra in ({"nombre_usuario": "ocupado"}, {"puesto_id": "p9"}, {"foto": data_url("JPEG", kind="jpeg")}, {"password": "corta"},
                      {"accesos": [{"organizacion_id": ORG_B, "rol": "ADMIN"}]}):
            with self.subTest(list(extra)), self.assertRaises(HTTPException) as caught:
                self.service.create_full_user(ADMIN_A, "nueva@grupogranauto.mx", **self.full(**extra))

            self.assertNotIn("FIELDS_REQUIRED", str(caught.exception.detail))

        self.assertNotIn("u-nueva", self.repo.users)

    def test_un_solo_rol_por_persona(self):
        self.assert_status(400, self.service.create_full_user, SUPER, "nueva@grupogranauto.mx", **self.full(
                           accesos=[{"organizacion_id": ORG_A, "rol": "ADMIN"}, {"organizacion_id": ORG_B, "rol": "VIEWER", "catalogo_ids": ["x"]}]))
        self.assertNotIn("u-nueva", self.repo.users)

        self.service.create_full_user(SUPER, "nueva@grupogranauto.mx", **self.full())
        self.assert_status(409, self.service.grant_organization, SUPER, usuario_id="u-nueva", organizacion_id=ORG_B, rol="VIEWER",
                           catalogo_ids=[self.catalog(ORG_B)])

    def shared_admin(self):
        self.service.create_full_user(SUPER, "nueva@grupogranauto.mx", **self.full())
        self.service.grant_organization(SUPER, usuario_id="u-nueva", organizacion_id=ORG_B, rol="ADMIN")

        return self.repo.uo_for("u-nueva", ORG_A)[0]["usuario_organizacion_id"]

    def roles(self):
        return {self.repo.uo_for("u-nueva", org)[0]["rol"] for org in (ORG_A, ORG_B)}

    def test_el_cambio_de_rol_aplica_a_todas_y_exige_administrarlas_todas(self):
        assignment = self.shared_admin()

        self.assert_status(403, self.service.change_role, ADMIN_A, assignment, "VIEWER", [self.catalog(ORG_A)], True)
        self.assertEqual(self.roles(), {"ADMIN"})
        # Falta elegir catalogos de la otra organizacion: nada cambia.
        self.assert_status(400, self.service.change_role, SUPER, assignment, "VIEWER", [self.catalog(ORG_A)], True)
        self.assertEqual(self.roles(), {"ADMIN"})

        result = self.service.change_role(SUPER, assignment, "VIEWER", [self.catalog(ORG_A)], True,
                                          catalogos_por_organizacion={ORG_B: [self.catalog(ORG_B)]})
        self.assertEqual((result["organizaciones"], self.roles()), (2, {"VIEWER"}))
        changes = [c for c in self.events.call_args_list if c.args[1] is audit_mod.AuditAction.ORG_ROLE_CHANGED]
        self.assertEqual({c.kwargs["organization_id"] for c in changes}, {ORG_A, ORG_B})
        self.assertTrue(all(c.kwargs["metadata"]["alcance"] == "todas_las_organizaciones" for c in changes))

    def test_los_datos_globales_los_cambia_quien_comparte_alguna_organizacion(self):
        self.shared_admin()

        self.assertEqual(self.service.update_user(ADMIN_A, "u-nueva", nombre_usuario="desde-a")["changed"], ["nombre_usuario"])
        for field in ("nombre", "nombre_usuario"):
            self.assert_status(400, self.service.update_user, SUPER, "u-nueva", **{field: ""})
        self.service.update_user(SUPER, "u-nueva", nombre_usuario="Otra", puesto_id="p1")
        self.assertEqual((self.profiles.repo.rows["u-nueva"]["nombre_usuario"], self.profiles.repo.rows["u-nueva"]["puesto_id"]), ("otra", "p1"))
        self.profiles.repo.rows["x"] = {"nombre_usuario": "tomado"}
        self.assert_status(409, self.service.update_user, SUPER, "u-nueva", nombre_usuario="tomado")

    def test_un_correo_existente_no_se_toca(self):
        self.service.create_full_user(SUPER, "nueva@grupogranauto.mx", **self.full(nombre_usuario="primera", password=CLAVE))
        self.identities.reset_mock()
        before = dict(self.profiles.repo.rows["u-nueva"])
        result = self.service.create_full_user(SUPER, "nueva@grupogranauto.mx", nombre="Otro", nombre_usuario="otro", password=CLAVE, foto=data_url())

        self.assertFalse(result["created"])
        self.assertEqual(self.profiles.repo.rows["u-nueva"], before)
        self.identities.create_account.assert_not_called()


class Migration(unittest.TestCase):
    def test_es_aditiva_y_el_dry_run_no_ejecuta(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

        import migrate_user_profile as migration

        client = mock.Mock()

        with mock.patch.object(migration, "describe", return_value=None):
            result = migration.run(client, False, out=lambda *_: None)

        client.query.assert_not_called()
        self.assertEqual(len(result["statements"]), 3)
        self.assertNotRegex(" ".join(result["statements"]), r"\b(DROP|ALTER|DELETE|INSERT)\b")

    def test_el_modo_dev_no_toca_el_dataset_productivo(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

        import _environment
        import migrate_saved_filters as filters
        import migrate_user_profile as profile

        with mock.patch("builtins.print"):
            dataset = _environment.control_dataset("development", True, "x")

            with self.assertRaises(SystemExit):
                _environment.control_dataset(None, True, "x")

        with mock.patch.object(profile, "describe", return_value=None), mock.patch.object(filters, "describe", return_value=None):
            statements = profile.run(mock.Mock(), False, out=lambda *_: None, dataset=f"base-maestra-gn.{dataset}")["statements"]
            statements += filters.run(mock.Mock(), False, out=lambda *_: None, table=f"base-maestra-gn.{dataset}.filtros_guardados")["statements"]

        self.assertEqual(len(statements), 4)

        for statement in statements:
            self.assertIn("`base-maestra-gn.catalog_manager_dev.", statement)
            self.assertNotIn("catalog_manager.", statement)


if __name__ == "__main__":
    unittest.main()
