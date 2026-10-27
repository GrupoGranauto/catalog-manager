"""A-02: validacion de identidad en el backend.

Un token de Firebase valido ya no basta para entrar: ademas debe ser de Google,
con correo verificado, de un dominio permitido, de un usuario registrado y
activo. Los tokens se firman de verdad (clave RSA + certificado x509 de prueba)
para que firma, exp, aud e iss los compruebe la libreria real. Sin red: los
certificados y BigQuery se sustituyen por dobles.

    python -m unittest discover -s tests -v
"""

import asyncio
import datetime
import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

from cachecontrol.adapter import CacheControlAdapter
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from google.auth import crypt, jwt
from google.auth import exceptions as google_exceptions
from google.oauth2 import id_token as id_token_module

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.config import Settings
    from app.main import app
    from app.routes import catalogs as catalogs_routes
    from app.routes import organizations as organizations_routes
    from app.services import auth_service as mod
    from app.services.auth_service import (
        FORBIDDEN_DETAIL,
        MSG_UNAUTHENTICATED,
        auth_service,
        normalize_email,
    )
    from app.services.catalog_service import catalog_service
    from app.utils import cache
    from app.utils.auth import MAX_TOKEN_LENGTH, extract_bearer_token

PROJECT = "base-maestra-gn"
ISSUER = f"https://securetoken.google.com/{PROJECT}"
DOMAIN = "grupogranauto.mx"
KID = "kid-test"

DROP = object()  # marca un claim que debe omitirse


def _make_keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    return crypt.RSASigner.from_string(private_pem, KID), cert_pem


SIGNER, CERT_PEM = _make_keypair()
OTHER_SIGNER, _ = _make_keypair()


def make_claims(**overrides):
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": PROJECT,
        "sub": "uid-1",
        "iat": now - 10,
        "auth_time": now - 10,
        "exp": now + 3600,
        "email": f"ana@{DOMAIN}",
        "email_verified": True,
        "name": "Ana",
        "firebase": {
            "identities": {"google.com": ["123"], "email": [f"ana@{DOMAIN}"]},
            "sign_in_provider": "google.com",
        },
    }
    claims.update(overrides)

    return {k: v for k, v in claims.items() if v is not DROP}


def make_token(claims=None, signer=SIGNER, **overrides):
    payload = claims if claims is not None else make_claims(**overrides)

    return jwt.encode(signer, payload).decode()


def provider(name):
    return {"sign_in_provider": name}


class FakeJob:
    def __init__(self, rows=None):
        self._rows = rows or []

    def result(self):
        return self._rows


class FakeClient:
    """BigQuery falso: responde a los SELECT y registra TODA consulta."""

    def __init__(self, users=None, roles=None, grants=None):
        self.users = users if users is not None else []
        self.roles = roles if roles is not None else []
        self.grants = grants if grants is not None else []     # catalogos efectivamente autorizados (VIEWER/EDITOR)
        self.domains = []                                     # dominios de correo ACTIVOS de organizaciones activas (ademas de la lista global)
        self.queries = []   # (tipo, tabla)
        self.writes = []    # (tipo, params)

    def query(self, sql, job_config=None):
        params = {}

        if job_config is not None:
            params = {p.name: p.value for p in job_config.query_parameters}

        head = sql.strip().upper().split()[0]
        upper = sql.upper()
        table = "domains" if "ORGANIZACION_DOMINIOS`" in upper else "grants" if "USUARIO_CATALOGO`" in upper else "roles" if "USUARIO_ORGANIZACION`" in upper else "usuarios"
        self.queries.append((head, table))

        if head == "SELECT":
            if table == "domains":
                # Dominios de organizacion activos (elegibilidad de login): solo los de la lista `domains` del doble.
                return FakeJob([{"organizacion_dominio_id": "d1"}] if params.get("domain") in self.domains else [])

            if table == "grants":
                return FakeJob(self.grants)

            if table == "roles":
                return FakeJob(self.roles)

            return FakeJob(
                [dict(u) for u in self.users if u["email"].strip().lower() == params.get("email")]
            )

        self.writes.append((head, params))

        # La auto-creacion del SUPER_ADMIN es un script transaccional (BEGIN ... DELETE WHERE FALSE ... MERGE WHEN NOT MATCHED ... COMMIT): solo inserta si el correo no existe.
        if head == "BEGIN" and table == "usuarios" and not any(u["email"].strip().lower() == params["email"] for u in self.users):
            self.users.append(
                {
                    "usuario_id": params["usuario_id"],
                    "email": params["email"],
                    "nombre": params["nombre"],
                    "activo": True,
                }
            )

        return FakeJob()

    def role_queries(self):
        return [q for q in self.queries if q == ("SELECT", "roles")]


