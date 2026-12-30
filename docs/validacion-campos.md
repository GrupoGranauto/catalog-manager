# Validación de campos de catálogo

> Límites vigentes: **STRING 120 caracteres** (120 válido, 121 rechazado) e **INT64/NUMERIC 12 dígitos** (12 válido, 13 rechazado). El texto fue 60 hasta el 30-12-2026 (decisión del Owner); los datos existentes no se modifican.

Límites globales de entrada para los **campos dinámicos de un catálogo**:

| Tipo | Límite |
|---|---|
| `STRING` | **120 caracteres** |
| `INT64` | **12 dígitos** |
| `NUMERIC` | **12 dígitos totales** (enteros + decimales) |

BOOL, DATE, DATETIME, TIMESTAMP e IMAGEN conservan sus validaciones actuales. Los alias `INTEGER` y `DECIMAL` **no existen** en la aplicación (los tipos soportados son los de `SQL_TYPES`), así que no se inventan. La regla vive en Catalog Manager: el esquema físico de BigQuery no cambia. No se aplica a tokens, correos del sistema, identificadores internos, rutas, URLs, JSON interno, configuración ni auditoría: solo a los valores de los campos editables de un catálogo.

Se aplica a **alta, edición, importación y API directa**, con una sola función central: `validate_field_value` / `measure` en `backend/app/services/field_limits.py` (constantes `STRING_MAX_LENGTH = 120` y `NUMERIC_MAX_DIGITS = 12`). El frontend repite la misma regla (`frontend/src/lib/fieldLimits.ts`) para avisar antes de enviar, pero el backend es la fuente de verdad: un `curl` con 121 caracteres o 13 dígitos se rechaza igual.

## Cómo se mide

- **Caracteres:** puntos de código Unicode (`len` de Python; `Array.from` en JavaScript), **no bytes**. Un texto más largo se rechaza: no se trunca ni se recorta nunca. `José Pérez` cuenta 10; 120 letras «é» (480 bytes) son válidas; 121 no. No se hace `trim` nuevo: se mide el valor tal como se almacenará (el sistema no recortaba espacios y sigue sin hacerlo).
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

- `El campo "NOMBRE" permite un máximo de 120 caracteres.`
- `El campo "EDAD" permite un máximo de 12 dígitos.` (se dice *dígitos*, no *caracteres*: el signo y el punto no cuentan)

Alta y edición responden **400** con ese texto en `detail`, el mismo contrato de las demás validaciones (`Campo obligatorio faltante: …`). La validación ocurre **antes** de armar o ejecutar cualquier escritura en BigQuery.

## Importación

Las mismas reglas por la misma función. Se conserva la semántica existente: las filas con error se **omiten** y se informan una por una (fila, campo y motivo), las filas válidas se importan, y nunca se trunca nada:

```text
Fila 2: NOMBRE: máximo 120 caracteres
Fila 4: EDAD: máximo 12 dígitos; SUELDO: máximo 12 dígitos
```

Aplica a la importación a un catálogo existente (modos «omitir» y «actualizar») y a la creación de un catálogo desde un archivo (resultado con `errores` y `filas_omitidas`). La previsualización solo lee cabeceras.

## Edición y datos existentes (legacy)

- La **lectura** de datos anteriores al límite sigue permitida: un registro con 150 caracteres se ve, se filtra y se exporta igual. La regla afecta solo a nuevas altas, ediciones e importaciones.
- La edición valida **solo lo que se modifica**. Si el registro conserva un valor legacy fuera de límite en un campo y el usuario edita otro, no se le obliga a corregirlo: el frontend envía únicamente los campos cambiados y el backend no valida un valor que se reenvía idéntico al guardado. Cambiarlo a otro valor fuera de límite sí se rechaza.
- Los datos existentes no se modifican, ni se truncan, ni se actualizan.

## Frontend

