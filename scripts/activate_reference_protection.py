"""CAT-LOOKUP (ADR-LK-002): barrera de activacion del MODO PROTEGIDO de UN catalogo ya existente. Un catalogo Historico nuevo nace protegido y no necesita este script.

Pasos (cada uno es una ejecucion separada, dry-run por defecto):

  1. `--step mark`     `proteccion_estado` NULL -> ACTIVANDO. Desde ese momento la version nueva del backend RECHAZA las escrituras de ese catalogo (409 REFERENCE_PROTECTION_PENDING).
  2. (manual)          Desplegar/reiniciar el backend para que NO quede ninguna instancia de una version anterior ni un proceso con la metadata sin migrar en cache, ni una peticion en curso.
  3. (manual)          Tras el reinicio, generar actividad de SOLO LECTURA en la aplicacion (por ejemplo, abrir la lista de catalogos).
  4. `--step activate` Exige `--attest-only-new-version` (declaracion del operador sobre el paso 2), `--restarted-at <ISO 8601 con zona>` (posterior a la marca) y `--app-identity <cuenta de
                       servicio de la app>`. Se detiene si esa identidad (a) tiene jobs sin terminar, (b) no muestra NINGUN job desde el reinicio (identidad erronea, sin permiso para ver jobs
                       ajenos o sin actividad) o (c) muestra desde el reinicio un job sin la etiqueta de esta version. Crea los controles y, en UNA transaccion bajo ellos, ACTIVANDO -> PROTEGIDO.
                       Limite: no detecta una instancia anterior inactiva ni una peticion detenida sin job; eso sigue dependiendo de la atestacion.
  `--step cancel`      ACTIVANDO -> NULL (vuelve al camino de siempre). Un catalogo PROTEGIDO no se desprotege con este script.

Despues de activar cualquier catalogo NO se puede volver a una version del backend anterior a esta (escribiria sin control).

Requisitos: metadata migrada (`migrate_reference_key_schema.py`). Solo bdccenter@grupogranauto.mx. Produccion exige ademas `--allow-production`.

    python scripts/activate_reference_protection.py --environment development --catalog <uuid> --step mark
    python scripts/activate_reference_protection.py --environment development --catalog <uuid> --step activate --app-identity <sa> --restarted-at <2026-01-31T14:30:00-07:00> --attest-only-new-version --apply
"""

import datetime
import re
import sys
from pathlib import Path

from _environment import environment_from_argv
from migrate_reference_key_schema import PROJECT, resolve_dataset, token

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.utils.sql_identifiers import reference_control_name  # noqa: E402 - modulo puro (sin configuracion ni clientes)

ACTIVATING, PROTECTED = "ACTIVANDO", "PROTEGIDO"
JOB_WINDOW_HOURS = 24             # un job de consulta no vive mas de 6 h; margen amplio
PROTOCOL_LABEL, PROTOCOL_VALUE = "cm_protocol", "lk2"          # misma etiqueta que app.services.bq_policy (una prueba verifica que no divergen)
SERVICE_ACCOUNT = re.compile(r"[a-z0-9-]+@[a-z0-9.-]+\.gserviceaccount\.com", re.IGNORECASE)
CONTROL_DESCRIPTION = "No eliminar: control de integridad de Catalog Manager"


def _value(argv, name):
    for index, item in enumerate(argv):
        if item == name and index + 1 < len(argv):
            return argv[index + 1]

        if item.startswith(name + "="):
            return item.split("=", 1)[1]

    return None


def control_statement(base: str, scope: str, identifier: str) -> str:
    """Mismo DDL idempotente de una fila que reference_control.create_statement (una prueba verifica que no divergen)."""

    return (
        f"CREATE TABLE IF NOT EXISTS `{base}.{reference_control_name(scope, identifier)}` "
        f"OPTIONS(description = '{CONTROL_DESCRIPTION}', labels = [('purpose', 'cat-lookup-control'), ('cm_ref_scope', '{scope}'), ('cm_ref_id', '{identifier.replace('-', '').lower()}')]) "
        f"AS SELECT '{identifier.lower()}' AS scope_id, 0 AS version, CURRENT_TIMESTAMP() AS updated_at"
    )