def user_row(email=f"ana@{DOMAIN}", activo=True, nombre="Ana", usuario_id="u1"):
    return {"usuario_id": usuario_id, "email": email, "nombre": nombre, "activo": activo}


class AuthBase(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient(users=[user_row()], roles=[{"organizacion_id": "orgA", "rol": "ADMIN"}])

        patchers = [
            mock.patch.object(mod.bigquery_service, "client", self.client),
            mock.patch.object(mod.settings, "allowed_email_domains", DOMAIN),
            mock.patch.object(mod.settings, "super_admin_emails", ""),
            mock.patch.object(id_token_module, "_fetch_certs", lambda request, url: {KID: CERT_PEM}),
        ]

        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

        cache.user_cache.clear()
        cache.metadata_cache.clear()

    def set_setting(self, name, value):
        p = mock.patch.object(mod.settings, name, value)
        p.start()
        self.addCleanup(p.stop)

    def resolve(self, token=None, **overrides):
        return auth_service.resolve_current_user(
            token if token is not None else make_token(**overrides)
        )

    def assertStatus(self, status, token=None, **overrides):
        with self.assertRaises(HTTPException) as ctx:
            self.resolve(token, **overrides)

        self.assertEqual(ctx.exception.status_code, status, ctx.exception.detail)
        expected = {401: MSG_UNAUTHENTICATED, 403: FORBIDDEN_DETAIL}.get(status)

        if expected is not None:
            self.assertEqual(ctx.exception.detail, expected)

        return ctx.exception

    def assertNoWrites(self):
        self.assertEqual(self.client.writes, [], "no debe escribirse en BigQuery")


# ---------------------------------------------------------------------------
# 1) Formato del header Authorization (antes de cualquier trabajo costoso)
# ---------------------------------------------------------------------------
class BearerFormat(unittest.TestCase):
    def test_header_valido(self):
        self.assertEqual(extract_bearer_token("Bearer aaa.bbb.ccc"), "aaa.bbb.ccc")
        self.assertEqual(extract_bearer_token("Bearer  aaa.bbb-_.ccc  "), "aaa.bbb-_.ccc")

    def test_headers_invalidos_son_401(self):
        secret = "SECRETO.SECRETO.SECRETO"
        bad = [
            None,
            "",
            "Bearer",
            "Bearer ",
            "Bearer    ",
            f"Basic {secret}",
            f"bearer {secret}",
            secret,
            "Bearer abc",
            "Bearer a.b",
            "Bearer a.b.c.d",
            "Bearer a..c",
            "Bearer a b.c.d",
            "Bearer a.b.c d",
            "Bearer {}.{}.{}".format("a" * 2000, "b" * 2000, "c" * 2000),
            "Bearer " + "a" * (MAX_TOKEN_LENGTH + 1),
            "Bearer a.b\n.c",
            "Bearer \x00.\x00.\x00",
            "Bearer <script>.x.y",
        ]

        for header in bad:
            with self.assertRaises(HTTPException, msg=repr(header)) as ctx:
                extract_bearer_token(header)

            self.assertEqual(ctx.exception.status_code, 401)
            self.assertEqual(ctx.exception.detail, MSG_UNAUTHENTICATED)
            self.assertEqual(ctx.exception.headers, {"WWW-Authenticate": "Bearer"})
            self.assertNotIn("SECRETO", str(ctx.exception.detail))


# ---------------------------------------------------------------------------
# 2) Verificacion criptografica real: firma, exp, aud, iss
# ---------------------------------------------------------------------------
class TokenVerification(AuthBase):
    def test_token_valido_entra(self):
        user = self.resolve()

        self.assertEqual(user["email"], f"ana@{DOMAIN}")
        self.assertEqual(user["usuario_id"], "u1")
        self.assertFalse(user["is_super_admin"])
        self.assertEqual(user["roles"], [{"organizacion_id": "orgA", "rol": "ADMIN"}])

    def test_token_inventado_o_corrupto(self):
        for token in ("aaa.bbb.ccc", "e30.e30.e30", make_token()[:-4] + "AAAA"):
            self.assertStatus(401, token=token)

    def test_token_expirado(self):
        now = int(time.time())
        self.assertStatus(401, exp=now - 100, iat=now - 3700)

    def test_audiencia_incorrecta(self):
        self.assertStatus(401, aud="otro-proyecto")
        self.assertStatus(401, aud=DROP)

    def test_emisor_incorrecto(self):
        # La libreria NO valida iss: lo valida auth_service.verify_token.
        for iss in (
            "https://securetoken.google.com/otro-proyecto",
            "https://accounts.google.com",
            "https://securetoken.google.com/",
            ISSUER + "/",
            DROP,
        ):
            self.assertStatus(401, iss=iss)

    def test_sin_sub(self):
        for sub in (DROP, "", None, 123):
            self.assertStatus(401, sub=sub)

    def test_firma_de_otra_clave(self):
        self.assertStatus(401, token=make_token(signer=OTHER_SIGNER))

    def test_payload_alterado_con_firma_original(self):
        header, payload, signature = make_token().split(".")
        forged = jwt.encode(SIGNER, make_claims(email=f"jefe@{DOMAIN}")).decode().split(".")[1]
        self.assertStatus(401, token=".".join([header, forged, signature]))

    def test_si_no_hay_certificados_es_503_generico(self):
        def boom(request, url):
            raise google_exceptions.TransportError("https://interno/detalle")

        with mock.patch.object(id_token_module, "_fetch_certs", boom):
            with self.assertRaises(HTTPException) as ctx:
                self.resolve()

        self.assertEqual(ctx.exception.status_code, 503)
        self.assertNotIn("interno", ctx.exception.detail)

    def test_los_errores_no_exponen_el_token_ni_detalles_de_la_libreria(self):
        token = make_token(exp=int(time.time()) - 100, iat=int(time.time()) - 3700)

        with self.assertRaises(HTTPException) as ctx:
            self.resolve(token)

        text = str(ctx.exception.detail)
        self.assertEqual(text, MSG_UNAUTHENTICATED)
        self.assertNotIn(token, text)
        self.assertNotIn("expired", text.lower())


# ---------------------------------------------------------------------------
# 3) Proveedor y correo verificado
# ---------------------------------------------------------------------------
class ProviderAndEmailVerified(AuthBase):
    def test_proveedores_distintos_de_google_son_401(self):
        for name in ("password", "anonymous", "phone", "custom", "github.com",
                     "Google.com", "google.com.evil", "", None):
            self.assertStatus(401, firebase=provider(name))

        self.assertNoWrites()
        self.assertEqual(self.client.queries, [], "no se llega a consultar usuarios")

    def test_proveedor_ausente_o_malformado(self):
        for firebase in (DROP, None, {}, "google.com", ["google.com"], {"identities": {}}):
            self.assertStatus(401, firebase=firebase)

    def test_email_no_verificado_es_401(self):
        for value in (False, None, DROP, "true", 1, "yes"):
            self.assertStatus(401, email_verified=value)

        self.assertEqual(self.client.queries, [])

    def test_sin_email_o_email_malformado_es_401(self):
        for email in (DROP, None, "", "   ", 123, "sin-arroba", "a@b", "persona@", f"@{DOMAIN}", f"a@b@{DOMAIN}"):
            self.assertStatus(401, email=email)


# ---------------------------------------------------------------------------
# 4) Dominio permitido (comparacion exacta)
# ---------------------------------------------------------------------------
class AllowedDomains(AuthBase):
    def test_acepta_el_dominio_sin_importar_mayusculas_ni_espacios(self):
        for email in (f"persona@{DOMAIN}", f"PERSONA@{DOMAIN.upper()}", f"  Persona@{DOMAIN}  "):
            self.client.users = [user_row(email=f"persona@{DOMAIN}", usuario_id="p1")]
            cache.user_cache.clear()

            self.assertEqual(self.resolve(email=email)["usuario_id"], "p1", email)

    def test_rechaza_dominios_que_no_coinciden_exactamente(self):
        for email in (
            "persona@gmail.com",
            f"persona@fake{DOMAIN}",
            f"persona@{DOMAIN}.attacker.com",
            f"persona@sub.{DOMAIN}",
            f"persona@{DOMAIN}x",
            f"persona@x{DOMAIN}",
            "persona@grupogranauto.com",
        ):
            self.client.users = [user_row(email=email.lower(), usuario_id="p1")]  # aunque este registrado
            self.assertStatus(403, email=email)

        self.assertEqual(self.client.role_queries(), [])
        self.assertNoWrites()

    def test_correos_sin_dominio_utilizable(self):
        for email in ("persona@", f"@{DOMAIN}"):
            self.assertStatus(401, email=email)

    def test_varios_dominios_en_la_configuracion(self):
        self.set_setting("allowed_email_domains", " Grupogranauto.MX , otro.com ,@tercero.mx,, ")
        self.assertEqual(
            mod.settings.allowed_email_domains_list,
            ["grupogranauto.mx", "otro.com", "tercero.mx"],
        )

        for domain in ("otro.com", "tercero.mx"):
            self.client.users = [user_row(email=f"x@{domain}", usuario_id="x1")]
            cache.user_cache.clear()
            self.assertEqual(self.resolve(email=f"x@{domain}")["usuario_id"], "x1")

    def test_lista_vacia_no_deja_entrar_a_nadie(self):
        self.set_setting("allowed_email_domains", "  , ")
        self.assertEqual(mod.settings.allowed_email_domains_list, [])
        self.assertStatus(403)

    def test_el_valor_por_defecto_es_el_dominio_de_la_empresa(self):
        self.assertEqual(
            Settings.model_fields["allowed_email_domains"].default, "grupogranauto.mx"
        )

    def test_normalize_email(self):
        self.assertEqual(normalize_email("  A@B.Mx "), "a@b.mx")

        for bad in (None, 5, "", "a", "a@b", "@b.mx", "a@", "a b@c.mx"):
            self.assertIsNone(normalize_email(bad))


# ---------------------------------------------------------------------------
# 5) Usuario registrado y activo
# ---------------------------------------------------------------------------
class RegisteredAndActive(AuthBase):
    def test_usuario_desconocido_es_403_y_no_se_crea_ninguna_fila(self):
        self.client.users = [user_row(email=f"otra@{DOMAIN}", usuario_id="u9")]
        before = len(self.client.users)

        self.assertStatus(403, email=f"nuevo@{DOMAIN}")

        self.assertEqual(len(self.client.users), before)
        self.assertNoWrites()
        self.assertFalse([q for q in self.client.queries if q[0] != "SELECT"], "ni INSERT ni UPDATE")
        self.assertEqual(self.client.role_queries(), [], "no se cargan roles")

    def test_se_puede_reintentar_y_el_rechazo_no_se_cachea(self):
        self.client.users = []
        token = make_token()

        self.assertStatus(403, token=token)
        self.client.users = [user_row()]

        self.assertEqual(self.resolve(token)["usuario_id"], "u1")

    def test_usuario_inactivo_es_403_aunque_tenga_roles(self):
        for rol in ("ADMIN", "EDITOR", "VIEWER"):
            self.client = FakeClient(
                users=[user_row(activo=False)],
                roles=[{"organizacion_id": "orgA", "rol": rol}],
            )
            p = mock.patch.object(mod.bigquery_service, "client", self.client)
            p.start()
            self.addCleanup(p.stop)
            cache.user_cache.clear()

            self.assertStatus(403)

            self.assertEqual(self.client.role_queries(), [], "no se cargan roles de un inactivo")
            self.assertNoWrites()

    def test_activo_nulo_o_no_booleano_tambien_se_rechaza(self):
        for activo in (None, 0, "false", "TRUE", ""):
            self.client.users = [user_row(activo=activo)]
            cache.user_cache.clear()
            self.assertStatus(403)

    def test_inactivo_pre_registrado_no_recibe_actualizaciones(self):
        self.client.users = [user_row(activo=False, nombre=f"ana@{DOMAIN}")]
        self.assertStatus(403)
        self.assertNoWrites()

    def test_usuario_activo_pre_registrado_completa_su_nombre(self):
        self.client.users = [user_row(nombre=f"ana@{DOMAIN}")]

        user = self.resolve(name="Ana Perez")

        self.assertEqual(user["nombre"], "Ana Perez")
        self.assertEqual([w[0] for w in self.client.writes], ["UPDATE"])

    def test_usuario_activo_normal_no_escribe_nada(self):
        self.resolve()
        self.assertNoWrites()

    def test_resolucion_valida_se_cachea_poco_tiempo(self):
        token = make_token()
        self.resolve(token)
        queries = len(self.client.queries)

        self.resolve(token)

        self.assertEqual(len(self.client.queries), queries, "segunda llamada sale del cache")


# ---------------------------------------------------------------------------
# 6) SUPER_ADMIN solo con identidad ya validada
# ---------------------------------------------------------------------------
class SuperAdmin(AuthBase):
    ADMIN = f"jefe@{DOMAIN}"

    def setUp(self):
        super().setUp()
        self.set_setting("super_admin_emails", f"  {self.ADMIN.upper()} , otro@{DOMAIN}")
        self.client.users = [user_row(email=self.ADMIN, usuario_id="sa1", nombre="Jefe")]
        self.client.roles = []

    def test_identidad_valida_obtiene_super_admin_aunque_el_correo_venga_en_otro_formato(self):
        user = self.resolve(email="  JEFE@GrupoGranAuto.MX ")

        self.assertTrue(user["is_super_admin"])
        self.assertEqual(user["usuario_id"], "sa1")

    def test_un_usuario_normal_no_es_super_admin(self):
        self.client.users.append(user_row())
        self.client.roles = [{"organizacion_id": "orgA", "rol": "ADMIN"}]      # sin organizacion no entraria (gate de acceso)

        self.assertFalse(self.resolve()["is_super_admin"])

    def test_proveedor_password_con_correo_de_super_admin_es_401(self):
        self.assertStatus(401, email=self.ADMIN, firebase=provider("password"))

        self.assertEqual(self.client.queries, [], "ni siquiera se consulta al usuario")

    def test_proveedor_anonimo_o_ausente_con_correo_de_super_admin_es_401(self):
        self.assertStatus(401, email=self.ADMIN, firebase=provider("anonymous"))
        self.assertStatus(401, email=self.ADMIN, firebase=DROP)

    def test_email_no_verificado_con_correo_de_super_admin_es_401(self):
        for value in (False, DROP, None):
            self.assertStatus(401, email=self.ADMIN, email_verified=value)

        self.assertEqual(self.client.queries, [])

    def test_el_dominio_tambien_se_exige_a_los_super_admin(self):
        # Decision: la allowlist de SUPER_ADMIN NO exime del dominio permitido.
        self.set_setting("super_admin_emails", "dueno@gmail.com")
        self.client.users = [user_row(email="dueno@gmail.com", usuario_id="sa2")]

        self.assertStatus(403, email="dueno@gmail.com")
        self.assertEqual([q for q in self.client.queries if q[1] != "domains"], [], "solo se consulta si el dominio es de una organizacion; nunca al usuario")

    def test_super_admin_inactivo_es_403(self):
        self.client.users = [user_row(email=self.ADMIN, usuario_id="sa1", activo=False)]

        self.assertStatus(403, email=self.ADMIN)
        self.assertNoWrites()

    def test_super_admin_de_la_allowlist_sin_fila_se_registra_una_sola_vez(self):
        # Unica auto-creacion que se conserva (arranque del sistema).
        self.client.users = []

        user = self.resolve(email=self.ADMIN)

        self.assertTrue(user["is_super_admin"])
        self.assertEqual(self.client.writes[0][0], "BEGIN")
        self.assertEqual(len(self.client.users), 1)
        self.assertEqual(self.client.users[0]["email"], self.ADMIN)

        cache.user_cache.clear()
        self.resolve(email=self.ADMIN)
        self.assertEqual(len(self.client.users), 1, "la segunda vez ya existe")

    def test_el_correo_de_super_admin_con_rol_global_no_hereda_roles_de_otros(self):
        self.client.roles = [{"organizacion_id": "orgZ", "rol": "VIEWER"}]
        self.assertTrue(self.resolve(email=self.ADMIN)["is_super_admin"])

    def test_no_se_revela_que_es_super_admin_en_los_errores(self):
        self.set_setting("super_admin_emails", "dueno@gmail.com")
        with self.assertRaises(HTTPException) as ctx:
            self.resolve(email="dueno@gmail.com")

        self.assertNotIn("SUPER_ADMIN", ctx.exception.detail)
        self.assertNotIn("dueno", ctx.exception.detail)


# ---------------------------------------------------------------------------
# 7) Certificados de Firebase: cache HTTP, no una descarga por peticion
# ---------------------------------------------------------------------------
class CertificatesCache(unittest.TestCase):
    def test_la_verificacion_usa_la_peticion_con_cache(self):
        with mock.patch.object(id_token_module, "verify_firebase_token", return_value=make_claims()) as m:
            auth_service.verify_token("a.b.c")

        self.assertIs(m.call_args.args[1], mod._certs_request)
        self.assertEqual(m.call_args.kwargs["audience"], PROJECT)

    def test_la_sesion_es_la_de_cachecontrol_y_es_compartida(self):
        adapter = mod._certs_request.session.get_adapter("https://www.googleapis.com/x")

        self.assertIsInstance(adapter, CacheControlAdapter)

    def _serve(self, cache_control):
        hits = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(inner):  # noqa: N805
                hits.append(inner.path)
                body = json.dumps({KID: CERT_PEM}).encode()
                inner.send_response(200)
                inner.send_header("Content-Type", "application/json")
                inner.send_header("Cache-Control", cache_control)
                inner.send_header("Content-Length", str(len(body)))
                inner.end_headers()
                inner.wfile.write(body)

            def log_message(inner, *args):  # noqa: N805
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        return hits, f"http://127.0.0.1:{server.server_port}/certs"

    def fetch(self, url):
        request = mod._certs_request
        with mock.patch.object(request.session, "trust_env", False):
            return request(url, method="GET")

    def test_respeta_max_age_y_no_descarga_en_cada_peticion(self):
        hits, url = self._serve("public, max-age=3600")
        url += "?case=cache"

        for _ in range(5):
            self.assertEqual(self.fetch(url).status, 200)

        self.assertEqual(len(hits), 1)

    def test_sin_max_age_si_vuelve_a_descargar(self):
        # Control: demuestra que la prueba anterior distingue "con cache" de "sin cache".
        hits, url = self._serve("no-store")
        url += "?case=nostore"

        for _ in range(3):
            self.fetch(url)

        self.assertEqual(len(hits), 3)


# ---------------------------------------------------------------------------
# 8) Endpoints protegidos (integracion ASGI, sin red)
# ---------------------------------------------------------------------------
def call_api(path, token=None, authorization=None, query=""):
    headers = []

    if authorization is not None:
        headers.append((b"authorization", authorization.encode()))
    elif token is not None:
        headers.append((b"authorization", f"Bearer {token}".encode()))

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "GET", "path": path, "raw_path": path.encode(),
        "query_string": query.encode(), "headers": headers, "scheme": "http",
        "server": ("test", 80), "client": ("127.0.0.1", 1), "root_path": "",
    }
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))

    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")

    return status, json.loads(body or b"null")


