# Cuentas administrativas y MFA (A-11)

Estado: **PARCIAL**. El código no tiene bypass para SUPER_ADMIN y el procedimiento de alta y
baja está definido, pero **el estado de 2-Step Verification (2SV) no pudo verificarse** con las
credenciales disponibles (`bdccenter`): requiere a un administrador de Google Workspace.
Fecha de la revisión: 2026-10-21. Solo lectura; no se cambió nada en GCP ni en Workspace.

## Principio de diseño

Catalog Manager inicia sesión **solo con Google** (`GoogleAuthProvider`, Firebase Auth). La
autenticación fuerte debe venir de la cuenta Google/Workspace de cada persona:

```text
persona → cuenta Google (2SV obligatoria, idealmente passkey/llave) → Firebase ID token
        → backend: firma, exp, aud, iss, proveedor google.com, email_verified, dominio, usuario activo
```

Por eso **no** hay MFA propio en la aplicación (ni OTP, ni TOTP, ni códigos por correo, ni SMS,
ni segunda contraseña) y no se agrega ningún claim `mfa` inventado: Firebase no entrega una señal
fiable de MFA de Google en este flujo. **Firebase MFA permanece deshabilitado** (A-03) porque
la aplicación delega la autenticación en Google y el segundo factor se exige en la cuenta
Google/Workspace; activarlo en Firebase sería redundante y no protege el inicio de sesión
con Google.

## Verificado en el backend (sin cambios de código)

| Control | Dónde | Pruebas |
|---|---|---|
| SUPER_ADMIN se decide en el servidor (`is_super_admin` solo sale de `resolve_current_user`) | `auth_service.py`, `utils/auth.py` (`require_super_admin`) | `test_auth_security`, `test_admin_access` |
| Token Firebase válido (firma, exp, aud, iss) | `verify_token` | A-02 |
| Proveedor `google.com` obligatorio | `validate_identity` | A-02 |
| `email_verified` obligatorio | `validate_identity` | A-02 |
| Dominio permitido (comparación exacta del dominio completo) | `validate_identity` | A-02, `test_allowed_domains` |
| La allowlist se evalúa **después** de validar la identidad, y no exime de dominio ni de estar activo | `resolve_current_user` | A-02 |
| La allowlist coincide **exacto** (sin prefijos, sufijos, comodines ni subdominios) | `super_admin_emails_list` | `test_admin_access` (nuevo) |
| Claims propios del token, cabeceras o query con "rol" no otorgan nada | `resolve_current_user` | `test_admin_access` (nuevo) |
| Rutas SUPER_ADMIN por la app ASGI: sin token 401, ADMIN de organización 403, allowlist 200 | `routes/admin.py`, `users.py`, `images.py` | `test_admin_access` (nuevo) |

El 403 de `require_super_admin` dice "Requiere rol SUPER_ADMIN" (no revela quién lo es).

## SUPER_ADMIN de Catalog Manager (2026-10-21)

Catalog Manager **aún no está desplegado** (no hay servicio de Cloud Run con su nombre): la
allowlist vive hoy en el `.env` local. El valor de producción (`SUPER_ADMIN_EMAILS`, variable
del servicio) debe confirmarse con esta misma lista al desplegar.

| Cuenta | Individual/compartida | Dominio | Fila en `usuarios` | Activa | 2SV |
|---|---|---|---|---|---|
| `gd***@grupogranauto.mx` | Individual (persona) | permitido | sí | sí | **NO VERIFICABLE** |

- 1 SUPER_ADMIN; 1 usuario registrado en total, de dominio permitido; 0 usuarios activos de otro
  dominio. Ningún prefijo genérico (`admin@`, `sistemas@`, `soporte@`…).
- `bdccenter` **no** es usuario de Catalog Manager: es la cuenta operativa de GCP.

## Administradores de GCP (proyecto `base-maestra-gn`)

Políticas de IAM leídas con `bdccenter`. Correos enmascarados. MFA aplica solo a las personas.

