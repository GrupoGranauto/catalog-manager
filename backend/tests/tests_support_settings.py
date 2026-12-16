"""Configuraciones sinteticas para construir Settings en pruebas (sin leer .env)."""

from app.config import Settings

DEV = dict(environment="development", catalog_manager_dataset="catalog_manager_dev", ftp_host="localhost", ftp_user="u", ftp_password="p")
PROD = dict(environment="production", catalog_manager_dataset="catalog_manager", ftp_host="ftp.example.com", ftp_user="u", ftp_password="p",
            cors_origins="https://catalogos.example.com")


def build(**values):
    return Settings(_env_file=None, **values)
