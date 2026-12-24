import re

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.environments import (
    Environment,
    install_test_guards,
    running_under_test_runner,
    validate_settings,
)
from app.utils.ops_events import report_startup_rejected

# La suite de pruebas (unittest/pytest) siempre corre en `test`: no lee `.env` y no necesita credenciales.
UNDER_TEST = running_under_test_runner()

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
    # Nunca se asume production: sin ENVIRONMENT el entorno es development, y DEV no admite recursos de PROD
    # (app/environments.py). Un valor desconocido impide arrancar.
    environment: Environment = Environment.TEST if UNDER_TEST else Environment.DEVELOPMENT

    # PERF-1: medicion de latencia por peticion (solo observabilidad). Server-Timing y el detalle por operacion son opt-in.
    perf_timing_enabled: bool = True
    perf_server_timing: bool = False
    perf_log_operations: bool = False
    # PERF-2: lecturas BigQuery SELECT/WITH de una sola sentencia en un solo viaje (query_and_wait). Apagado por omision:
    # con False el camino de consulta es exactamente el anterior. NO se enciende en produccion sin autorizacion.
    bq_single_round_trip_reads: bool = False
    # PERF-3: lecturas independientes de un mismo endpoint (p. ej. conteo + pagina de registros, tabla fisica + vistas) a la vez. Interruptor de seguridad: con False todo se ejecuta
    # en serie y en el mismo orden que antes (el resto de PERF-3, que elimina lecturas redundantes, no depende de este valor).
    perf_parallel_reads: bool = True

    google_cloud_project: str = "base-maestra-gn"
    catalog_manager_dataset: str = "catalog_manager"
    # Proyecto de Firebase Auth (audiencia/emisor del token). Vacio = el mismo que GOOGLE_CLOUD_PROJECT.
    firebase_project_id: str = ""
    # Solo development, con FIREBASE_PROJECT_ID=demo-catalog-manager-qa: host:puerto del emulador local de Auth (docs/firebase-qa.md). En production impide arrancar.
    firebase_auth_emulator_host: str = ""

    ftp_host: str = "ftp.test.invalid" if UNDER_TEST else Field(...)
    ftp_port: int = 21
    ftp_user: str = "test" if UNDER_TEST else Field(...)
    ftp_password: str = "test" if UNDER_TEST else Field(...)
    # "tls" (FTPS explicito con validacion de certificado) o "plain" (sin cifrar).
    ftp_security: str = "tls"

    super_admin_emails: str = ""

    # Autenticacion (docs/adr-usuarios-identidad.md). Todo lo nuevo esta apagado por omision: solo Google, como hasta ahora. Anadir metodos exige habilitarlos antes en Firebase.
    # Valores admitidos (separados por coma): google.com, microsoft.com, password, phone.
    auth_sign_in_providers: str = "google.com"
    # Clave web de Firebase (publica). Solo la usan el inicio por nombre de usuario y el alta de contrasena inicial.
    firebase_web_api_key: str = ""
    # Cambio del propio correo desde «Mi perfil» (envia un enlace de verificacion con Firebase).
    profile_email_change_enabled: bool = False
    # Carpeta de las fotografias privadas, relativa al directorio inicial del FTPS y FUERA de public_html.
    ftp_private_photos_dir: str = "FotosPrivadas"

    # Campos calculados (docs/campos-calculados.md, en preparacion). Apagado por defecto: con la bandera apagada el servicio no lee ni escribe la columna
    # `catalogos_campos.calculo` y se comporta exactamente como antes (no exige la migracion del esquema). Se enciende con CALCULATED_FIELDS_ENABLED=true.
    calculated_fields_enabled: bool = False

    # CAT-LOOKUP, etapa 1 (app/services/reference_key_service.py). Apagado por defecto: con la bandera apagada ninguna ruta lee ni escribe `catalogos_campos.clave_referencia`,
    # `catalogos_campos.referencia`, `catalogos.conserva_bajas`, `catalog_reference_reservations` ni tablas `ref_ctl_*`, y PUT /catalogs/{id}/reference-key responde 404 REFERENCE_KEYS_DISABLED.
    # Encenderla exige la migracion de metadata (scripts/migrate_reference_key_schema.py) y no debe apagarse mientras exista una llave declarada o reservada.
    reference_keys_enabled: bool = False

    # PHASE-4A / E1: observador de campos obligatorios (app/services/required_observation.py). "off" (por defecto) = no calcula ni registra; "observe" = solo registra. Cualquier otro valor se trata
    # como "off" con un aviso: es telemetria y un error de captura no debe impedir el arranque ni activarla. Por eso es `str` y no `Literal`. Se lee al arrancar: cambiarlo exige reiniciar.
    required_field_observation: str = "off"

    # D2: exigencia de campos obligatorios (app/services/required_enforcement.py). "off" (por defecto) = las validaciones de siempre; "on" = rechaza null, "" y solo espacios en altas y en campos
    # modificados. Cualquier otro valor se trata como "off" con un aviso. Se lee al arrancar. Antes de activarla en un entorno se revisa lo registrado por el observador.
    required_field_enforcement: str = "off"

    # PHASE-4A / E2: idempotencia del alta normal (app/services/record_idempotency.py). "off" (por defecto) = la cabecera Idempotency-Key se ignora; "drain" = se respeta pero no nace ningun envio nuevo
    # (solo consulta, respuesta de lo existente y cierre); "on" = activa. Cualquier otro valor se trata como "off" con un aviso. Se lee al arrancar. Activar: off -> drain -> on.
    # En CUALQUIER modo una clave nunca se escribe sin el protocolo; "off" con IDEMPOTENT_CREATE_IDENTITY resuelve, consulta y cierra como "drain". "on" rechaza el alta normal sin clave (428).
    # Bajar a una imagen anterior pierde la garantia: esperar 48 h solo reduce operaciones en vuelo.
    # La region es FIJA: debe coincidir con la de cada dataset o el alta con clave se rechaza sin escribir.
    idempotent_create: str = "off"
    idempotent_create_location: str = "US"

    # CAT-OBJETIVOS (app/routes/objective_plans.py). Apagado por defecto: todas las rutas responden 404 y no se consulta nada.
    # Encenderlo exige la migracion (scripts/migrate_objective_plans.py) y una fila de destino por organizacion.
    objective_plans_enabled: bool = False
    # Bloqueo EXPLICITO de publicar y anular planes. La separacion entre revocacion y publicacion solo esta probada con dobles: no se enciende sin validar en DEV la concurrencia real.
    objective_plans_publication_enabled: bool = False
    # Identidad FIJA de BigQuery (correo de la cuenta) que crea los jobs de alta, sello y auditoria. Obligatoria con drain u on: sin ella o distinta no se escribe ni se cierra.
    idempotent_create_identity: str = ""
    # E2: conciliacion de CREATE_RECORD de las altas con clave (app/services/keyed_audit.py). "off" (por defecto) = no corre nada; "hourly" = una corrida por hora entre todas las instancias.
    # Obligatoria con IDEMPOTENT_CREATE=on; debe seguir en "hourly" en drain y off despues de haber usado "on".
    audit_reconcile: str = "off"

    # E3: alta con fotografia en una sola operacion, reemplazo y renombrado recuperables (app/services/image_operations.py). "off" (por defecto) = todo funciona como siempre; "drain" = no nacen
    # operaciones nuevas, pero se consultan, se limpian y siguen protegiendo sus nombres de archivo; "on" = activa. Cualquier otro valor se trata como "off" con un aviso. Se lee al arrancar.
    # "drain" y "on" exigen la tabla de scripts/migrate_image_operations_table.py. Retirar: on -> drain (hasta que no queden pendientes) -> off.
    image_operations: str = "off"
    # E3.2: guardado diferido (app/services/image_deferred.py). "off" (por defecto) = el alta con foto es la sincrona de E3.1. "on" admite altas NUEVAS diferidas solo con IMAGE_OPERATIONS=on; las ya recibidas
    # terminan con IMAGE_OPERATIONS=on o drain aunque esta bandera vuelva a "off". Retirar: DEFERRED=off -> IMAGE_OPERATIONS=drain hasta que no queden recibidas -> off. Un valor invalido equivale a "off".
    # Exige la migracion de scripts/migrate_image_operations_deferred.py (columnas `datos` y `vence_en`).
    image_operations_deferred: str = "off"
    # E3.2: plazos propios, SOLO con ENVIRONMENT=development (para probar vigencia y reintentos sin esperar horas). 0 = el valor aprobado. Fuera de desarrollo, cualquier valor distinto de 0 impide arrancar.
    image_deferred_vigencia_seconds: int = 0
    image_deferred_retry_seconds: int = 0
    image_deferred_resume_gap_seconds: int = 0

    # A-28 cuatro ojos: con FOUR_EYES_DELETE_APPROVAL_ENABLED=true quien solicito la eliminacion de un catalogo no puede aprobarla (409 `self_approval_not_allowed`).
    # Apagado por defecto: mientras exista un solo SUPER_ADMIN efectivo, encenderlo bloquearia todas las eliminaciones. Solo restringe APROBAR (no rechazar ni reactivar).
    four_eyes_delete_approval_enabled: bool = False

    # Dominios de correo autorizados a entrar (separados por coma, comparacion
    # exacta de dominio completo; los subdominios se listan aparte). Vacio =
    # nadie entra (en production ademas impide arrancar). No es lo mismo que los
    # "Authorized domains" de Firebase, que son dominios web del frontend.
    allowed_email_domains: str = "grupogranauto.mx"

    # Origenes del frontend permitidos por CORS (separados por coma).
    # Por defecto solo desarrollo local; en produccion se define CORS_ORIGINS.
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    model_config = SettingsConfigDict(
        env_file=None if UNDER_TEST else ".env",
        env_file_encoding="utf-8"
    )

    @field_validator("environment", mode="before")
    @classmethod
    def parse_environment(cls, value):
        return Environment.parse(value)

    @model_validator(mode="after")
    def validate_environment_resources(self):
        # A-21: DEV/PROD no se mezclan (recursos, FTP, CORS); falla al arrancar.
        validate_settings(self)

        return self

    @model_validator(mode="after")
    def validate_idempotency_reconciliation(self):
        # Falla al arrancar (la version anterior sigue sirviendo): admitir altas con clave sin conciliacion dejaria eventos de auditoria sin recuperar.
        if self.idempotent_create.strip().lower() == "on" and self.audit_reconcile.strip().lower() != "hourly":
            raise ValueError("IDEMPOTENT_CREATE=on exige AUDIT_RECONCILE=hourly")

        return self

    @model_validator(mode="after")
    def validate_allowed_email_domains(self):
        # Falla al arrancar si la lista es invalida; en production tambien si
        # esta vacia (en otros entornos vacio significa "nadie entra").
        if not self.allowed_email_domains_list and self.is_production:
            raise ValueError(MSG_EMPTY_DOMAINS_IN_PRODUCTION)

        return self

    @property
    def is_production(self) -> bool:
        return Environment.parse(self.environment) is Environment.PRODUCTION

    @property
    def is_test(self) -> bool:
        return Environment.parse(self.environment) is Environment.TEST

    @property
    def firebase_project(self) -> str:
        return (self.firebase_project_id or self.google_cloud_project).strip()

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

    @field_validator("auth_sign_in_providers")
    @classmethod
    def validate_sign_in_providers(cls, value: str) -> str:
        items = [item.strip().lower() for item in value.split(",") if item.strip()]

        if not items or set(items) - {"google.com", "microsoft.com", "password", "phone"}:
            raise ValueError("AUTH_SIGN_IN_PROVIDERS admite google.com, microsoft.com, password y phone (al menos uno)")

        return ",".join(dict.fromkeys(items))

    @field_validator("ftp_private_photos_dir")
    @classmethod
    def validate_private_photos_dir(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", value) or value.lower() == "public_html":
            raise ValueError("FTP_PRIVATE_PHOTOS_DIR debe ser un solo nombre de carpeta fuera de public_html")

        return value

    @property
    def sign_in_providers(self) -> frozenset[str]:
        return frozenset(self.auth_sign_in_providers.split(","))

    @property
    def super_admin_emails_list(self) -> list[str]:
        return [
            email.strip().lower()
            for email in self.super_admin_emails.split(",")
            if email.strip()
        ]


try:
    settings = Settings()
except Exception:
    # A-24: la configuracion invalida deja un evento alertable (STARTUP_REJECTED) antes de que el proceso termine.
    report_startup_rejected()
    raise

if settings.is_test:
    install_test_guards()