| Principal | Tipo | Roles sensibles en el proyecto | 2SV |
|---|---|---|---|
| `aa***@grupogranauto.mx` | persona | `owner`, `resourcemanager.organizationAdmin`, `secretmanager.admin`, `secretmanager.secretAccessor` (sin condición) | NO VERIFICABLE — **crítica** |
| `dr***@grupogranauto.mx` | persona | `editor`, `resourcemanager.organizationAdmin`, `iam.serviceAccountAdmin`, `iam.serviceAccountUser`, `cloudfunctions.admin`, `billing.projectManager`, `bigquery.admin` | NO VERIFICABLE — **crítica** |
| `gd***@grupogranauto.mx` | persona (SUPER_ADMIN de CM) | `bigquery.admin`, `storage.admin` | NO VERIFICABLE — **crítica** (SUPER_ADMIN) |
| `mq***@grupogranauto.mx` | persona | `run.admin` (despliega Cloud Run), `bigquery.admin` | NO VERIFICABLE — **crítica** (puede desplegar) |
| `ja***@`, `mb***@`, `ce***@grupogranauto.mx` | personas | `bigquery.admin` (+ `storage.admin` ja/mb) | NO VERIFICABLE — alta |
| `no***@autoinsights.mx` | persona, **dominio externo** | `bigquery.user` | fuera de este Workspace: no verificable aquí |
| 45 cuentas de servicio (29 son agentes administrados por Google) | service account | varios (incluye `firebaseauth.admin`, `compute.admin`, `run.admin`, `secretmanager.secretAccessor`) | no aplica |
| `bdccenter@grupogranauto.mx` | persona (cuenta operativa) | **no aparece en el IAM del proyecto**: su acceso viene de un nivel superior (organización) que `bdccenter` no puede leer | NO VERIFICABLE — **crítica** |

No hay grupos, dominios, `allUsers`/`allAuthenticatedUsers` ni miembros `deleted:` en el IAM
del proyecto. Los permisos a nivel de organización (`754725890456`) no se pudieron leer:
`bdccenter` no tiene permiso (esperado; no se escaló nada).

Quién puede hacer qué (para saber a quién exigirle 2SV primero):

| Capacidad | Personas con acceso en el proyecto |
|---|---|
| Modificar IAM | `aa***` (Owner, orgAdmin), `dr***` (orgAdmin, serviceAccountAdmin) |
| Leer o administrar secretos | `aa***`; `editor` (`dr***`) hereda acceso amplio |
| Desplegar Cloud Run | `mq***` (`run.admin`); además la cuenta de servicio por defecto de Compute |
| Modificar Firebase Auth | solo cuentas de servicio con `firebaseauth.admin` y los roles básicos Owner/Editor (`aa***`, `dr***`) |

## Google Workspace

| Pregunta | Resultado |
|---|---|
| Verificación programática disponible | **No** con `bdccenter` (Admin SDK Directory → HTTP 403; Cloud Identity API no utilizable: `SERVICE_DISABLED`/sin proyecto de cuota) |
| Política de 2SV (aplicada / permitida) | **NO VERIFICABLE** |
| Cuentas cubiertas | **NO VERIFICABLE** |
| Métodos de segundo factor | **NO VERIFICABLE** |
| Recuperación configurada | **NO VERIFICABLE** |

No se intentó otra cuenta ni se habilitaron APIs para saltar la restricción.

### Qué debe verificar un administrador de Google Workspace

La interfaz puede variar; los nombres son conceptuales.

1. Consola de administración → **Seguridad → Autenticación → Verificación en dos pasos**
   (2-Step Verification).
2. Revisar la unidad organizativa (o grupo de acceso) donde están las cuentas de la tabla de
   arriba, y confirmar si la 2SV está **aplicada** (*enforced*) o solo **permitida**
   (*allowed*). Aplicada es el objetivo; "permitida" significa que cada persona decide.
3. En **Usuarios**, para cada cuenta crítica (`aa***`, `dr***`, `gd***`, `mq***`, `bdccenter`),
   verificar que está **inscrita** (*enrolled*) y qué método usa. Preferencia: **llave de
   seguridad o passkey** (resistente a phishing); aceptable: Google Prompt o app autenticadora;
   evitar SMS para administradores.
4. Confirmar un medio de **recuperación controlado** para las cuentas críticas (otro
   administrador, no un teléfono personal compartido). **No** pedir, anotar ni guardar códigos
   de recuperación en ningún repositorio, documento o captura.
5. Confirmar que ninguna cuenta crítica sea una cuenta **compartida** (varias personas con la
   misma contraseña).
6. Si hay una cuenta de **emergencia (break-glass)**, anotar que existe (sin revelar
   credenciales): uso solo en emergencia, 2SV fuerte (llave física), credenciales custodiadas,
   con alerta cuando se use. Si no existe, queda como recomendación (no crearla desde el repo).

Resultado esperado para cerrar A-11: 2SV **aplicada** (o evidencia equivalente de que las
cuentas críticas la usan) para `gd***` (SUPER_ADMIN), los Owner/IAM admin (`aa***`, `dr***`),
quien despliega Cloud Run (`mq***`) y `bdccenter`.

### Plan para exigirla sin bloquear a nadie

Antes de activar la obligatoriedad en una unidad organizativa o grupo:

