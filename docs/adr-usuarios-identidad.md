# ADR: usuarios, identidad, fotografías privadas y último filtro

Estado: implementado y probado en entornos de desarrollo con datos sintéticos. Versión resumida para el repositorio: omite datos operativos del entorno (cuentas, proyectos, rutas y presupuestos). Casos de validación: [matriz de validación](matriz-dev-usuarios.md).

## Decisiones

| Tema | Decisión |
|---|---|
| Identidad | Un usuario por correo en `usuarios` (único global). Nombre de usuario único (3 a 32 caracteres: `a-z 0-9 . _ -`); un puesto; al menos una organización (SUPER_ADMIN accede a todas). |
| Alta | Obligatorios: nombre, nombre de usuario, puesto, organización y, si el método está encendido, contraseña inicial. Opcionales: teléfono y fotografía (se puede agregar después desde la ficha de la persona). Se exige cuando la tabla del perfil ya existe; sin ella, el alta funciona como antes. |
| Rol | VIEWER, EDITOR, ADMIN o SUPER_ADMIN; **uno por persona**. Cambiarlo aplica a todas sus organizaciones y deja un evento por organización. |
| Jerarquía | ADMIN modifica datos globales y el rol de usuarios compartidos con alguna de sus organizaciones, con aviso de alcance global. **Solo SUPER_ADMIN cambia el rol de un ADMIN** y solo SUPER_ADMIN le quita organizaciones; la renuncia propia a una organización sigue permitida y protegida por la regla del último ADMIN. ADMIN edita los datos de otro ADMIN. Nunca actúa sobre SUPER_ADMIN. Se aplica en la API (`ADMIN_ROLE_PROTECTED`) y se refleja en las pantallas. |
| Reactivación | Global. ADMIN: EDITOR y VIEWER de cualquiera de sus organizaciones. SUPER_ADMIN: cualquiera menos a sí mismo. Solo vuelve a activar la cuenta: conserva organizaciones, catálogos y permisos. Con eliminación pendiente se rechaza (`DELETION_PENDING`). Audita `USER_REACTIVATED`. |
| Catálogos | Asignación individual existente, sin cambios: reactivar o editar no concede catálogos; se administran desde Accesos. |
| Desactivación | Global. ADMIN: solo EDITOR y VIEWER de sus organizaciones; nunca ADMIN, SUPER_ADMIN ni su propia cuenta. SUPER_ADMIN: cualquiera menos a sí mismo; siempre queda un SUPER_ADMIN activo y se confirma el último ADMIN de una organización. Bloquea también las sesiones abiertas. |
| Eliminación | Solicitar desactiva al instante y queda pendiente. Solo un SUPER_ADMIN aprueba, **siempre uno distinto de quien solicitó** (ver «Eliminación definitiva»). Borra primero la identidad externa y después fotografías, accesos, preferencias, perfil y usuario. La auditoría se conserva. |
| Puestos | Catálogo global (`puestos`), administrado por ADMIN y SUPER_ADMIN. Baja lógica. No concede permisos. |
| Acceso | Google es el principal. Microsoft, contraseña (correo o usuario) y SMS son alternativas **apagadas por omisión**. El backend exige siempre correo verificado y dominio permitido. |
| Vinculación | Solo desde una sesión iniciada. El alta con contraseña crea la cuenta con correo sin verificar y nunca modifica una existente. |
| Usuario + contraseña | `POST /auth/username-login` devuelve el correo solo si la contraseña es correcta; respuesta genérica y límite de intentos por IP y por nombre. No emite tokens. Apagado por omisión. |
| Perfil | Edita nombre, correo y teléfono (verificados), contraseña y fotografía. Puesto, organizaciones y usuario son de solo lectura. No muestra el rol. |
| Fotografías | PNG de máximo 1024 KB, recortado a cuadrado y sin metadatos. Se guardan en una carpeta privada del almacenamiento de fotos, fuera del directorio público. Actual y anterior; restauración durante 72 h. La base solo guarda referencias. |
| Entrega de la foto | Autenticada: la propia (`GET /me/photo`) y la de otra persona solo para administradores autorizados; respuesta privada sin caché. |
| Último filtro | Por persona, organización y catálogo, en el navegador y en el servidor para recuperarlo en otro equipo; gana el más reciente. Vence tras 1 hora sin usar el catálogo. «Restablecer» afecta solo al catálogo actual y no borra filtros personales guardados. |

