"""A-35: transporte FTPS verificado. El cliente valida certificado y nombre, envia credenciales solo tras AUTH TLS, protege el canal de datos con PROT P y
nunca degrada a FTP sin cifrar. Sin red real: handshakes contra un servidor TLS local con certificados de prueba y dobles de ftplib.

    python -m unittest discover -s tests -v
"""

import datetime
import importlib.util
import os
import socket
import ssl
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

with mock.patch("google.cloud.bigquery.Client"):
    from app import environments as env
    from app.config import Settings
    from app.services import ftp_service as mod

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
SCRIPT = ROOT / "scripts" / "check_ftps_tls.py"
spec = importlib.util.spec_from_file_location("check_ftps_tls", SCRIPT)
chk = importlib.util.module_from_spec(spec)
sys.modules["check_ftps_tls"] = chk
spec.loader.exec_module(chk)

PROD = dict(environment="production", catalog_manager_dataset="catalog_manager", ftp_host="ftp.example.com",
            ftp_user="u", ftp_password="p", cors_origins="https://catalogos.example.com")


# --- certificados de prueba -------------------------------------------------------------------------------

def _key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _name(common):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])


def _cert(subject, issuer, public_key, signer, not_before, not_after, san=None, ca=False):
    builder = (x509.CertificateBuilder().subject_name(_name(subject)).issuer_name(_name(issuer)).public_key(public_key)
               .serial_number(x509.random_serial_number()).not_valid_before(not_before).not_valid_after(not_after)
               .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    if san:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(san)]), critical=False)
    builder = builder.add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False)
    if ca:
        builder = builder.add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False, data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
    if not ca:
        builder = builder.add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), critical=False)
    return builder.sign(signer, hashes.SHA256())


def pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM)


def key_pem(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption())


NOW = datetime.datetime.now(datetime.timezone.utc)
CA_KEY = _key()
CA_CERT = _cert("test-ca", "test-ca", CA_KEY.public_key(), CA_KEY, NOW - datetime.timedelta(days=30), NOW + datetime.timedelta(days=30), ca=True)


def leaf(san, expired=False):
    key = _key()
    start, end = (NOW - datetime.timedelta(days=20), NOW - datetime.timedelta(days=10)) if expired else (NOW - datetime.timedelta(days=1), NOW + datetime.timedelta(days=10))

    return key, _cert(san, "test-ca", key.public_key(), CA_KEY, start, end, san=san)


class TlsServer:
    """Servidor TLS minimo en 127.0.0.1: acepta una conexion, hace el handshake y cierra. Registra lo recibido."""

    def __init__(self, key, certificate):
        self.directory = tempfile.TemporaryDirectory()
        base = Path(self.directory.name)
        (base / "c.pem").write_bytes(pem(certificate))
        (base / "k.pem").write_bytes(key_pem(key))
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(base / "c.pem", base / "k.pem")
        self.received = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.sock.settimeout(5)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        try:
            conn, _ = self.sock.accept()
            conn.settimeout(3)
            try:
                tls = self.context.wrap_socket(conn, server_side=True)
                tls.settimeout(1)
                try:
                    self.received.append(tls.recv(100))
                except OSError:
                    pass
                tls.close()
            except (ssl.SSLError, OSError):
                conn.close()
        except OSError:
            pass

    def close(self):
        self.sock.close()
        self.thread.join(timeout=5)
        self.directory.cleanup()


def handshake(server, hostname="localhost", trust_ca=True, context=None):
    context = context or mod.tls_context()
    if trust_ca:
        context.load_verify_locations(cadata=pem(CA_CERT).decode())
    with socket.create_connection(("127.0.0.1", server.port), timeout=5) as raw:
        with context.wrap_socket(raw, server_hostname=hostname) as tls:
            return tls.version()


# --- contexto TLS ------------------------------------------------------------------------------------------

