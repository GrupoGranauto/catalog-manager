"""A-03: ALLOWED_EMAIL_DOMAINS es una lista configurable (varios dominios), no un
dominio fijo en el codigo.

No confundir con los "Authorized domains" de Firebase (dominios WEB desde los
que se ejecuta el login): aqui se prueban los dominios de CORREO que el backend
deja entrar. Los controles de A-02 (proveedor, correo verificado, usuario
registrado y activo) siguen aplicando a todos los dominios.

    python -m unittest discover -s tests -v
"""

import os
import re
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from pydantic import ValidationError

    from app.config import MSG_EMPTY_DOMAINS_IN_PRODUCTION, Settings, parse_email_domains
    from app.utils import cache

from test_auth_security import (  # noqa: E402  (mismos dobles que A-02)
    AuthBase,
    make_token,
    provider,
    user_row,
)

MULTI = "grupogranauto.mx,huerpel.com,mena.com.mx"


def resources_for(environment):
    """Recursos coherentes con el entorno (A-21): estas pruebas son sobre dominios, no sobre recursos."""

    if str(environment).strip().lower() == "production":
        return {"cors_origins": "https://catalogos.example.com", "ftp_host": "ftp.example.com"}
    if str(environment).strip().lower() == "development":
        return {"catalog_manager_dataset": "catalog_manager_dev", "ftp_host": "localhost"}

    return {}


def build_settings(**overrides):
    """Settings aislado: ni lee el .env real ni las variables del entorno."""

    values = {"ftp_host": "h", "ftp_user": "u", "ftp_password": "p"}
    values.update(resources_for(overrides.get("environment", "test")))
    values.update(overrides)

    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ALLOWED_EMAIL_DOMAINS", None)
        os.environ.pop("ENVIRONMENT", None)

        return Settings(_env_file=None, **values)


class DomainListConfiguration(unittest.TestCase):
    def domains(self, raw, **overrides):
        return build_settings(allowed_email_domains=raw, **overrides).allowed_email_domains_list

    def test_un_dominio(self):
        self.assertEqual(self.domains("grupogranauto.mx"), ["grupogranauto.mx"])

    def test_varios_dominios(self):
        self.assertEqual(
            self.domains("grupogranauto.mx,huerpel.com"),
            ["grupogranauto.mx", "huerpel.com"],
        )
        self.assertEqual(
            self.domains(MULTI), ["grupogranauto.mx", "huerpel.com", "mena.com.mx"]
        )

    def test_mayusculas_y_espacios(self):
        self.assertEqual(
            self.domains("GRUPOGRANAUTO.MX, HUERPEL.COM"),
            ["grupogranauto.mx", "huerpel.com"],
        )
        self.assertEqual(self.domains("  Mena.com.mx  "), ["mena.com.mx"])

    def test_repetidos_se_eliminan(self):
        self.assertEqual(
            self.domains("grupogranauto.mx,grupogranauto.mx"), ["grupogranauto.mx"]
        )
        self.assertEqual(
            self.domains("grupogranauto.mx, Huerpel.com,grupogranauto.mx"),
            ["grupogranauto.mx", "huerpel.com"],
        )

    def test_elementos_vacios_se_ignoran_y_la_arroba_inicial_se_quita(self):
        self.assertEqual(self.domains(",, a.com ,, @B.com,"), ["a.com", "b.com"])

    def test_se_lee_de_la_variable_de_entorno_sin_tocar_codigo(self):
        with mock.patch.dict(os.environ, {"ALLOWED_EMAIL_DOMAINS": MULTI}):
            settings = Settings(_env_file=None, ftp_host="h", ftp_user="u", ftp_password="p")

        self.assertEqual(
            settings.allowed_email_domains_list,
            ["grupogranauto.mx", "huerpel.com", "mena.com.mx"],
        )

    def test_entradas_invalidas_son_un_error_de_configuracion_en_cualquier_entorno(self):
        for bad in ("*", "a.com,*", "usuario@huerpel.com", "localhost", "foo bar.com",
                    "https://huerpel.com", ".com", "huerpel..com", "-huerpel.com",
                    "huerpel.com/", "huer*pel.com", "@@huerpel.com"):
            for environment in ("development", "production"):
                with self.assertRaises(ValidationError, msg=(bad, environment)) as ctx:
                    build_settings(allowed_email_domains=bad, environment=environment)

                self.assertIn("ALLOWED_EMAIL_DOMAINS", str(ctx.exception))

    def test_el_comodin_no_abre_todos_los_dominios(self):
        with self.assertRaises(ValueError):
            parse_email_domains("*")

        with self.assertRaises(ValueError):
            parse_email_domains("*.com")


class EmptyListIsNeverOpenAccess(unittest.TestCase):
    def test_vacia_en_produccion_impide_arrancar_con_mensaje_claro(self):
        for raw in ("", "   ", ",", " , ,, "):
            for environment in ("production", "Production", " PRODUCTION "):
                with self.assertRaises(ValidationError, msg=(raw, environment)) as ctx:
                    build_settings(allowed_email_domains=raw, environment=environment)

                self.assertIn(MSG_EMPTY_DOMAINS_IN_PRODUCTION, str(ctx.exception))

    def test_el_mensaje_de_arranque(self):
        self.assertEqual(
            MSG_EMPTY_DOMAINS_IN_PRODUCTION,
            "ALLOWED_EMAIL_DOMAINS debe contener al menos un dominio en producción",
        )

    def test_produccion_con_dominios_arranca(self):
        settings = build_settings(allowed_email_domains=MULTI, environment="production")
        self.assertEqual(len(settings.allowed_email_domains_list), 3)

    def test_vacia_fuera_de_produccion_arranca_pero_no_permite_a_nadie(self):
        settings = build_settings(allowed_email_domains="", environment="development")
        self.assertEqual(settings.allowed_email_domains_list, [])


