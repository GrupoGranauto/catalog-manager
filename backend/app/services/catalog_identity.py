"""Unicidad ATOMICA de la identidad de un catalogo (crear / reactivar). Contrato: docs/catalog-identity-uniqueness.md

CLAVE DE UNICIDAD (lo que NO puede existir dos veces):
  K1 nombre   = (organizacion_id, LOWER(nombre))                              entre catalogos ACTIVOS
  K2 tabla    = (organizacion_id, LOWER(tabla_bigquery))                      entre catalogos ACTIVOS
  K3 fisica   = (proyecto_bigquery, dataset_bigquery, LOWER(tabla_bigquery))  entre TODAS las filas de `catalogos` (activas o inactivas, de cualquier organizacion, con o sin eliminacion pendiente)
K1 y K2 son la regla que ya existia (solo que comprobada sin atomicidad). K3 es nueva: dos filas de metadata no pueden apuntar a la MISMA tabla fisica (un catalogo inactivo conserva su
tabla; uno con eliminacion pendiente o en curso sigue ocupandola hasta que su fila principal se borra, al FINAL de la eliminacion).

MECANISMO: una TRANSACCION de BigQuery (un solo job de script) cuyo primer paso es un UPDATE de la fila REAL de `catalog_identity_control`. Es el mismo patron validado en DEV para las altas
de campos (docs/catalog-field-batch-concurrency-dev-test.md): BigQuery aborta una transaccion que intenta modificar esa tabla despues de que otra la modifico (instantanea antigua) o mientras
otra la esta modificando. Un `INSERT ... WHERE NOT EXISTS`, un MERGE que solo inserta y un `DELETE ... WHERE FALSE` NO sirven (los INSERT concurrentes no entran en conflicto): estan refutados
en esa misma prueba. No hay candado en memoria, ni estado compartido del proceso: la garantia vive en BigQuery y vale para varios workers e instancias.

Orden OBLIGATORIO del script: CONTROL -> (COMPROBAR K1, K2, K3 + INSERTAR en una sola sentencia) -> COMMIT. Cualquier fallo (incluidos los RAISE) revierte la transaccion: nada queda a medias en la metadata.
"""

from fastapi import HTTPException

IDENTITY_CONTROL_TABLE = "catalog_identity_control"
IDENTITY_SCOPE = "catalogs"                       # fila unica de control (los conflictos de BigQuery son por TABLA, asi que una sola fila basta y sirve a K3 entre organizaciones)

# Marcas de los RAISE del script (se reconocen en el mensaje del error de BigQuery).
NAME_EXISTS_MARK = "CATALOG_NAME_EXISTS"
TABLE_EXISTS_MARK = "CATALOG_TABLE_EXISTS"
PHYSICAL_TAKEN_MARK = "CATALOG_PHYSICAL_TABLE_TAKEN"
CONTROL_MISSING_MARK = "CATALOG_IDENTITY_CONTROL_MISSING"
INSERT_ROWS_MARK = "CATALOG_IDENTITY_ROWS"
NOT_REACTIVATABLE_MARK = "CATALOG_NOT_REACTIVATABLE"

# Codigos estables hacia el cliente (409 salvo CONTROL_MISSING).
CODE_NAME_EXISTS = NAME_EXISTS_MARK
CODE_TABLE_EXISTS = TABLE_EXISTS_MARK
CODE_PHYSICAL_TAKEN = PHYSICAL_TAKEN_MARK
CODE_BUSY = "CATALOG_CREATION_BUSY"
CODE_CONTROL_MISSING = CONTROL_MISSING_MARK

MSG_BUSY = "Otra operacion sobre los catalogos esta en curso. Intenta de nuevo en unos segundos."
MSG_PHYSICAL_TAKEN = "Ya existe un catalogo usando esa tabla en el dataset de destino"
MSG_CONTROL_MISSING = "No se pudo completar la operacion. Intenta de nuevo mas tarde."

STATUS = {CODE_NAME_EXISTS: 409, CODE_TABLE_EXISTS: 409, CODE_PHYSICAL_TAKEN: 409, CODE_BUSY: 409, CODE_CONTROL_MISSING: 500}

# Errores de BigQuery que significan «otra transaccion modifico (o modifica) la tabla de control»: la transaccion ya se revirtio y se puede reintentar.
_SERIALIZATION_MARKERS = ("concurrent update against table", "could not serialize access to table", "transaction is aborted", "too many dml statements outstanding")


class CatalogIdentityConflict(HTTPException):
    """Rechazo estable de la identidad de un catalogo: `detail = {code, message}` (mismo formato que los demas rechazos con codigo). 409, salvo control ausente (500)."""

    def __init__(self, code: str, message: str):
        super().__init__(status_code=STATUS.get(code, 409), detail={"code": code, "message": message})
        self.code = code