def _lock(base: str, scope: str, identifier: str) -> str:
    return (
        f"UPDATE `{base}.{reference_control_name(scope, identifier)}` SET version = version + 1, updated_at = CURRENT_TIMESTAMP() WHERE scope_id = '{identifier.lower()}';\n"
        "IF @@row_count != 1 THEN RAISE USING MESSAGE = 'REFERENCE_CONTROL_MISSING'; END IF;"
    )


def mark_statement(base: str) -> str:
    return f"UPDATE `{base}.catalogos` SET proteccion_estado = '{ACTIVATING}', fecha_actualizacion = CURRENT_TIMESTAMP() WHERE catalogo_id = @catalogo_id AND activo = TRUE AND proteccion_estado IS NULL"


def cancel_statement(base: str) -> str:
    return f"UPDATE `{base}.catalogos` SET proteccion_estado = NULL WHERE catalogo_id = @catalogo_id AND proteccion_estado = '{ACTIVATING}'"


def activation_script(base: str, organization_id: str, catalog_id: str) -> str:
    return (
        "BEGIN TRANSACTION;\n"
        f"{_lock(base, 'organization', organization_id)}\n{_lock(base, 'catalog', catalog_id)}\n"
        f"UPDATE `{base}.catalogos` SET proteccion_estado = '{PROTECTED}' WHERE catalogo_id = @catalogo_id AND activo = TRUE AND proteccion_estado = '{ACTIVATING}';\n"
        "IF @@row_count != 1 THEN RAISE USING MESSAGE = 'REFERENCE_TARGET_INVALID'; END IF;\n"
        "COMMIT TRANSACTION;"
    )


def eligibility_problem(step: str, catalog: dict | None) -> str | None:
    if catalog is None or catalog.get("activo") is not True:
        return "el catalogo no existe o esta inactivo"

    if catalog.get("borrado_solicitado") or catalog.get("borrado_estado"):
        return "el catalogo tiene una eliminacion solicitada o en curso"

    historic = catalog.get("modo_vigencia") == "historico"

    if step != "cancel" and (catalog.get("tipo_catalogo") or "normal") != "normal":
        return "solo catalogos de tipo normal"

    if step != "cancel" and not historic and catalog.get("conserva_bajas") is not True:
        return "un Normal necesita «conservar bajas» antes de protegerse (tarea de Gestion de registros)"

    expected = None if step == "mark" else ACTIVATING

    if catalog.get("proteccion_estado") != expected:
        return f"estado actual {catalog.get('proteccion_estado')!r}; se esperaba {expected!r}"

    return None


def pending_jobs(client, identity: str) -> list[str]:
    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=JOB_WINDOW_HOURS)
    found = []

    for state in ("pending", "running"):
        for job in client.list_jobs(project=PROJECT, all_users=True, state_filter=state, min_creation_time=since):
            if str(getattr(job, "user_email", "") or "").lower() == identity.lower():
                found.append(job.job_id)

    return found


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def parse_restart(value: str | None) -> datetime.datetime | None:
    try:
        moment = datetime.datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None

    return moment if moment.tzinfo is not None else None


def restart_problem(restarted_at: datetime.datetime, marked_at) -> str | None:
    """El reinicio atestiguado es posterior a la marca, no es futuro y cae dentro de la ventana de jobs."""

    if not isinstance(marked_at, datetime.datetime) or marked_at.tzinfo is None:
        return "no se puede leer cuando se marco el catalogo"

    if restarted_at <= marked_at:
        return "el reinicio atestiguado no es posterior a la marca"

    if restarted_at > _now():
        return "el reinicio atestiguado esta en el futuro"

    if restarted_at < _now() - datetime.timedelta(hours=JOB_WINDOW_HOURS):
        return f"el reinicio atestiguado tiene mas de {JOB_WINDOW_HOURS} h; marca y reinicia de nuevo"

    return None


def version_problem(client, identity: str, restarted_at: datetime.datetime) -> str | None:
    """Control POSITIVO (la identidad existe, es visible y la app ya trabajo despues del reinicio) y NEGATIVO (ningun job suyo posterior sin la etiqueta de esta version).
    Los hijos de un script no se evaluan: se evalua su job padre."""

    seen = [
        job for job in client.list_jobs(project=PROJECT, all_users=True, min_creation_time=restarted_at)
        if str(getattr(job, "user_email", "") or "").lower() == identity.lower() and not getattr(job, "parent_job_id", None)
    ]

    if not seen:
        return "no se ve ningun job de esa identidad desde el reinicio (identidad erronea, sin permiso para ver jobs ajenos o sin actividad en la aplicacion)"

    old = [job.job_id for job in seen if (getattr(job, "labels", None) or {}).get(PROTOCOL_LABEL) != PROTOCOL_VALUE]

    if old:
        return f"{len(old)} job(s) de la aplicacion sin la etiqueta de esta version desde el reinicio: sigue activa una instancia anterior o el reinicio es posterior al indicado"

    return None


