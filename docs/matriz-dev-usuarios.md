# Matriz de validación: usuarios, perfil, autenticación, fotografías y filtros

Versión resumida para el repositorio. Resultados con datos sintéticos en un entorno de desarrollo y con el emulador de autenticación; omite cuentas, proyectos, presupuestos y consumos del entorno. Ver [ADR](adr-usuarios-identidad.md) y [guía de QA de autenticación](firebase-qa.md).

## Resultado

- Matriz principal (A y B): todas las comprobaciones aprobadas con la API real contra el entorno de desarrollo; sin defectos de producto.
- Cierre complementario (D1–D4): aprobado tras corregir un defecto: al cambiar de cuenta en el mismo navegador con un catálogo abierto, el último filtro de la primera cuenta se guardaba como vista de la segunda. Corregido con prueba y revalidado en pantalla.
- Emulador de autenticación (E1–E8): aprobado con sustitutos; **no sustituye la validación con proveedores reales**.
- Sin residuos: los datos sintéticos se eliminaron y la auditoría se conserva.

No comprobado en esa ejecución y cubierto por pruebas locales: vencimiento de fotografías por espera real, importación en pantalla contra el entorno y borrado con fotos y filtros guardados.

## Tablas que requieren migración

| Tabla | Para qué |
|---|---|
| `usuario_perfil` | perfil, nombre de usuario, foto y solicitud de eliminación |
| `puestos` | catálogo de puestos |
| `usuario_vista` | último filtro |

Script: `scripts/migrate_user_profile.py` (solo `CREATE TABLE IF NOT EXISTS`). Los filtros guardados usan `scripts/migrate_saved_filters.py`. Sin las tablas, las funciones se anuncian como no disponibles y el resto funciona como antes.

## Tanda A

| ID | Caso | Esperado |
|---|---|---|
| A1 | Identidad autorizada, no autorizada e inactiva contra la API | Entra / acceso denegado |
| A2 | Puestos: agregar, duplicado, renombrar, dar de baja, reactivar | Duplicado rechazado; el de baja no se ofrece |
| A3 | Alta con nombre de usuario, puesto, foto y acceso | Todo guardado; usuario repetido rechazado sin escribir |
| A4 | ADMIN cambia datos y rol de un EDITOR compartido | Aviso global, aplica a todas y audita |
| A5 | Mi perfil: nombre, foto, reemplazar, restaurar, quitar | Rol no visible; actual y anterior |
| A6 | Pedir la foto sin identidad y con la de otra persona | 401 / solo la propia |
| A7 | Cambiar de cuenta en el mismo navegador | No aparece la foto ni el filtro de la cuenta anterior |
| A8 | Filtro: recuperarlo en otro navegador antes y después de 1 h, y «Restablecer» | Se recupera / predeterminado / solo ese catálogo |
| A9 | Regresión: catálogos, registros, importación y exportación | Sin cambios |
| A10 | Alta sin cada dato obligatorio; sin teléfono; sin fotografía | No permite / permite / permite (la foto se agrega después) |
| A11 | Exportación rápida con predeterminado fijado y filtro personal distinto; como VIEWER | Excel con el predeterminado; sin historial |
| A12 | ADMIN sobre EDITOR, VIEWER, SUPER_ADMIN y sí mismo, por pantalla y API | Solo EDITOR y VIEWER / 403 |
| A13 | Desactivar con una sesión abierta | La siguiente petición se rechaza en todas sus organizaciones |
| A14 | Solicitar eliminación; aprobar como ADMIN y como SUPER_ADMIN; rechazar | 403 / elimina accesos, preferencias y perfil; auditoría conservada |
| A15 | Foto de otra persona: administrador autorizado, ADMIN ajeno y sin sesión | Se ve / 403 / 401 |
| A16 | ADMIN sobre otro ADMIN: cambiar rol, quitar organización, desactivar, eliminar | 403 sin cambios; botones no ofrecidos; SUPER_ADMIN sí puede degradar |
| A17 | ADMIN reactiva un EDITOR y un VIEWER compartidos | Activo en todas; mismas organizaciones, catálogos y permisos; evento `USER_REACTIVATED` |
| A18 | Reactivar un ADMIN o a alguien de otra organización; con eliminación pendiente | 403 / 409 hasta que SUPER_ADMIN la resuelva |
| A19 | EDITOR con algunos catálogos: desactivar, reactivar, agregar y quitar uno desde Accesos | Solo los asignados; nunca se conceden todos |

## Tanda B: operación

| ID | Caso | Esperado |
|---|---|---|
| B1 | Purga de fotografías, simulación y aplicación sobre el sustituto | Cuenta y elimina solo anteriores vencidas |
| B2 | Almacenamiento de fotos no disponible al subir | 503, sin referencia guardada |

## Cierre complementario

| ID | Caso | Resultado |
|---|---|---|
| D1 | Pantallas: listado, accesos, perfil, catálogo, filtros, exportación rápida, cambio de cuenta | Aprobado tras corregir el defecto indicado |
| D2 | Foto de otra persona vista por su ADMIN y por SUPER_ADMIN | Aprobado |
| D3 | Importar un archivo pequeño; crear y editar un registro | Aprobado; VIEWER sin escritura; auditado |
| D4 | Eliminar a alguien con foto y filtros guardados | Aprobado; sin residuos; auditoría intacta |

## E1–E8 con el emulador

| ID | Resultado emulado |
|---|---|
| E1 | SUPER_ADMIN entra; no registrado y dominio ajeno 403; token sin firma que dice ser del proyecto real 401 |
| E2 | La sesión abierta recibe 403 al desactivar y vuelve al reactivar |
| E3 | Alta con contraseña; sin verificar no entra; entra por correo y por usuario; 429 tras los intentos |
| E4 | Recuperar, cambiar contraseña y cambiar correo conservando la persona; dominio no permitido y correo ajeno rechazados |
| E5 | Teléfono vinculado a la misma identidad; número de otra cuenta y sin registro rechazados |
| E6 | Microsoft sin verificar 401; vinculado, la misma identidad sin duplicar |
| E7 | Al aprobar desaparece la cuenta; sin acceso al proveedor 503 y nada se borra |
| E8 | Sin violaciones de CSP ni errores de JavaScript; ninguna petición al servicio de identidad real |

Observación previa sin cambios: tras cambiar el correo, el token anterior siguió respondiendo 200 por la caché de usuario (60 s); la revocación de tokens está en modo `observe`.

## Pendiente de validación con servicios reales

Ingreso real con Google y Microsoft, SMS y correos reales, sesión real revocada, permisos de la cuenta de servicio sobre el proveedor, escritura en el almacenamiento de fotos desde el servidor y borrado de la identidad real. Se validan fuera del repositorio con cuentas de prueba.
