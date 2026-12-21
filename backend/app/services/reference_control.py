"""CAT-LOOKUP, etapa 1: tablas de control de integridad de referencias (§26, §27 de la pagina CAT-LOOKUP).

  * Una tabla de control por CATALOGO con llave de referencia (`ref_ctl_c_<32 hex>`) y una por ORGANIZACION para la configuracion (`ref_ctl_o_<32 hex>`). Medido en DEV (§25): una tabla por
    catalogo aisla a los no relacionados; el particionado NO aisla y se descarto. Sin hash: no hay colisiones.
  * Ubicacion: SOLO el dataset de metadata de la aplicacion del ambiente (`settings.catalog_manager_dataset`), nunca datasets de datos ni el allowlist. Las crea y usa la cuenta de servicio
    de la aplicacion con los permisos que ya tiene sobre metadata (sin IAM). Etiquetas `purpose=cat-lookup-control` + ambito + identificador; sin expiracion; descripcion de proteccion.
  * Creacion IDEMPOTENTE: `CREATE TABLE IF NOT EXISTS ... AS SELECT` de UNA fila (crea la tabla con exactamente una fila o no hace nada, aunque dos procesos lo intenten a la vez).
  * Bloqueo: dentro de UNA transaccion, primero el control de configuracion de la organizacion (LK-F7) y despues los de los catalogos afectados en orden ascendente de `catalogo_id`.
    Cada paso es un UPDATE de la fila REAL (un INSERT o `DELETE ... WHERE FALSE` no sirven: refutados en DEV). Si la fila o la tabla no existe: REFERENCE_CONTROL_MISSING, nada escrito,
    sin recrearla en silencio (la reparacion es una accion de ADMIN auditada).
  * Reintento acotado: maximo 3 reintentos con espera aleatoria ante el aborto por concurrencia de BigQuery; agotados, 409 CATALOG_BUSY (CL-12). La integridad NO depende de E2: la
    transaccion se ejecuta igual con IDEMPOTENT_CREATE en off, drain u on (LK-F8).
  * Proteccion: el UNICO lugar que compone un DROP de estas tablas es `drop_statement`, y solo lo usa el plan de eliminacion definitiva del catalogo (pruebas lo verifican).
"""

import logging
import random
import time
from dataclasses import dataclass

from google.api_core.exceptions import GoogleAPICallError, NotFound
from google.cloud import bigquery

from app.config import settings
from app.services import reference_keys as rk
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import OP_REFERENCE_CONTROL, OP_REFERENCE_KEY, build_job_config
from app.utils.sql_identifiers import reference_control_name, validate_reference_control_name, validate_resource_part

logger = logging.getLogger(__name__)

SCOPE_CATALOG = "catalog"
SCOPE_ORGANIZATION = "organization"
PURPOSE_LABEL = "cat-lookup-control"
DESCRIPTION = "No eliminar: control de integridad de Catalog Manager"
MAX_RETRIES = 3                   # reintentos tras el primer intento (§26)
MAX_ATTEMPTS = 1 + MAX_RETRIES

# Errores de BigQuery que significan «otra transaccion modifico (o modifica) una tabla de la transaccion»: ya se revirtio y se puede reintentar.
SERIALIZATION_MARKERS = ("concurrent update against table", "could not serialize access to table", "transaction is aborted", "too many dml statements outstanding")


@dataclass(frozen=True)
class Control:
    """Una tabla de control: ambito, identificador (UUID canonico) y nombre validado."""

    scope: str
    identifier: str
    name: str


def control_for(scope: str, identifier: str) -> Control:
    """Control de un catalogo u organizacion. Un identificador que no es UUID canonico se rechaza (422) antes de componer SQL."""

    try:
        name = reference_control_name(scope, identifier)
    except ValueError:
        raise rk.ReferenceKeyRejection(rk.REFERENCE_CONTROL_NAME_INVALID) from None

    return Control(scope, identifier.lower(), name)


def metadata_base() -> str:
    """`proyecto.dataset` de metadata del ambiente (validado por componente)."""

    return f"{validate_resource_part(settings.google_cloud_project)}.{validate_resource_part(settings.catalog_manager_dataset)}"


def table_path(control: Control) -> str:
    return f"{metadata_base()}.{validate_reference_control_name(control.name)}"


def ordered(organization: Control, catalogs: list[Control]) -> list[Control]:
    """Orden determinista de bloqueo: organizacion primero; despues catalogos sin repetir en orden ascendente de identificador."""

    if organization.scope != SCOPE_ORGANIZATION or any(item.scope != SCOPE_CATALOG for item in catalogs):
        raise ValueError("Ambitos de control incorrectos")

    unique = {item.identifier: item for item in catalogs}

    return [organization] + [unique[key] for key in sorted(unique)]


# --- SQL -----------------------------------------------------------------------------------------------------------------------


