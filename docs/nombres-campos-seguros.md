# Nombres de campos seguros e identificadores SQL (A-29)

Regla única: **los identificadores se validan con una gramática estricta y se citan siempre; los valores van siempre como parámetros de BigQuery.**
BigQuery no admite parámetros para proyecto, dataset, tabla ni columna, así que esas partes solo pueden salir de metadata del servidor y de
`backend/app/utils/sql_identifiers.py`, el único lugar donde viven las reglas.

## Inventario de SQL dinámico

| Lugar | Parte dinámica | Origen | Tipo | Protección |
|---|---|---|---|---|
| `catalog_service._table_ref`, `validate_identifier` | proyecto, dataset, tabla | metadata del servidor (`catalogos`, `organizaciones`) | identificador | cada componente se valida por separado (`[A-Za-z0-9_-]`), nunca el texto completo; se cita con `` ` `` |
| `create_physical_table` (CREATE / ALTER) | nombre de columna | `catalogos_campos` | identificador | `quote_column`, rechazo de reservados, tipo por allowlist (`sql_type`) |
| `create_record` (INSERT) | columnas | esquema del catálogo; claves no declaradas dan 400 | identificador | `quote_column`; parámetros `field_<posición>` (el nombre del campo no entra en el nombre del parámetro) |
| `update_record` (UPDATE) | columnas del SET | esquema del catálogo (`allowed_fields`) | identificador | `quote_column`, parámetros posicionales |
| `update_image_field`, `update_image_filename` | columna IMAGEN | esquema del catálogo | identificador | `quote_column` |
| `record_filters` (búsqueda, filtros, claves) | columnas | esquema del catálogo | identificador | `column()` delega en `quote_column`; valores como parámetros (`@q1`, `@q2`…) |
| `catalog_import_service` (INSERT, UPDATE, búsqueda de claves) | columnas | esquema del catálogo; las cabeceras del archivo NO llegan al SQL | identificador | `quote_column`; parámetros posicionales |
| `create_catalog_field`, `create_catalog` (INSERT de metadata) | nombre del campo | cliente | **valor** | parámetro `@nombre_campo`; además `validate_new_field_name` |
| todas las cláusulas `ORDER BY` | — | texto fijo del servidor | — | no existe orden dirigido por el cliente (hay una prueba que lo vigila) |
| operadores de filtro | — | estructurados (`from/to`, `min/max`, `value`, `values`) | — | el cliente no puede enviar un operador |

## Política de nombres de campos NUEVOS

- Se aplica al crear campo, crear catálogo (campo de nombre de imagen) y al importar desde archivo.
- Gramática: `[A-Za-z][A-Za-z0-9_]{0,63}` (ASCII, empieza con letra, máximo 64).
- Sin distinguir mayúsculas para duplicados y reservados (BigQuery tampoco las distingue): `Campo`, `campo` y `CAMPO` son el mismo campo.
- No se corrige en silencio: se rechaza con 400.

| Situación | HTTP | Mensaje |
|---|---|---|
| Nombre con caracteres no permitidos, vacío, demasiado largo o no texto | 400 | `El nombre del campo no es válido: use solo letras, números y guion bajo, empiece con una letra y no pase de 64 caracteres.` |
| Nombre reservado | 400 | `El nombre del campo está reservado.` |
| Nombre ya existente en el catálogo (sin distinguir mayúsculas) | 409 | `Ya existe un campo con el nombre '…' en este catalogo` |
| Tipo fuera de la allowlist | 400 | `Tipo no soportado: …` |

El rechazo ocurre antes de cualquier llamada a BigQuery. En `create_catalog`, el campo de nombre de imagen se valida **antes** del INSERT del
catálogo (antes quedaba un catálogo huérfano si el nombre era inválido).

## Nombres reservados (derivados del código real)

- Columnas internas que Catalog Manager crea y usa en toda tabla: `registro_id`, `fecha_creacion`, `fecha_actualizacion`, `creado_por`, `actualizado_por`.
- Pseudocolumnas y nombres especiales de BigQuery: `_PARTITIONTIME`, `_PARTITIONDATE`, `_TABLE_SUFFIX`, `_FILE_NAME`, `_ROW_TIMESTAMP`, `_CHANGE_TYPE`,
  `_CHANGE_SEQUENCE_NUMBER`, `_CHANGE_TIMESTAMP`. Ya quedan fuera por la gramática (empiezan con `_`); se listan además por defensa en profundidad.
- `ID` **no** es reservado: es un campo de negocio existente. La columna interna es `registro_id`.
- Las palabras clave de SQL (`SELECT`, `FROM`…) no se bloquean: toda columna se cita con comillas invertidas y la gramática no permite cerrar el identificador.

`create_physical_table` también rechaza un campo heredado que choque con una columna interna, antes de crear la tabla.

## Datos legacy

- Los campos existentes se pueden listar, leer, actualizar y exportar con la regla de operación anterior (`[A-Za-z0-9_-]`); **no se renombran ni se ejecutan ALTER**.
- Inventario real de `catalogos_campos` (solo metadata, 2026-10-22): `ID`, `AGENCIA`, `TELEFONO`, `CAPTURISTA`, `EMAIL`, `FOTO`, `CAPTURISTA__IMG`, `CAPTURISTA_IMG`,
  `NOMBRE`, `NUM_EMPLEADO`, `APV_IMG`, `APV_R`, `ACTIVO`, `AGENCIA_R_M`, `fandi_img`, `EDAD`, `FECHA_NACIMIENTO`, `ASESOR_IMG`. Todos cumplen la política nueva y ninguno es reservado.
- Un campo legacy con guion se cita (`` `campo-viejo` ``) y funciona; ese patrón ya no se puede crear.

## Importación y exportación

- `sanitize_field_name` solo propone nombres: mayúsculas, caracteres no permitidos a `_`, prefijo `CAMPO_` si no empieza con letra, máximo 64, y sufijo `_N` si choca con otro nombre
  **o con un reservado** (`registro_id` → `REGISTRO_ID_2`). El resultado vuelve a pasar por `validate_new_field_name`.
- Las cabeceras del archivo nunca se concatenan al SQL: se usan los nombres del esquema del catálogo, citados.
- Un valor como `Robert'); DROP TABLE students;--` es un dato normal: va como parámetro y no se bloquea.
- La exportación no construye SQL con texto del cliente: el parámetro `columns` solo elige entre los campos del esquema del catálogo (comparados sin distinguir mayúsculas).

## Campos auxiliares de IMAGEN

`FOTO` (o `FOTO_IMAGEN` si el campo de nombre es `FOTO`), `APV_IMG`, `fandi_img`… son campos normales del catálogo: participan en la detección de duplicados sin distinguir
mayúsculas (`foto` choca con `FOTO`, 409) y la importación les asigna un nombre libre.

## Cambios en GCP

Ninguno. No se renombraron columnas ni se ejecutaron ALTER.

## Pruebas

`backend/tests/test_sql_identifiers.py`: cadenas de inyección (`` x`; DROP TABLE foo; -- ``, `x' OR '1'='1`, `x); DELETE FROM foo WHERE (`, `x -- comment`, `x/*comment*/`,
saltos de línea, `project.dataset.table`, `../x`, `\x00`, comillas invertidas), reservados en todas las combinaciones de mayúsculas, duplicados `Campo`/`campo`/`CAMPO`, colisión con
IMAGEN, valores como parámetros, ausencia de `ORDER BY` dirigido por el cliente, tipos por allowlist y cero llamadas a BigQuery ante entrada inválida.
Se actualizaron cuatro pruebas existentes que esperaban SQL sin comillas.

Fuera de alcance: `npm audit` (sin tocar), A-30 en adelante.
