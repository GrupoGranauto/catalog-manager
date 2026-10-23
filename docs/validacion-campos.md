# Validación de campos de catálogo

> Límites vigentes: **STRING 60 caracteres** (60 válido, 61 rechazado) e **INT64/NUMERIC 12 dígitos** (12 válido, 13 rechazado). Antes eran 120 y 15; los datos existentes no se modifican.

Límites globales de entrada para los **campos dinámicos de un catálogo**:

| Tipo | Límite |
|---|---|
| `STRING` | **60 caracteres** |
| `INT64` | **12 dígitos** |
| `NUMERIC` | **12 dígitos totales** (enteros + decimales) |

BOOL, DATE, DATETIME, TIMESTAMP e IMAGEN conservan sus validaciones actuales. Los alias `INTEGER` y `DECIMAL` **no existen** en la aplicación (los tipos soportados son los de `SQL_TYPES`), así que no se inventan. La regla vive en Catalog Manager: el esquema físico de BigQuery no cambia. No se aplica a tokens, correos del sistema, identificadores internos, rutas, URLs, JSON interno, configuración ni auditoría: solo a los valores de los campos editables de un catálogo.

Se aplica a **alta, edición, importación y API directa**, con una sola función central: `validate_field_value` / `measure` en `backend/app/services/field_limits.py` (constantes `STRING_MAX_LENGTH = 60` y `NUMERIC_MAX_DIGITS = 12`). El frontend repite la misma regla (`frontend/src/lib/fieldLimits.ts`) para avisar antes de enviar, pero el backend es la fuente de verdad: un `curl` con 61 caracteres o 13 dígitos se rechaza igual.

## Cómo se mide

- **Caracteres:** puntos de código Unicode (`len` de Python; `Array.from` en JavaScript), **no bytes**. Un texto más largo se rechaza: no se trunca ni se recorta nunca. `José Pérez` cuenta 10; 60 letras «é» (120 bytes) son válidas; 61 no. No se hace `trim` nuevo: se mide el valor tal como se almacenará (el sistema no recortaba espacios y sigue sin hacerlo).
- **Dígitos:** del valor numérico canónico. El signo (`-`) y el punto decimal **no cuentan**. Los **ceros a la izquierda** de la parte entera no cuentan (el valor guardado no los conserva: `000000000001` es el número 1, 1 dígito); los decimales escritos sí, ceros finales incluidos (`1.50` = 3 dígitos).

| Valor | Dígitos | Resultado |
|---|---:|---|
| `0` · `-1` | 0 · 1 | válido |
| `123456789012` · `-123456789012` | 12 | válido |
| `1234567890123` | 13 | rechazado |
| `123.45` · `-123.45` | 5 | válido |
| `1234567890.12` · `-1234567890.12` | 12 | válido |
| `12345678901.12` | 13 | rechazado |
| `123456789012.34` | 14 | rechazado |
| `0.05` | 2 | válido |

- **Notación científica:** la API y la importación **ya aceptaban** `1e3` (los archivos de Excel la usan); se conserva, pero el conteo se hace sobre el valor **expandido** sin expandirlo en memoria: `1e999` tiene 1000 dígitos y se rechaza. La interfaz manual **no** acepta notación científica (en un entero, `parseInt("1e3")` enviaba antes un `1` sin avisar).
- **No finitos** (`NaN`, `Infinity`): no se miden aquí; siguen su camino anterior.
- **Nulos y vacíos:** el límite no cambia la obligatoriedad. Un campo opcional con `null` sigue permitido y uno obligatorio sigue exigiéndose (la obligatoriedad se comprueba antes y por separado).

## Errores

Mensajes funcionales, sin valor, esquema, SQL, tabla ni dataset; el valor completo nunca se devuelve ni se registra (el log técnico lleva solo `campo` y `medida`):

- `El campo "NOMBRE" permite un máximo de 60 caracteres.`
- `El campo "EDAD" permite un máximo de 12 dígitos.` (se dice *dígitos*, no *caracteres*: el signo y el punto no cuentan)

Alta y edición responden **400** con ese texto en `detail`, el mismo contrato de las demás validaciones (`Campo obligatorio faltante: …`). La validación ocurre **antes** de armar o ejecutar cualquier escritura en BigQuery.

## Importación

Las mismas reglas por la misma función. Se conserva la semántica existente: las filas con error se **omiten** y se informan una por una (fila, campo y motivo), las filas válidas se importan, y nunca se trunca nada:

```text
Fila 2: NOMBRE: máximo 60 caracteres
Fila 4: EDAD: máximo 12 dígitos; SUELDO: máximo 12 dígitos
```

Aplica a la importación a un catálogo existente (modos «omitir» y «actualizar») y a la creación de un catálogo desde un archivo (resultado con `errores` y `filas_omitidas`). La previsualización solo lee cabeceras.

## Edición y datos existentes (legacy)

- La **lectura** de datos anteriores al límite sigue permitida: un registro con 150 caracteres se ve, se filtra y se exporta igual. La regla afecta solo a nuevas altas, ediciones e importaciones.
- La edición valida **solo lo que se modifica**. Si el registro conserva un valor legacy fuera de límite en un campo y el usuario edita otro, no se le obliga a corregirlo: el frontend envía únicamente los campos cambiados y el backend no valida un valor que se reenvía idéntico al guardado. Cambiarlo a otro valor fuera de límite sí se rechaza.
- Los datos existentes no se modifican, ni se truncan, ni se actualizan.

## Frontend

- **Texto:** contador `n / 60` y mensaje; el formulario no se envía mientras haya un campo fuera de límite. No se usa `maxLength` porque el navegador **truncaría en silencio** un texto pegado; la validación se hace sobre el valor del campo (escribir, **pegar** y autocompletar) y de nuevo al enviar.
- **Número:** `maxLength` no funciona en `<input type="number">`; se cuentan los dígitos con la misma definición, sin bloquear `-` ni `.`, y no se convierte en silencio (no se acepta notación científica; el entero se envía como número exacto).
- Los mensajes son los del backend en forma y texto.

## Pendiente (fuera de esta fase)

Límites por campo configurables, dominios por organización, logos y rediseño visual.
