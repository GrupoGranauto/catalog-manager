import re

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Dominio de correo completo: etiquetas [a-z0-9-] separadas por punto, al menos
# dos (descarta "*", "@", espacios, rutas, etc.).
EMAIL_DOMAIN_PATTERN = re.compile(
    r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+"
)

MSG_EMPTY_DOMAINS_IN_PRODUCTION = (
    "ALLOWED_EMAIL_DOMAINS debe contener al menos un dominio en producción"
)


def parse_email_domains(raw: str) -> list[str]:
    """Convierte "a.com, B.com,@c.com,a.com" en ["a.com", "b.com", "c.com"]:
    separa por coma, recorta, pasa a minusculas, quita una "@" inicial, ignora
    vacios y repetidos. Un elemento invalido (p. ej. "*") es un error de
    configuracion, nunca "todos los dominios"."""

    domains: list[str] = []

    for item in raw.split(","):
        domain = item.strip().lower().removeprefix("@")

        if not domain:
            continue

        if not EMAIL_DOMAIN_PATTERN.fullmatch(domain):
            raise ValueError(
                f"ALLOWED_EMAIL_DOMAINS contiene un dominio no valido: {item.strip()!r}"
            )

        if domain not in domains:
            domains.append(domain)

    return domains


class Settings(BaseSettings):
    app_name: str = "Catalog Manager API"
    app_version: str = "0.1.0"
    environment: str = "development"

    google_cloud_project: str = "base-maestra-gn"
    catalog_manager_dataset: str = "catalog_manager"

    ftp_host: str
    ftp_port: int = 21
    ftp_user: str
    ftp_password: str
    # "tls" (FTPS explicito con validacion de certificado) o "plain" (sin cifrar).
    ftp_security: str = "tls"

    super_admin_emails: str = ""

    # Dominios de correo autorizados a entrar (separados por coma, comparacion
    # exacta de dominio completo; los subdominios se listan aparte). Vacio =
    # nadie entra (en production ademas impide arrancar). No es lo mismo que los
    # "Authorized domains" de Firebase, que son dominios web del frontend.
    allowed_email_domains: str = "grupogranauto.mx"

    # Origenes del frontend permitidos por CORS (separados por coma).
    # Por defecto solo desarrollo local; en produccion se define CORS_ORIGINS.
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8"
    )

    @model_validator(mode="after")
    def validate_allowed_email_domains(self):
        # Falla al arrancar si la lista es invalida; en production tambien si
        # esta vacia (en otros entornos vacio significa "nadie entra").
        if not self.allowed_email_domains_list and self.is_production:
            raise ValueError(MSG_EMPTY_DOMAINS_IN_PRODUCTION)

        return self

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() == "production"

    @property
    def cors_origins_list(self) -> list[str]:
        return [
            origin.strip().rstrip("/")
            for origin in self.cors_origins.split(",")
            if origin.strip()
        ]

    @property
    def allowed_email_domains_list(self) -> list[str]:
        return parse_email_domains(self.allowed_email_domains)

    @property
    def super_admin_emails_list(self) -> list[str]:
        return [
            email.strip().lower()
            for email in self.super_admin_emails.split(",")
            if email.strip()
        ]


settings = Settings()