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

    super_admin_emails: str = ""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8"
    )

    @property
    def super_admin_emails_list(self) -> list[str]:
        return [
            email.strip().lower()
            for email in self.super_admin_emails.split(",")
            if email.strip()
        ]


settings = Settings()