def _read_catalog(client, base: str, catalog_id: str) -> dict | None:
    from google.cloud import bigquery

    rows = list(client.query(
        f"SELECT organizacion_id, activo, tipo_catalogo, modo_vigencia, conserva_bajas, borrado_solicitado, borrado_estado, proteccion_estado, fecha_actualizacion "
        f"FROM `{base}.catalogos` WHERE catalogo_id = @catalogo_id LIMIT 1",
        job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("catalogo_id", "STRING", catalog_id)]),
    ).result())

    return dict(rows[0].items()) if rows else None


def main(argv=None, client_factory=None) -> list[str]:
    """`client_factory` existe solo para las pruebas (BigQuery simulado). Devuelve las sentencias planificadas."""

    from google.cloud import bigquery

    argv = list(sys.argv if argv is None else argv)
    apply = "--apply" in argv
    environment = environment_from_argv(argv)
    base = f"{PROJECT}.{resolve_dataset(environment, '--allow-production' in argv)}"
    step, catalog_id, identity = _value(argv, "--step"), _value(argv, "--catalog"), _value(argv, "--app-identity")

    if step not in ("mark", "activate", "cancel") or not catalog_id:
        sys.exit("Indica --step mark|activate|cancel y --catalog <uuid>. No se hace nada.")

    reference_control_name("catalog", catalog_id)          # solo UUID canonico antes de componer SQL

    restarted_at = parse_restart(_value(argv, "--restarted-at"))

    if step == "activate":
        if "--attest-only-new-version" not in argv or not identity or restarted_at is None:
            sys.exit("activate exige --app-identity, --restarted-at (ISO 8601 con zona) y --attest-only-new-version (solo quedan instancias de la version nueva). No se hace nada.")

        if not SERVICE_ACCOUNT.fullmatch(identity):
            sys.exit("--app-identity debe ser la cuenta de servicio de la aplicacion (…@….gserviceaccount.com). No se hace nada.")

    if client_factory is None:
        from google.oauth2.credentials import Credentials

        client = bigquery.Client(project=PROJECT, credentials=Credentials(token()))
    else:
        client = client_factory()

    catalog = _read_catalog(client, base, catalog_id)
    problem = eligibility_problem(step, catalog)

    if problem is not None:
        sys.exit(f"No se puede ejecutar {step}: {problem}. No se hace nada.")

    if step == "mark":
        statements = [mark_statement(base)]
    elif step == "cancel":
        statements = [cancel_statement(base)]
    else:
        problem = restart_problem(restarted_at, catalog.get("fecha_actualizacion")) or version_problem(client, identity, restarted_at)

        if problem is not None:
            sys.exit(f"No se puede ejecutar activate: {problem}. No se hace nada.")

        pending = pending_jobs(client, identity)

        if pending:
            sys.exit(f"Hay {len(pending)} job(s) sin terminar de la aplicacion; espera a que terminen. No se hace nada.")

        organization_id = catalog["organizacion_id"]
        statements = [
            control_statement(base, "organization", organization_id), control_statement(base, "catalog", catalog_id), activation_script(base, organization_id, catalog_id),
        ]

    print(f"Entorno: {environment} -> {base}  paso={step} catalogo={catalog_id}")

    for statement in statements:
        print(statement)

    if not apply:
        print("Dry-run: no se ejecuto nada. Agrega --apply.")
        return statements

    config = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("catalogo_id", "STRING", catalog_id)])

    for statement in statements:
        job = client.query(statement, job_config=config if "@catalogo_id" in statement else None)
        job.result()

        if step != "activate" and job.num_dml_affected_rows != 1:
            sys.exit("La fila cambio entre la lectura y la escritura: no se actualizo. Revisa el estado.")

    print("Hecho.")

    return statements


if __name__ == "__main__":
    main()