- **Texto:** no se puede capturar más del máximo. `clampInput` (`lib/fieldLimits.ts`) se aplica al **valor** del campo en cada cambio (escribir, **pegar** y autocompletar), de modo que el estado del formulario nunca supera 120 caracteres: escribir el 121 no tiene efecto y pegar 200 deja 120. Lo que sobra se quita del texto **insertado** (el que termina en el cursor), no del final del valor: escribir en medio de un valor lleno no borra su último carácter. Se mide en caracteres Unicode, igual que el backend, por eso **no se usa el atributo nativo `maxLength`** (cuenta unidades UTF-16 y rechazaría 120 emoji válidos). Al recortar se avisa con `n / 120 · Máximo 120 caracteres.`; el contador no se pone en rojo en `120 / 120`. Si un valor más largo llegara al estado por otra vía, se muestra el error y el formulario no se envía, y se valida otra vez al enviar. En una edición, un dato anterior al límite no se trunca: solo se impide que crezca. Las funciones aceptan un límite explícito (`maxLength`), por si algún campo llega a tener uno distinto; hoy el límite es global.
- **Carpeta de imágenes (alta de catálogo):** `maxLength` nativo (el nombre es solo ASCII, así que unidades UTF-16 y caracteres coinciden) y el estado también se acota con `clampInput`; el backend sigue siendo la validación definitiva.
- **Número:** `maxLength` no funciona en `<input type="number">`; se cuentan los dígitos con la misma definición, sin bloquear `-` ni `.`, y no se convierte en silencio (no se acepta notación científica; el entero se envía como número exacto).
- Los mensajes son los del backend en forma y texto.
- **Constantes paralelas, no una única fuente:** hoy el límite existe dos veces, `STRING_MAX_LENGTH = 120` en `backend/app/services/field_limits.py` y `STRING_MAX_LENGTH = 120` en `frontend/src/lib/fieldLimits.ts` (y `FOLDER_MAX_LENGTH = 60` en `catalog_folders.py` y `lib/catalogFolder.ts`). No hay metadata ni endpoint que exponga los límites al frontend. **Si se cambia el límite global, hay que actualizar ambos lados** (y sus tests); el backend sigue siendo la validación definitiva y el frontend solo previene el error.

## Campos obligatorios

Vacío significa `null`, `""` o solo espacios. `0` y `false` son valores.

- **Frontend (siempre activo):** el formulario de registros no envía un obligatorio vacío, en alta ni en un campo modificado. Un valor heredado que ya estaba vacío no impide editar los demás campos.
- **Servidor:** `backend/app/services/required_enforcement.py`, gobernado por `REQUIRED_FIELD_ENFORCEMENT` (`off` por omisión, `on`; cualquier otro valor equivale a `off` y deja un aviso sin mostrarlo). Se lee al arrancar y el modo resuelto queda en el log. Con `off` no cambia nada. Con `on` responde **400** (`Campo obligatorio faltante: …` o `Campo obligatorio vacio: …`) en alta, edición, corrección, nueva vigencia y reingreso, antes de escribir.
- **Importación con `on`:** si al archivo le falta la columna de un obligatorio, se omiten y se informan las filas nuevas; las que actualizan no se ven afectadas. Una imagen nunca viene en un archivo: si la foto del catálogo es obligatoria, la vista previa y la importación se rechazan completas con un mensaje claro (D4), con E3 encendida o no.
- **Observación:** `REQUIRED_FIELD_OBSERVATION` es independiente y sigue sin rechazar nada. Orden previsto: observar, revisar lo registrado y después decidir la exigencia en cada entorno.
- **Imágenes (D8, siempre activo):** no se puede crear un campo IMAGEN obligatorio, activar «Obligatorio» en uno existente ni convertir en IMAGEN un campo obligatorio (`image_required_unavailable`; en el lote, `FIELD_IMAGE_REQUIRED_UNAVAILABLE`). Lo ya configurado se conserva y se puede desactivar. Con `IMAGE_OPERATIONS=on` y un catálogo compatible (una sola imagen) se permite activarlo en esa imagen, y no se admite una segunda mientras sea obligatoria. E3 está apagada por omisión y no debe activarse todavía: ver `adr-e3-alta-con-fotografia.md`.

## Captura segura

- **Errores por campo:** `FormField` enlaza el mensaje con el control (`aria-describedby`, `aria-invalid`); al enviar se muestran todos y el foco va al primero. Registros: `DynamicRecordForm`; formularios nativos: `lib/formProblems.ts` y `lib/useFieldProblems.ts`.
- **Cambios sin guardar (D1):** `lib/useUnsavedChanges.ts` y `lib/unsavedChanges.ts`. Con cambios, salir por enlace, Atrás, X, Escape, Cancelar o Cerrar sesión abre «Tienes cambios sin guardar»; al cerrar o recargar la pestaña avisa el navegador. Volver al valor original deja de contar como cambio. Durante un guardado no se puede salir ni editar.
- **Fotografías:** `lib/recordImage.ts` aplica los límites del servidor (JPG, PNG o WEBP; 5 MB; 10 000 px por lado; 30 megapíxeles) y rechaza archivos vacíos o dañados antes de guardar. El servidor sigue siendo la validación definitiva.
- **Guardado:** la lista confirma «Registro guardado.» o «Cambios guardados.»; una respuesta de error sin JSON muestra un mensaje propio.

## Pendiente (fuera de esta fase)

Límites por campo configurables, dominios por organización, logos y rediseño visual.