def create_statement(control: Control) -> str:
    """DDL idempotente de UNA fila. El identificador es un UUID canonico ya validado (se incrusta como literal: BigQuery no acepta parametros en DDL)."""

    label_id = control.identifier.replace("-", "")

    return (
        f"CREATE TABLE IF NOT EXISTS `{table_path(control)}` "
        f"OPTIONS(description = '{DESCRIPTION}', labels = [('purpose', '{PURPOSE_LABEL}'), ('cm_ref_scope', '{control.scope}'), ('cm_ref_id', '{label_id}')]) "
        f"AS SELECT '{control.identifier}' AS scope_id, 0 AS version, CURRENT_TIMESTAMP() AS updated_at"
    )


def lock_step(control: Control) -> str:
    """Paso de bloqueo de una transaccion: UPDATE de la fila real y exigir exactamente 1 fila."""

    return f"""
          UPDATE `{table_path(control)}` SET version = version + 1, updated_at = CURRENT_TIMESTAMP() WHERE scope_id = '{control.identifier}';

          IF @@row_count != 1 THEN
            RAISE USING MESSAGE = '{rk.REFERENCE_CONTROL_MISSING}';
          END IF;
"""


def lock_steps(organization: Control, catalogs: list[Control]) -> str:
    return "".join(lock_step(control) for control in ordered(organization, catalogs))


def drop_statement(control: Control) -> str:
    """UNICO DDL de borrado de una tabla de control. Solo lo usa el plan de eliminacion definitiva del catalogo, despues de la fase fisica y sin referencias entrantes."""

    if control.scope != SCOPE_CATALOG:
        raise ValueError("Solo se elimina el control de un catalogo, dentro de su eliminacion definitiva")

    return f"DROP TABLE IF EXISTS `{table_path(control)}`"


# --- ejecucion -----------------------------------------------------------------------------------------------------------------


def exists(control: Control) -> bool:
    """True si la tabla de control existe y tiene exactamente una fila (lectura de solo diagnostico, no autoritativa)."""

    try:
        rows = list(bigquery_service.client.query(
            f"SELECT COUNT(*) AS n FROM `{table_path(control)}`",
            job_config=build_job_config(OP_REFERENCE_CONTROL),
        ).result())
    except GoogleAPICallError as error:
        if not is_missing_table(error):
            raise

        return False

    return bool(rows) and int(rows[0]["n"]) == 1


def ensure(control: Control, *, organization_id: str | None = None, catalog_id: str | None = None) -> bool:
    """Crea la tabla de control si no existe (idempotente). Devuelve True si ESTE job la creo (`ddl_operation_performed == "CREATE"`), False si ya existia."""

    job = bigquery_service.client.query(
        create_statement(control),
        job_config=build_job_config(OP_REFERENCE_CONTROL, kind="ddl", organization_id=organization_id, catalog_id=catalog_id),
    )
    job.result()

    return str(getattr(job, "ddl_operation_performed", "") or "").upper() == "CREATE"


def is_serialization_abort(error: Exception) -> bool:
    text = str(error).lower()

    return any(marker in text for marker in SERIALIZATION_MARKERS)


def is_missing_table(error: Exception) -> bool:
    """La lectura directa de un control inexistente: NotFound, o el 400 con el nombre del control."""

    return isinstance(error, NotFound) or rk.code_from_error(error) == rk.REFERENCE_CONTROL_MISSING


def pause_before_retry(attempt: int) -> None:
    """Espera aleatoria (jitter): tras un aborto, otra transaccion esta confirmando; dos que abortan a la vez (E7) no deben reintentar al mismo tiempo."""

    time.sleep(0.4 * attempt + random.uniform(0, 0.8))


def run_transaction(script: str, query_parameters: list, *, organization_id: str, catalog_id: str, sleep=None) -> None:
    """Ejecuta un script transaccional con controles. Nuestros RAISE -> rechazo estable (sin reintento). Aborto por concurrencia -> hasta MAX_RETRIES reintentos con espera aleatoria;
    agotados -> 409 CATALOG_BUSY. Tabla de control ausente -> REFERENCE_CONTROL_MISSING. Cualquier otro error se propaga."""

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            bigquery_service.client.query(
                script,
                job_config=build_job_config(OP_REFERENCE_KEY, query_parameters=query_parameters, kind="dml", organization_id=organization_id, catalog_id=catalog_id),
                job_retry=None,          # sin reenvio automatico ante errores ambiguos: solo se reintenta el aborto confirmado
            ).result()

            return
        except GoogleAPICallError as error:
            code = rk.code_from_error(error)

            if code is not None:
                if code == rk.REFERENCE_CONTROL_MISSING:
                    logger.error("Falta una tabla o fila de control de referencias: no se modifico nada")

                raise rk.ReferenceKeyRejection(code).about(script, catalog_id=catalog_id, cause=str(error)) from error

            if not is_serialization_abort(error):
                raise

            if attempt >= MAX_ATTEMPTS:
                raise rk.ReferenceKeyRejection(rk.CATALOG_BUSY) from error

            (sleep or pause_before_retry)(attempt)


def parameters(**values) -> list:
    """Parametros escalares STRING (los ids nunca se concatenan en SQL de datos)."""

    return [bigquery.ScalarQueryParameter(name, "STRING", value) for name, value in values.items()]