class MultipleDomainsAtLogin(AuthBase):
    """Entran los dominios listados; nada mas. Los demas controles de A-02 siguen."""

    def setUp(self):
        super().setUp()
        self.set_setting("allowed_email_domains", MULTI)
        self.client.users = [
            user_row(email="usuario@grupogranauto.mx", usuario_id="g1"),
            user_row(email="usuario@huerpel.com", usuario_id="h1"),
            user_row(email="usuario@mena.com.mx", usuario_id="m1"),
        ]

    def login(self, email, **overrides):
        cache.user_cache.clear()
        return self.resolve(email=email, **overrides)

    def test_entran_los_tres_dominios(self):
        for email, uid in (
            ("usuario@grupogranauto.mx", "g1"),
            ("usuario@huerpel.com", "h1"),
            ("USUARIO@MENA.COM.MX", "m1"),
        ):
            self.assertEqual(self.login(email)["usuario_id"], uid, email)

    def test_se_rechazan_los_que_no_estan_en_la_lista(self):
        for email in (
            "usuario@gmail.com",
            "usuario@fakehuerpel.com",
            "usuario@huerpel.com.attacker.com",
            "usuario@sub.huerpel.com",
            "usuario@huerpel.mx",
            "usuario@mena.com",
        ):
            self.client.users.append(user_row(email=email, usuario_id="x"))  # aunque este registrado

            with self.assertRaises(HTTPException, msg=email) as ctx:
                self.login(email)

            self.assertEqual(ctx.exception.status_code, 403)

        self.assertNoWrites()

    def test_un_subdominio_solo_entra_si_se_agrega_explicitamente(self):
        self.client.users.append(user_row(email="usuario@sub.huerpel.com", usuario_id="s1"))

        self.assertStatus(403, email="usuario@sub.huerpel.com")

        self.set_setting("allowed_email_domains", MULTI + ",sub.huerpel.com")
        self.assertEqual(self.login("usuario@sub.huerpel.com")["usuario_id"], "s1")

    def test_quitar_un_dominio_de_la_configuracion_lo_bloquea(self):
        self.assertEqual(self.login("usuario@huerpel.com")["usuario_id"], "h1")

        self.set_setting("allowed_email_domains", "grupogranauto.mx,mena.com.mx")

        cache.user_cache.clear()
        self.assertStatus(403, email="usuario@huerpel.com")
        self.assertEqual(self.login("usuario@mena.com.mx")["usuario_id"], "m1")

    def test_un_dominio_permitido_no_exime_de_los_demas_controles(self):
        self.assertStatus(401, email="usuario@huerpel.com", firebase=provider("password"))
        self.assertStatus(401, email="usuario@huerpel.com", email_verified=False)
        self.assertStatus(403, email="otra@huerpel.com")  # no registrado

        self.client.users[1]["activo"] = False
        cache.user_cache.clear()
        self.assertStatus(403, email="usuario@huerpel.com")  # inactivo

        self.assertNoWrites()


class SuperAdminFollowsAllowedDomains(AuthBase):
    ADMIN = "admin@huerpel.com"

    def setUp(self):
        super().setUp()
        self.set_setting("super_admin_emails", self.ADMIN)
        self.client.users = [user_row(email=self.ADMIN, usuario_id="sa1")]
        self.client.roles = []

    def test_con_su_dominio_autorizado_es_super_admin(self):
        self.set_setting("allowed_email_domains", "grupogranauto.mx,huerpel.com")

        self.assertTrue(self.resolve(email=self.ADMIN)["is_super_admin"])

    def test_sin_su_dominio_en_la_lista_no_entra_aunque_este_en_la_allowlist(self):
        self.set_setting("allowed_email_domains", "grupogranauto.mx")

        self.assertStatus(403, email=self.ADMIN)
        self.assertEqual([q for q in self.client.queries if q[1] != "domains"], [], "ni siquiera se consulta al usuario")

    def test_super_admin_tambien_necesita_google_y_correo_verificado(self):
        self.set_setting("allowed_email_domains", "huerpel.com")

        self.assertStatus(401, email=self.ADMIN, firebase=provider("password"))
        self.assertStatus(401, email=self.ADMIN, email_verified=False)


class NoHardcodedDomain(unittest.TestCase):
    def test_el_dominio_solo_aparece_como_valor_por_defecto_de_la_configuracion(self):
        app_dir = Path(__file__).resolve().parent.parent / "app"
        offenders = []

        for path in app_dir.rglob("*.py"):
            text = path.read_text(encoding="utf-8")

            # environments.py nombra proyectos de GCP (allowlist de recursos A-21), no dominios de correo.
            if path.name not in ("config.py", "environments.py") and re.search(r"grupogranauto|huerpel|mena\.com", text, re.I):
                offenders.append(str(path.relative_to(app_dir)))

            if re.search(r"""endswith\(\s*['"]@""", text):
                offenders.append(f"{path.relative_to(app_dir)} (endswith @)")

        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
