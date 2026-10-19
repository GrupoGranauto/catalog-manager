from pydantic_settings import BaseSettings, SettingsConfigDict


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
    # exacta). Si queda vacio nadie entra: la lista es obligatoria.
    allowed_email_domains: str = "grupogranauto.mx"

    # Origenes del frontend permitidos por CORS (separados por coma).
    # Por defecto solo desarrollo local; en produccion se define CORS_ORIGINS.
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8"
    )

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
        return [
            domain.strip().lower().lstrip("@")
            for domain in self.allowed_email_domains.split(",")
            if domain.strip().lstrip("@")
        ]

    @property
    def super_admin_emails_list(self) -> list[str]:
        return [
            email.strip().lower()
            for email in self.super_admin_emails.split(",")
            if email.strip()
        ]


settings = Settings()