class Context(unittest.TestCase):
    def assertAbsent(self, fragment, text, label=""):
        self.assertFalse(fragment in text, f"{label}: aparece {fragment!r}")

    def test_contexto_explicito_con_verificacion_obligatoria_y_tls_12(self):
        context = mod.tls_context()
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertGreaterEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertNotEqual(context.minimum_version, ssl.TLSVersion.MINIMUM_SUPPORTED)

    def test_el_script_de_comprobacion_usa_el_mismo_contrato(self):
        for factory in (mod.tls_context, chk.tls_context):
            context = factory()
            self.assertEqual((context.verify_mode, context.check_hostname, context.minimum_version),
                             (ssl.CERT_REQUIRED, True, ssl.TLSVersion.TLSv1_2))

    def test_nada_en_el_repo_desactiva_la_verificacion(self):
        banned = ("CERT_NONE", "_create_unverified_context", "check_hostname = False", "check_hostname=False", ".prot_c(", "verify_mode = ssl.CERT_OPTIONAL",
                  "ssl._create_stdlib_context", "ftp://")
        for folder in (BACKEND / "app", ROOT / "scripts"):
            for path in folder.rglob("*.py"):
                if "__pycache__" in path.parts:
                    continue
                text = path.read_text(encoding="utf-8")
                for fragment in banned:
                    self.assertAbsent(fragment, text, path.name)

    def test_el_codigo_productivo_no_instancia_ftp_sin_cifrar_fuera_de_ftp_service(self):
        for path in (BACKEND / "app").rglob("*.py"):
            if path.name in ("ftp_service.py", "environments.py") or "__pycache__" in path.parts:       # environments.py: guardas de A-21
                continue
            text = path.read_text(encoding="utf-8")
            self.assertAbsent("FTP(", text.replace("FTP_TLS(", ""), path.name)
            self.assertAbsent("ftplib.FTP", text.replace("ftplib.FTP_TLS", ""), path.name)

    def test_certificado_valido_para_el_nombre_se_acepta(self):
        key, certificate = leaf("localhost")
        server = TlsServer(key, certificate)
        self.addCleanup(server.close)
        self.assertIn(handshake(server), ("TLSv1.2", "TLSv1.3"))

    def test_certificado_vencido_se_rechaza_sin_enviar_nada(self):
        key, certificate = leaf("localhost", expired=True)
        server = TlsServer(key, certificate)
        self.addCleanup(server.close)
        with self.assertRaises(ssl.SSLCertVerificationError) as ctx:
            handshake(server)
        self.assertEqual(chk.classify_failure(ctx.exception), "CERTIFICADO_VENCIDO")
        server.close()
        self.assertEqual(server.received, [])

    def test_nombre_que_no_coincide_se_rechaza(self):
        key, certificate = leaf("otro-servidor.test")
        server = TlsServer(key, certificate)
        self.addCleanup(server.close)
        with self.assertRaises(ssl.SSLCertVerificationError) as ctx:
            handshake(server, hostname="localhost")
        self.assertEqual(chk.classify_failure(ctx.exception), "NOMBRE_NO_COINCIDE")

    def test_autofirmado_o_sin_cadena_de_confianza_se_rechaza(self):
        key, certificate = leaf("localhost")
        server = TlsServer(key, certificate)
        self.addCleanup(server.close)
        with self.assertRaises(ssl.SSLCertVerificationError) as ctx:
            handshake(server, trust_ca=False)                         # la CA de prueba no esta en el almacen de confianza
        self.assertEqual(chk.classify_failure(ctx.exception), "CERTIFICADO_NO_CONFIABLE")

    def test_un_contexto_sin_verificacion_seria_aceptado_prueba_de_que_el_nuestro_no_lo_es(self):
        key, certificate = leaf("otro-servidor.test")
        server = TlsServer(key, certificate)
        self.addCleanup(server.close)
        insecure = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        insecure.check_hostname = False
        insecure.verify_mode = ssl.CERT_NONE                          # SOLO en la prueba, para contrastar
        self.assertIn(handshake(server, trust_ca=False, context=insecure), ("TLSv1.2", "TLSv1.3"))


# --- orden y fallos de la conexion -------------------------------------------------------------------------

class Recorder:
    def __init__(self, calls, label, fail=None):
        self.calls, self.label, self.fail = calls, label, fail or {}

    def _step(self, name, *args):
        self.calls.append((self.label, name) + args)
        if name in self.fail:
            raise self.fail[name]

    def connect(self, host=None, port=None, timeout=None):
        self._step("connect", host)

    def auth(self):
        self._step("auth")

    def login(self, user=None, passwd=None):
        self._step("login")

    def prot_p(self):
        self._step("prot_p")

    def cwd(self, path):
        self._step("cwd")

    def storbinary(self, cmd, stream):
        self._step("storbinary")

    def rename(self, a, b):
        self._step("rename")

    def delete(self, a):
        self._step("delete")

    def nlst(self):
        self._step("nlst")
        return []

    def close(self):
        self._step("close")

    def quit(self):
        self._step("quit")