def message_for(code: str, nombre: str | None = None, tabla: str | None = None) -> str:
    """Mensajes de usuario. Los de nombre y tabla son los mismos de siempre; el de la tabla fisica no nombra la organizacion ni el catalogo que la ocupa."""

    if code == CODE_NAME_EXISTS:
        return f"Ya existe un catalogo con el nombre '{nombre}' en esta organizacion"

    if code == CODE_TABLE_EXISTS:
        return f"Ya existe un catalogo usando la tabla '{tabla}' en esta organizacion"

    if code == CODE_PHYSICAL_TAKEN:
        return MSG_PHYSICAL_TAKEN

    if code == CODE_CONTROL_MISSING:
        return MSG_CONTROL_MISSING

    return MSG_BUSY


def conflict(code: str, nombre: str | None = None, tabla: str | None = None) -> CatalogIdentityConflict:
    return CatalogIdentityConflict(code, message_for(code, nombre, tabla))


def code_from_error(error: Exception) -> str | None:
    """Codigo de identidad que lleva el mensaje de un error de BigQuery (nuestro RAISE), o None."""

    text = str(error).lower()

    for mark in (NAME_EXISTS_MARK, TABLE_EXISTS_MARK, PHYSICAL_TAKEN_MARK, CONTROL_MISSING_MARK):
        if mark.lower() in text:
            return mark

    return None


def is_serialization_abort(error: Exception) -> bool:
    """True si BigQuery aborto la transaccion por una modificacion concurrente de la tabla de control (nada escrito; se puede volver a intentar)."""

    text = str(error).lower()

    return any(marker in text for marker in _SERIALIZATION_MARKERS)


# --- SQL --------------------------------------------------------------------------------------------------------------------------------


def control_step(base: str) -> str:
    """Primer paso de TODA transaccion de identidad: UPDATE de la fila REAL de control (exige exactamente una; si falta NO se inserta nada y no se crea de forma perezosa)."""

    return f"""
          UPDATE `{base}.{IDENTITY_CONTROL_TABLE}` SET version = version + 1, updated_at = CURRENT_TIMESTAMP() WHERE scope = '{IDENTITY_SCOPE}';

          IF @@row_count != 1 THEN
            RAISE USING MESSAGE = '{CONTROL_MISSING_MARK}';
          END IF;
"""


def precheck_sql(base: str) -> str:
    """Lectura RAPIDA y NO autoritativa (antes de tocar el FTPS y para cortar a los perdedores): devuelve las filas que chocan con K1, K2 o K3. La garantia es el script, no esta lectura."""

    return f"""
    SELECT organizacion_id, nombre, tabla_bigquery, proyecto_bigquery, dataset_bigquery, activo
    FROM `{base}.catalogos`
    WHERE (
            organizacion_id = @organizacion_id
            AND activo = TRUE
            AND (LOWER(nombre) = LOWER(@nombre) OR LOWER(tabla_bigquery) = LOWER(@tabla_bigquery))
          )
       OR (
            proyecto_bigquery = @proyecto_bigquery
            AND dataset_bigquery = @dataset_bigquery
            AND LOWER(tabla_bigquery) = LOWER(@tabla_bigquery)
          )
    """


def classify_precheck_rows(rows: list[dict], organization_id: str, nombre: str, tabla: str, project: str, dataset: str) -> str | None:
    """Primer choque en el orden K1, K2, K3 (el mismo orden del script)."""

    def same(value, other):
        return isinstance(value, str) and value.lower() == other.lower()

    own_active = [row for row in rows if row.get("organizacion_id") == organization_id and row.get("activo") is True]

    if any(same(row.get("nombre"), nombre) for row in own_active):
        return CODE_NAME_EXISTS

    if any(same(row.get("tabla_bigquery"), tabla) for row in own_active):
        return CODE_TABLE_EXISTS

    if any(row.get("proyecto_bigquery") == project and row.get("dataset_bigquery") == dataset and same(row.get("tabla_bigquery"), tabla) for row in rows):
        return CODE_PHYSICAL_TAKEN

    return None


def identity_predicate() -> str:
    """Condicion SQL de «esta identidad choca» (K1 o K2 o K3) sobre `catalogos`, con los parametros del alta."""

    return (
        "(organizacion_id = @organizacion_id AND activo = TRUE AND (LOWER(nombre) = LOWER(@nombre) OR LOWER(tabla_bigquery) = LOWER(@tabla_bigquery)))"
        " OR (proyecto_bigquery = @proyecto_bigquery AND dataset_bigquery = @dataset_bigquery AND LOWER(tabla_bigquery) = LOWER(@tabla_bigquery))"
    )