- Listar usuarios afectados y administradores afectados, y verificar que **cada persona ya tiene
  inscrito** un segundo factor (idealmente dos: llave principal + respaldo).
- Habilitarla primero para un grupo piloto con periodo de gracia; no activarla para todos de golpe.
- Tener un mecanismo de recuperación controlado y a un segundo administrador con acceso.
- **No** exigirla al único SUPER_ADMIN ni al único Owner sin que ya pueda completarla.
- Fecha propuesta y comunicación previa a las personas afectadas.
- Que `bdccenter` pida reautenticación periódica es una señal de control de sesión: no se
  elimina ni se evita. No se guarda su contraseña ni se automatiza su inicio de sesión.

Alcance: SUPER_ADMIN y cuentas de GCP con roles críticos → obligatorio. ADMIN de organización →
recomendado (decisión pendiente). EDITOR y VIEWER → fuera del mínimo de A-11 (si el Workspace ya
exige 2SV a toda la organización, mejor).

## Alta de un SUPER_ADMIN

1. Cuenta Google corporativa **individual** (nunca compartida ni genérica).
2. Su dominio está en `ALLOWED_EMAIL_DOMAINS` (comparación exacta).
3. Correo verificado e inicio de sesión con Google.
4. **2SV confirmada** por un administrador de Workspace (idealmente llave o passkey).
5. Alta explícita del correo en `SUPER_ADMIN_EMAILS` (variable del servicio; no se
   auto-registra nadie como SUPER_ADMIN).
6. Usuario activo en `catalog_manager.usuarios` (la fila de un SUPER_ADMIN nuevo se crea sola
   en su primer inicio de sesión; si ya existe, debe estar `activo`).
7. Revisión de mínimo privilegio (¿necesita SUPER_ADMIN o basta ADMIN de una organización?).
8. Prueba de acceso: entra, ve las vistas globales y una cuenta sin la allowlist recibe 403.
9. Auditar el cambio (quién lo aprobó y cuándo).

## Baja de un SUPER_ADMIN

1. Quitar el correo de `SUPER_ADMIN_EMAILS` y redesplegar.
2. Retirar sus roles internos (`usuario_organizacion`) y desactivar su fila en `usuarios` si
   corresponde.
3. Revisar su IAM en GCP (y en la organización).
4. Revisar Workspace/Cloud Identity (suspender la cuenta si se fue de la empresa).
5. Invalidar sesiones si corresponde (Workspace: cerrar sesión/revocar tokens; el caché de
   Catalog Manager dura segundos y nunca excede la vigencia del token).
6. Auditar el cambio.

No automatizar bajas reales sin autorización.

## Hallazgos derivados (no se corrigieron en A-11)

| Hallazgo | Acción |
|---|---|
| Roles amplios en personas: Owner + organizationAdmin + secretmanager.admin (`aa***`); Editor + organizationAdmin + serviceAccountAdmin (`dr***`); `bigquery.admin` en 6 personas y `storage.admin` en 3 | **A-12** |
| Usuario de dominio externo (`autoinsights.mx`) con `bigquery.user` en el proyecto | **A-12** |
| Roles básicos `editor` en cuentas de servicio por defecto (cloudservices, appspot) | **A-12** |
| Acceso de `bdccenter` heredado de un nivel que no se puede leer (organización): no está en el IAM del proyecto | **A-12** (que un administrador de organización documente sus roles reales) |
| Cuenta de servicio por defecto de Compute con `run.admin`, `secretAccessor` sin condición, `pubsub.admin`, `dataflow.admin`, `cloudfunctions.admin`… | **A-26** |
| Cuentas de servicio con `compute.admin`/`config.agent` y `iam.serviceAccountTokenCreator` | **A-12** |
| Una sola cuenta de servicio por organización para Catalog Manager | **A-33** |
| El proyecto aloja otros 8 servicios de Cloud Run no relacionados | **A-12** (alcance de IAM compartido) |
| Posible uso diario de Owner por una persona (`aa***`): no verificable desde aquí | **A-12** (reducir el uso diario de Owner y delegar roles específicos) |
| Cuenta break-glass: no se sabe si existe | recomendación para el administrador de Workspace |

## Qué NO se hizo (a propósito)

- No se implementó MFA, OTP, TOTP ni SMS propios, ni se agregó pantalla alguna al frontend.
- No se habilitó Firebase MFA ni se cambió Firebase.
- No se modificó IAM, Workspace ni la configuración de `SUPER_ADMIN_EMAILS`.
- No se tocaron las credenciales locales de gcloud (`application_default_credentials.json` no
  está en el repositorio).