class Connection(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.fail = {}
        self.contexts = []

        def make_tls(context=None):
            self.contexts.append(context)
            return Recorder(self.calls, "tls", self.fail)

        patchers = [
            mock.patch.object(mod, "FTP_TLS", make_tls),
            mock.patch.object(mod, "FTP", lambda: Recorder(self.calls, "plain", self.fail)),
            mock.patch.object(mod.settings, "ftp_host", "svgs.example.com"),
            mock.patch.object(mod.settings, "ftp_security", "tls"),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def steps(self):
        return [call[1] for call in self.calls]

    def test_auth_tls_siempre_antes_del_login_y_prot_p_despues(self):
        mod.ftp_service.connect()
        self.assertEqual(self.steps(), ["connect", "auth", "login", "prot_p"])
        self.assertLess(self.steps().index("auth"), self.steps().index("login"))
        self.assertEqual(self.contexts[0].verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(self.contexts[0].check_hostname)
        self.assertGreaterEqual(self.contexts[0].minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_fallo_de_handshake_o_certificado_no_hay_login_ni_fallback(self):
        for error in (ssl.SSLError("handshake"), ssl.SSLCertVerificationError(1, "certificate verify failed: certificate has expired"),
                      ssl.SSLCertVerificationError(1, "Hostname mismatch"), OSError("reset")):
            with self.subTest(error=type(error).__name__):
                self.calls.clear()
                self.fail = {"auth": error}
                with self.assertRaises(Exception):
                    mod.ftp_service.connect()
                self.assertNotIn("login", self.steps())
                self.assertNotIn("prot_p", self.steps())
                self.assertTrue(all(call[0] == "tls" for call in self.calls), "nunca se abre una conexion sin cifrar")
                self.assertIn("close", self.steps())

    def test_fallo_al_conectar_no_reintenta_en_claro(self):
        self.fail = {"connect": ssl.SSLError("x")}
        with self.assertRaises(ssl.SSLError):
            mod.ftp_service.connect()
        self.assertEqual([c[0] for c in self.calls], ["tls", "tls"])      # connect + close, ambos TLS
        self.assertNotIn("login", self.steps())

    def test_fallo_de_prot_p_cierra_la_conexion_y_no_transfiere_nada(self):
        self.fail = {"prot_p": ssl.SSLError("prot p")}
        folder = mod.ftp_service.resolve_folder("/public_html/Fotos/Mena/APV/")
        operations = (
            lambda: mod.ftp_service.upload_image(folder, "ana.png", b"datos"),
            lambda: mod.ftp_service.file_exists(folder, "ana.png"),
            lambda: mod.ftp_service.rename_file(folder, "a.png", "b.png"),
            lambda: mod.ftp_service.delete_image(folder, "a.png") if hasattr(mod.ftp_service, "delete_image") else (_ for _ in ()).throw(ssl.SSLError("x")),
            lambda: mod.ftp_service.list_directory(folder),
        )
        for operation in operations:
            self.calls.clear()
            with self.assertRaises(Exception):
                operation()
            for forbidden in ("cwd", "storbinary", "rename", "delete", "nlst"):
                self.assertNotIn(forbidden, self.steps())
            self.assertIn("close", self.steps())

    def test_plain_no_se_admite_en_produccion_ni_con_servidor_real(self):
        for production, host in ((True, "localhost"), (False, "svgs422.example.com"), (True, "svgs422.example.com")):
            with self.subTest(production=production, host=host):
                self.calls.clear()
                with mock.patch.object(mod.settings, "ftp_security", "plain"), mock.patch.object(mod.settings, "ftp_host", host), \
                        mock.patch.object(type(mod.settings), "is_production", new_callable=mock.PropertyMock, return_value=production):
                    with self.assertRaises(ValueError) as ctx:
                        mod.ftp_service.connect()
                self.assertNotIn(host, str(ctx.exception))
                self.assertEqual(self.calls, [], "se rechaza antes de abrir cualquier conexion")

    def test_plain_solo_con_ftp_local_fuera_de_produccion(self):
        with mock.patch.object(mod.settings, "ftp_security", "plain"), mock.patch.object(mod.settings, "ftp_host", "localhost"):
            mod.ftp_service.connect()
        self.assertEqual(self.steps(), ["connect", "login"])

    def test_tls_no_se_degrada_por_mayusculas_ni_valores_raros(self):
        for value in ("TLS", " tls ", "Tls"):
            self.calls.clear()
            with mock.patch.object(mod.settings, "ftp_security", value):
                mod.ftp_service.connect()
            self.assertEqual(self.steps(), ["connect", "auth", "login", "prot_p"])
        for value in ("", "none", "ftps", "implicit", "false", "0"):
            self.calls.clear()
            with mock.patch.object(mod.settings, "ftp_security", value):
                with self.assertRaises(ValueError):
                    mod.ftp_service.connect()
            self.assertEqual(self.calls, [])


class ProductionConfig(unittest.TestCase):
    def build(self, **overrides):
        return Settings(_env_file=None, **{**PROD, **overrides})

    def test_produccion_con_ftp_plano_no_arranca(self):
        for value in ("plain", "PLAIN", " plain "):
            with self.assertRaises(Exception) as ctx:
                self.build(ftp_security=value)
            self.assertIn("FTP_SECURITY", str(ctx.exception))

    def test_produccion_con_tls_arranca(self):
        self.assertTrue(self.build(ftp_security="tls").is_production)

    def test_el_valor_por_defecto_es_tls(self):
        self.assertEqual(Settings.model_fields["ftp_security"].default, "tls")


# --- script de comprobacion de solo lectura ----------------------------------------------------------------

class FakeTlsFtp:
    instances = []

    def __init__(self, context=None):
        self.calls = []
        self.context = context
        self.sock = SimpleNamespace(
            version=lambda: "TLSv1.3",
            getpeercert=lambda: {"notAfter": "Dec 11 12:00:00 2026 GMT", "issuer": ((("organizationName", "Test CA"),),)},
        )
        FakeTlsFtp.instances.append(self)

    def connect(self, host, port, timeout=None):
        self.calls.append("connect")

    def sendcmd(self, command):
        self.calls.append(command)
        return "211-Features:\n AUTH TLS\n PBSZ\n211 End"

    def auth(self):
        self.calls.append("auth")

    def close(self):
        self.calls.append("close")

    def login(self, *args, **kwargs):
        raise AssertionError("el script nunca hace login")


class CheckScript(unittest.TestCase):
    def test_comprueba_tls_sin_login_y_reporta_solo_metadatos(self):
        FakeTlsFtp.instances.clear()
        now = datetime.datetime(2026, 10, 22, tzinfo=datetime.timezone.utc)
        result = chk.check_tls("host.example.test", ftp_class=FakeTlsFtp, now=now)
        self.assertEqual((result["auth_tls_advertised"], result["tls_version"], result["not_after"], result["days_left"], result["issuer_org"]),
                         (True, "TLSv1.3", "2026-12-11", 50, "Test CA"))
        calls = FakeTlsFtp.instances[0].calls
        self.assertEqual(calls, ["connect", "FEAT", "auth", "close"])
        self.assertEqual(FakeTlsFtp.instances[0].context.verify_mode, ssl.CERT_REQUIRED)

    def test_el_script_no_contiene_login_ni_contrasena(self):
        source = SCRIPT.read_text(encoding="utf-8")
        for forbidden in (".login(", "sendcmd(\"PASS", "FTP_PASSWORD", "FTP_USER", "get_secret", "secretmanager", "retrbinary", "storbinary", ".nlst(", ".dir("):
            self.assertFalse(forbidden in source, forbidden)

    def test_fallo_de_certificado_sale_con_codigo_1_y_categoria_segura(self):
        out = []
        failing = mock.Mock(side_effect=ssl.SSLCertVerificationError(1, "certificate verify failed: certificate has expired for secret.host"))
        code = chk.main(["--host", "host.example.test"], check=failing, out=out.append)
        self.assertEqual(code, 1)
        self.assertIn("CERTIFICADO_VENCIDO", out[0])
        self.assertNotIn("secret.host", " ".join(out))

    def test_ip_no_es_un_host_valido(self):
        out = []
        self.assertEqual(chk.main(["--host", "203.0.113.5"], out=out.append), 2)

    def test_sondeo_de_politica_sin_tls_nunca_envia_contrasena(self):
        class PlainFtp:
            sent = []

            def connect(self, host, port, timeout=None):
                pass

            def sendcmd(self, command):
                PlainFtp.sent.append(command)
                return "331 User OK. Password required"

            def close(self):
                pass

        self.assertEqual(chk.probe_plain_policy("host.example.test", ftp_class=PlainFtp), "ACEPTA_USER_SIN_TLS")
        self.assertEqual(PlainFtp.sent, ["USER catalog-manager-tls-probe"])
        self.assertFalse(any(c.upper().startswith("PASS") for c in PlainFtp.sent))

        class StrictFtp(PlainFtp):
            def sendcmd(self, command):
                raise chk.error_perm("534 Policy requires SSL/TLS")

        self.assertEqual(chk.probe_plain_policy("host.example.test", ftp_class=StrictFtp), "EXIGE_TLS_O_RECHAZA")


class NoFtpEndpoints(unittest.TestCase):
    def test_health_y_la_api_no_abren_conexiones_ftps(self):
        health = (BACKEND / "app" / "routes" / "health.py").read_text(encoding="utf-8")
        self.assertFalse("ftp" in health.lower())
        for path in (BACKEND / "app" / "routes").glob("*.py"):
            self.assertFalse("ftp-test" in path.read_text(encoding="utf-8"), path.name)


if __name__ == "__main__":
    unittest.main()