def classify_sql(base: str) -> str:
    """Solo en el camino de CONFLICTO (el INSERT no inserto nada): que clave choco, en el orden K1, K2, K3. Corre en la misma transaccion, sobre la misma instantanea."""

    return f"""
            SELECT CASE
              WHEN LOGICAL_OR(organizacion_id = @organizacion_id AND activo = TRUE AND LOWER(nombre) = LOWER(@nombre)) THEN '{NAME_EXISTS_MARK}'
              WHEN LOGICAL_OR(organizacion_id = @organizacion_id AND activo = TRUE AND LOWER(tabla_bigquery) = LOWER(@tabla_bigquery)) THEN '{TABLE_EXISTS_MARK}'
              WHEN LOGICAL_OR(proyecto_bigquery = @proyecto_bigquery AND dataset_bigquery = @dataset_bigquery AND LOWER(tabla_bigquery) = LOWER(@tabla_bigquery)) THEN '{PHYSICAL_TAKEN_MARK}'
            END
            FROM `{base}.catalogos`
            WHERE {identity_predicate()}
"""


def creation_script(base: str, control_insert_sql: str, catalog_columns: str, catalog_values: str) -> str:
    """BEGIN -> CONTROL -> fila de control de campos -> `INSERT ... SELECT ... WHERE NOT EXISTS (K1 o K2 o K3)` -> si no inserto (choque) clasificar y RAISE -> COMMIT.

    La comprobacion y la insercion son UNA sola sentencia, ya con el control tomado (menos trabajo dentro de la seccion critica: el choque solo cuesta una consulta extra, en su propio camino)."""

    return f"""
          DECLARE conflict STRING;

          BEGIN TRANSACTION;

          -- 1) CONTROL de identidad (UPDATE de una fila REAL; exige exactamente una).
          {control_step(base).strip()}

          -- 2) Fila de control de campos del catalogo (la principal va DESPUES; todo se revierte junto).
          {control_insert_sql.strip()};

          -- 3) COMPROBAR + INSERTAR en una sola sentencia: solo inserta si ninguna clave (K1 nombre, K2 tabla, K3 tabla fisica) esta tomada.
          INSERT INTO `{base}.catalogos` ({catalog_columns.strip()})
          SELECT {catalog_values.strip()}
          FROM (SELECT 1)
          WHERE NOT EXISTS (SELECT 1 FROM `{base}.catalogos` WHERE {identity_predicate()});

          IF @@row_count != 1 THEN
            SET conflict = ({classify_sql(base).strip()});
            RAISE USING MESSAGE = IFNULL(conflict, '{INSERT_ROWS_MARK}');
          END IF;

          COMMIT TRANSACTION;
        """


def reactivation_script(base: str) -> str:
    """Reactivar un catalogo: CONTROL -> el nombre y la tabla del catalogo a reactivar no pueden estar ya en uso por OTRO catalogo ACTIVO de su organizacion -> UPDATE -> COMMIT."""

    return f"""
          BEGIN TRANSACTION;

          {control_step(base).strip()}

          IF EXISTS (
            SELECT 1 FROM `{base}.catalogos` t JOIN `{base}.catalogos` o
              ON o.organizacion_id = t.organizacion_id AND o.catalogo_id != t.catalogo_id AND o.activo = TRUE
            WHERE t.catalogo_id = @catalogo_id AND LOWER(o.nombre) = LOWER(t.nombre)
          ) THEN
            RAISE USING MESSAGE = '{NAME_EXISTS_MARK}';
          END IF;

          IF EXISTS (
            SELECT 1 FROM `{base}.catalogos` t JOIN `{base}.catalogos` o
              ON o.organizacion_id = t.organizacion_id AND o.catalogo_id != t.catalogo_id AND o.activo = TRUE
            WHERE t.catalogo_id = @catalogo_id AND LOWER(o.tabla_bigquery) = LOWER(t.tabla_bigquery)
          ) THEN
            RAISE USING MESSAGE = '{TABLE_EXISTS_MARK}';
          END IF;

          UPDATE `{base}.catalogos`
          SET activo = TRUE, borrado_solicitado = FALSE, borrado_solicitado_por = NULL, fecha_actualizacion = CURRENT_TIMESTAMP()
          WHERE catalogo_id = @catalogo_id AND activo = FALSE AND borrado_estado IS NULL;

          IF @@row_count != 1 THEN
            RAISE USING MESSAGE = '{NOT_REACTIVATABLE_MARK}';
          END IF;

          COMMIT TRANSACTION;
        """