## Eliminación definitiva (aprobado e implementado en local el 23-12-2026; sin publicar)

Lo siguiente es la decisión vigente y lo que hace el código.

- **Orden:** desactivar → identidad externa → fotografías → accesos → preferencias → perfil y usuario (una transacción) → auditar `USER_DELETED`.
- **Consistencia:** un fallo en cualquier etapa deja la solicitud pendiente y a la persona sin acceso. Nunca se marca como eliminada sin completar todas las etapas.
- **Reintento idempotente:** aprobar de nuevo repite las etapas; una identidad, fotografía o fila que ya no existe no es un error.
- **Recuperación:** desde que se va a borrar la identidad externa (hay respuesta del proveedor sobre la cuenta), la solicitud no se puede rechazar; solo completar. Si ni siquiera se pudo consultar la cuenta, sigue siendo rechazable.
- **Permisos vigentes:** al aprobar y justo antes de borrar la identidad se relee que quien aprueba siga activo, siga en SUPER_ADMIN y no sea quien solicitó.
- **Auditoría de fallos:** cada intento fallido registra `USER_DELETION_FAILED` con la etapa y el tipo de error, con el correo enmascarado y sin mensajes del proveedor.
- **Doble aprobación:** propia de usuarios e independiente de la de catálogos; quien solicita no puede aprobar. Con un único SUPER_ADMIN no hay excepción automática: su solicitud queda pendiente hasta que exista un segundo SUPER_ADMIN. Como solo un SUPER_ADMIN puede pedir eliminar a un ADMIN, con uno solo no se puede eliminar ninguna cuenta ADMIN.
- **Identidad correcta:** se busca por el correo registrado y por los identificadores de la persona anotados al pedir un cambio de correo o al solicitar la eliminación, porque la cuenta puede tener ya otro correo. Si una cuenta hallada usa el correo de otro usuario, no se borra nada. Con una eliminación pendiente no se aplica ningún cambio de correo. Límite: un cambio hecho directamente en Firebase antes de la solicitud, sin pasar por la aplicación, no deja rastro.
- **Etapa guardada:** columna `borrado_etapa` de `usuario_perfil`, incluida en `scripts/migrate_user_profile.py` (la tabla aún no existe en producción).

## Configuración (todo apagado por omisión)

| Variable | Dónde | Para qué |
|---|---|---|
| `AUTH_SIGN_IN_PROVIDERS` | API | `google.com` y, al habilitarlos, `microsoft.com`, `password`, `phone` |
| `FIREBASE_WEB_API_KEY` | API | Alta con contraseña y entrada por nombre de usuario |
| `PROFILE_EMAIL_CHANGE_ENABLED` | API | Cambio de correo propio |
| `NEXT_PUBLIC_AUTH_METHODS` | Web (compilación) | `google,microsoft,password,phone` |

## Dependencias externas

1. Proveedor de identidad: habilitar los métodos, dominios autorizados, vinculación de cuentas y plantillas de correo; el SMS exige plan de pago.
2. La clave web debe admitir las llamadas del servidor.
3. La cuenta de servicio de la API necesita permiso para crear y eliminar cuentas del proveedor; sin él, la eliminación definitiva queda pendiente.
4. Migración aditiva `scripts/migrate_user_profile.py` (tablas del perfil, puestos y último filtro).
5. Escritura en el almacenamiento privado de fotos desde el servidor.
6. Tarea programada de purga de fotografías vencidas.

## Límites conocidos

- Sin la migración, perfil y puestos se anuncian como no disponibles; el resto funciona como antes.
- Una persona sin organización activa no puede guardar fotografía.
- Los usuarios con roles distintos entre organizaciones conservan sus accesos; no se les puede conceder otro hasta unificar el rol.
- Rechazar una solicitud de eliminación deja a la persona desactivada hasta que se reactive.
- La eliminación no es una sola transacción (identidad externa y fotos quedan fuera); es reintentable.
- Las operaciones con el proveedor real (ventanas de inicio de sesión, SMS, correos) solo se probaron con sustitutos y requieren validación aparte.

## Entornos de prueba de autenticación

La autenticación se prueba con el emulador local del proveedor, solo en desarrollo; ver [guía de QA de autenticación](firebase-qa.md). Un proyecto de QA exclusivo solo se admite en desarrollo; producción lo rechaza al arrancar y al compilar. La validación de tokens reales no cambió, y los tokens sin firma del emulador se admiten únicamente con el emulador activo.