class ProtectedEndpoints(AuthBase):
    def setUp(self):
        super().setUp()
        self.catalog_calls = []
        self.org_calls = []

        patchers = [
            mock.patch.object(
                catalog_service, "get_catalogs",
                lambda org, activo=True: self.catalog_calls.append(org) or [{"catalogo_id": "c1"}],
            ),
            mock.patch.object(
                organizations_routes.bigquery_service, "query_to_list",
                lambda q: self.org_calls.append(q) or [
                    {"organizacion_id": "orgA", "nombre": "A"},
                    {"organizacion_id": "orgB", "nombre": "B"},
                ],
            ),
        ]

        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

    def endpoints(self, token):
        return [
            call_api("/auth/me", token),
            call_api("/organizations", token),
            call_api("/catalogs", token, query="organization_id=orgA"),
        ]

    def test_usuario_activo_funciona_con_normalidad(self):
        token = make_token()

        me, orgs, catalogs = self.endpoints(token)

        self.assertEqual(me[0], 200)
        self.assertEqual(me[1]["email"], f"ana@{DOMAIN}")
        self.assertEqual(orgs[0], 200)
        self.assertEqual([o["organizacion_id"] for o in orgs[1]["data"]], ["orgA"])
        self.assertEqual(catalogs[0], 200)
        self.assertEqual(catalogs[1]["total"], 1)

    def test_usuario_desconocido_es_403_en_todo_y_no_toca_datos(self):
        self.client.users = []
        before = len(self.client.users)

        for status, body in self.endpoints(make_token()):
            self.assertEqual(status, 403)
            self.assertEqual(body, {"detail": FORBIDDEN_DETAIL})

        self.assertEqual(len(self.client.users), before)
        self.assertNoWrites()
        self.assertEqual((self.catalog_calls, self.org_calls), ([], []))

    def test_usuario_inactivo_es_403_en_todo_y_no_toca_datos(self):
        self.client.users = [user_row(activo=False)]

        for status, body in self.endpoints(make_token()):
            self.assertEqual(status, 403)
            self.assertEqual(body, {"detail": FORBIDDEN_DETAIL})

        self.assertEqual((self.catalog_calls, self.org_calls), ([], []))
        self.assertEqual(self.client.role_queries(), [])

    def test_token_invalido_es_401_en_todo(self):
        token = make_token(exp=int(time.time()) - 100, iat=int(time.time()) - 3700)

        for status, body in self.endpoints(token) + self.endpoints("aaa.bbb.ccc"):
            self.assertEqual(status, 401)
            self.assertEqual(body, {"detail": MSG_UNAUTHENTICATED})

        self.assertEqual(self.client.queries, [])
        self.assertEqual((self.catalog_calls, self.org_calls), ([], []))

    def test_sin_header_o_con_header_mal_formado_es_401(self):
        for authorization in (None, "", "Bearer", "Bearer ", "Basic abc.def.ghi", "Bearer abc"):
            status, body = call_api("/auth/me", authorization=authorization)

            self.assertEqual(status, 401, repr(authorization))
            self.assertEqual(body, {"detail": MSG_UNAUTHENTICATED})

    def test_proveedor_password_es_401_en_los_endpoints(self):
        for status, _ in self.endpoints(make_token(firebase=provider("password"))):
            self.assertEqual(status, 401)

    def test_dominio_no_permitido_es_403_en_los_endpoints(self):
        for status, _ in self.endpoints(make_token(email="x@gmail.com")):
            self.assertEqual(status, 403)

    def test_la_respuesta_401_incluye_www_authenticate(self):
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "GET", "path": "/auth/me", "raw_path": b"/auth/me",
            "query_string": b"", "headers": [], "scheme": "http",
            "server": ("test", 80), "client": ("127.0.0.1", 1), "root_path": "",
        }
        asyncio.run(app(scope, receive, send))

        start = next(m for m in sent if m["type"] == "http.response.start")
        self.assertIn((b"www-authenticate", b"Bearer"), start["headers"])


if __name__ == "__main__":
    unittest.main()
