# Autenticación QA: emulador local y pruebas E1–E8

Versión resumida para el repositorio: solo describe el procedimiento local con el emulador. Los pasos con proyectos y cuentas reales del proveedor, y los datos de acceso, se gestionan fuera del repositorio.

## Emulador local

| Control | Regla |
|---|---|
| Activación | `ENVIRONMENT=development`, un proyecto de demostración (`demo-*`) y la dirección local del emulador; cualquier otra combinación impide arrancar |
| Web | `NEXT_PUBLIC_FIREBASE_AUTH_EMULATOR_URL` local; una compilación de producción nunca se conecta y la compilación rechaza esa configuración |
| Tokens | los del emulador no van firmados; producción y desarrollo sin emulador los rechazan con 401 |
| Producción | rechaza al arrancar la dirección del emulador y cualquier proyecto `demo-*` |
| Servicio real | con el emulador activo, las llamadas administrativas van solo a él; no se cargan credenciales de Google |

Variables de ejemplo (solo local, valores ficticios): en el backend, `ENVIRONMENT=development`, un proyecto `demo-…`, `FIREBASE_AUTH_EMULATOR_HOST=127.0.0.1:9099`, una clave web ficticia, `ALLOWED_EMAIL_DOMAINS=qa.invalid` y un `SUPER_ADMIN_EMAILS` sintético; en la Web, el mismo proyecto demo, la URL del emulador y claves ficticias.

Arranque del emulador desde la raíz (no requiere iniciar sesión en el proveedor):

```powershell
npx -y firebase-tools@15.39.0 emulators:start --only auth --project <proyecto-demo> --config scripts/qa-harness/firebase.json
```

Los correos y códigos SMS no se envían: se leen en los endpoints locales del emulador. Las cuentas viven en memoria y desaparecen al detenerlo. La ventana emergente de inicio de sesión necesita un navegador normal.

## Lo que el emulador no valida

- Consentimiento y ventanas reales de Google y Microsoft; si Microsoft entrega el correo verificado.
- Envío y plantillas de correos; SMS, reCAPTCHA, región y facturación.
- Dominios autorizados, restricciones de la clave web y permisos de la cuenta de servicio.
- Firma de los tokens reales (la cubren las pruebas unitarias).

## Casos E1–E8

| ID | Pasos | Aprobado si |
|---|---|---|
| E1 | Entrar con Google (SUPER_ADMIN) y con una cuenta no registrada | entra / 403 |
| E2 | Con una sesión de EDITOR abierta, desactivar y reactivar | 401 o 403 inmediato; vuelve a entrar |
| E3 | Alta con contraseña inicial; verificar correo; entrar por correo y por usuario; repetir contraseña errónea | no entra sin verificar; mensaje genérico; 429 |
| E4 | Recuperar y cambiar contraseña; cambiar correo propio | funciona; dominio no permitido rechazado |
| E5 | Verificar teléfono de prueba, entrar con él, usarlo en otra cuenta | misma identidad / rechazado |
| E6 | Microsoft: entrar directo y vincular desde «Mi perfil» | misma persona, sin cuenta duplicada |
| E7 | Aprobar la eliminación de una cuenta de prueba | desaparece del proveedor; sin permiso, 503 y nada más se borra |
| E8 | Consola del navegador en entrada y perfil | sin bloqueos de CSP |

Si Microsoft entrega el correo como no verificado, la API lo rechaza (401) por regla; no se relaja la validación.

## Fotografías privadas

Las pruebas usan archivos sintéticos y el sustituto de almacenamiento. Sin red: `python -m app.maintenance.check_private_photos --fake` (desde `backend`). La purga programada es `python -m app.maintenance.purge_photos --apply`; la imagen de la API solo incluye `app/`.
