# Catalog Manager — Plan de seguridad (documento de trabajo para QA y salida a producción)

Fecha: 2026-10-19 · Estado: borrador para revisión · Alcance: backend FastAPI, frontend Next.js,
Firebase Auth, BigQuery, Secret Manager, Cloud Run, FTP/FTPS, CI/CD.

> **HISTÓRICO en lo que respecta al despliegue.** Este plan se escribió contra un diseño de Cloud Run y Secret Manager.
> La producción actual corre en **Coolify**; las referencias a Railway corresponden a documentación histórica o pendiente de actualización. Las fases y comandos de Cloud Run / Secret Manager de este documento son LEGADO.
> No usar `docs/runbook-despliegue.md`, basado en Railway, como procedimiento vigente hasta actualizarlo para Coolify. La tabla de acciones (A-xx) sigue siendo el registro de
> estado de cada control (A-05 cancelada, A-31 abierta).

> **Fotografía del 2026-10-19.** Las fases 0–15, los riesgos adicionales y el resumen ejecutivo describen el análisis de esa fecha; las expresiones en presente («hoy», «estado actual», «Hoy [CÓDIGO]») sin otra fecha se refieren a ella. Prevalecen sobre ellas la tabla de acciones A-xx de la Fase 16, las notas con fecha posterior y los anexos revisados. Cuando se describe código local posterior se indica, y el estado en producción no verificado permanece **NOT VERIFIED**.

**Cómo leer este documento**
- Todo lo marcado **[CÓDIGO]** se verificó leyendo el repositorio local el 2026-10-19; el SHA exacto que se leyó no quedó registrado (**NOT VERIFIED**). Las líneas de la Fase 16 y las notas posteriores cubren el código modificado después.
- Lo marcado **[CONSOLA]** depende de la configuración real en Google Cloud/Firebase/Workspace y **no se pudo
  comprobar** (la sesión de gcloud expiró); incluye el comando para comprobarlo.
- Cada riesgo relevante sigue el formato: **Riesgo → escenario de ataque → impacto → solución → pasos →
  cómo comprobar que quedó protegido**.
- Restricción respetada: sin reescritura. Lo que sí exige un cambio de arquitectura se marca
  `CAMBIO ARQUITECTÓNICO RECOMENDADO`.

---

## 0. Resumen ejecutivo

### Lo que ya estaba bien en el análisis del 2026-10-19 **[CÓDIGO]**

> Registro del 2026-10-19; las filas siguen el análisis de esa fecha. Cambios posteriores en el código local: la autorización pasó de `check_org_permission` a `authorize_catalog` + `Permission.*` (`8b11a87`, 2026-10-21). Desde 2026-10-22, cuando el backend local se ejecuta con `is_production`, el flujo de credenciales exige `GOOGLE_SERVICE_ACCOUNT_JSON` y valida la identidad contra la lista permitida; por tanto, «sin claves JSON» y «cuenta de servicio dedicada» describen la imagen y el plan Cloud Run de aquella etapa, no el modelo local posterior. «Secretos FTP solo en Secret Manager» describía igualmente el diseño de despliegue Cloud Run (plan LEGADO): el backend local actual lee `FTP_USER` y `FTP_PASSWORD` mediante variables de entorno. El almacenamiento y la entrega actuales de secretos en producción son **NOT VERIFIED**.

| Control | Evidencia |
|---|---|
| Valores en SQL siempre parametrizados; identificadores validados con `^[A-Za-z0-9_-]+$` | `catalog_service.validate_identifier`, `ScalarQueryParameter` en todas las consultas |
| Proyecto/dataset/tabla del catálogo salen de la base de metadatos, no del cliente | `get_catalog` → `proyecto_bigquery`, `dataset_bigquery`, `tabla_bigquery` |
| Autorización por rol **y por organización** en backend, derivada del catálogo (no de un parámetro del cliente) | `check_org_permission(user, catalog["organizacion_id"], roles)` en todas las rutas de catálogo |
| Mass assignment bloqueado: campos desconocidos → 400 | `create_record` valida `allowed_fields` |
| Rutas globales (usuarios, organizaciones, aprobar borrado, `/admin/*`) solo SUPER_ADMIN | `require_super_admin` |
| Token Firebase verificado en cada petición (firma, `aud`, `exp`) y caché ≤60 s acotada por la expiración del token | `auth_service.resolve_current_user` |
| CORS por lista explícita desde variable de entorno; `/docs` oculto en producción | `config.py`, `main.py` |
| FTP cifrado (FTPS explícito con validación de certificado) | `ftp_service.connect` |
| Contenedores sin root, sin `.env` en la imagen, sin claves JSON de servicio | `Dockerfile`, `.dockerignore` |
| Cuenta de servicio dedicada, sin permisos administrativos; escritura solo en 8 datasets | IAM + `scripts/grant_bigquery_access.py` |
| Secretos FTP solo en Secret Manager | `ftp-user`, `ftp-password` |
| Auditoría de altas/bajas/cambios (incluye `EXPORT_RECORDS`, roles, catálogos) | `audit_service`, rutas |

### Hallazgos verificados que hay que corregir antes de publicar (registro del 2026-10-19)

> Registro del 2026-10-19: estos hallazgos estaban abiertos en esa fecha. Para el estado posterior de cada uno prevalece la tabla de acciones A-xx de la Fase 16 (p. ej. R-03 → A-01, R-02 → A-02, R-04 → A-06; R-06, R-15 y R-17 siguen parciales). Estado en producción **NOT VERIFIED**.

| ID | Hallazgo | Gravedad |
|---|---|---|
| R-03 | **Path traversal en FTP**: el nombre nuevo de imagen en el renombrado y los valores de campos IMAGEN llegan sin sanear desde el cliente | **CRÍTICA** |
| R-02 | La identidad no valida `email_verified`, ni `activo` del usuario, ni dominio; **cualquier cuenta Google que inicie sesión crea una fila en `usuarios`**; el SUPER_ADMIN se decide solo por el correo del token | **CRÍTICA** (si Firebase tiene proveedores adicionales) / ALTA |
| R-04 | Un ADMIN puede "adoptar" una tabla existente del dataset (p. ej. una tabla de BI): `create-table` le agrega columnas y la app la lee/escribe | **ALTA** |
| R-06 | La cuenta de servicio puede modificar `auditoria`, `usuario_organizacion` y `usuarios` (WRITER en `catalog_manager`): si se compromete, borra rastros y se auto-asigna roles | **ALTA** |
| R-08 | Subidas: el tamaño se valida **después** de leer todo en memoria; sin MIME/firmas; sobrescritura silenciosa; `preview-file` sin control de rol ni límite | **ALTA/MEDIA** |
| R-07 | `SELECT *` sin límite y sin tope de costo por consulta | MEDIA |
| R-09 | Errores internos devueltos al cliente (`detail=str(error)`, 6 sitios) | MEDIA |
| R-10 | Sin cabeceras de seguridad ni CSP en el frontend; clave de API de Firebase sin restricción verificada | MEDIA |
| R-11 | Sin limitación de tasa; la verificación del token descarga certificados de Google en **cada** llamada (amplifica abuso) | MEDIA |
| R-13 | Auditoría incompleta: no registra denegaciones, resultado ni IP; fallos de auditoría solo hacen `print` | MEDIA |
| R-15 | Desarrollo y producción comparten datos reales y el backend local corre con credenciales personales de administrador | MEDIA/ALTA |
| R-17 | Cuentas administrativas: uso de cuentas compartidas/Owner y MFA sin verificar | ALTA **[CONSOLA]** |

### Equivalencia de roles
La app usa `ADMIN`, `EDITOR`, `VIEWER` por organización y `SUPER_ADMIN` global (solo por correo en
`SUPER_ADMIN_EMAILS`). Mapeo con los nombres de tu planteamiento (no hace falta renombrar en código):

| Tu nombre | Rol en el código | Puede |
|---|---|---|
| Admin | `ADMIN` (de la organización) | Estructura (catálogos, campos, tablas), registros, importar/exportar, solicitar borrado |
| Analista | `EDITOR` | Crear/editar/borrar registros, subir imágenes, importar, exportar, leer |
| Usuario | `VIEWER` | Leer y exportar |
| (Plataforma) | `SUPER_ADMIN` | Todo, incluidas organizaciones, usuarios/roles, auditoría, aprobar borrados |

> Decisión de política pendiente: ¿el rol "Usuario" (`VIEWER`) debe poder **exportar** todo el catálogo?
> Registro del 2026-10-19: sí (`ANY_ROLES` en `/export`; queda auditado). Desde `8b11a87` (2026-10-21), el código local usa `Permission.EXPORT`; VIEWER lo tiene para los catálogos asignados. Estado en producción **NOT VERIFIED**. Opciones técnicas: `docs/exportacion-fotografias.md`.

---

## Fase 1 — Auditoría del estado actual

Orden sugerido: lo que permite **acceso total** primero (IAM, identidad, secretos), luego lo que expone
datos, y al final lo que endurece.

| # | Revisar | Qué comprobar y por qué | Cómo detectar lo inseguro | Riesgo | Corrección |
|---|---|---|---|---|---|
| 1.1 | **Firebase Auth: proveedores** [CONSOLA] | Es lo que decide R-02: si hay Email/Password, Anónimo o Teléfono habilitados, cualquiera puede obtener un token Firebase válido con un correo arbitrario | Consola Firebase → Authentication → Sign-in method. API, con máscara del lado del servidor y sin descargar `config` completo: `GET https://identitytoolkit.googleapis.com/admin/v2/projects/base-maestra-gn/config?fields=signIn.email.enabled,signIn.anonymous.enabled,signIn.phoneNumber.enabled,authorizedDomains` (un campo `enabled` ausente = no habilitado; un HTTP distinto de 2xx = NOT VERIFIED, nunca «vacío») | CRÍTICO | Dejar **solo Google**; deshabilitar el resto; limitar dominios autorizados al dominio real de la app |
| 1.2 | **IAM del proyecto** [CONSOLA] | Quién es Owner/Editor y qué cuentas de servicio tienen Editor (en la lectura del IAM del 2026-10-17: Owner = `aarellano@`; Editor = `drivera@` y las cuentas `573195873234@cloudservices` y `base-maestra-gn@appspot`) | `gcloud projects get-iam-policy base-maestra-gn --account=bdccenter@grupogranauto.mx --flatten="bindings[].members" --format="table(bindings.role,bindings.members)"`; buscar `roles/owner`, `roles/editor`, `allUsers`, `allAuthenticatedUsers` | ALTO | Quitar Editor a las cuentas por defecto (`cloudservices`, `appspot`) si ningún servicio depende de ellas (comprobar antes); Owner solo para administración; ningún servicio nuevo con la SA Compute por defecto |
| 1.3 | **Cuentas de servicio y claves** [CONSOLA] | Claves JSON de usuario = credencial que no caduca | `gcloud iam service-accounts keys list --iam-account=<sa> --managed-by=user --project=base-maestra-gn --account=bdccenter@grupogranauto.mx` para cada SA (hay ≥17 SAs en el proyecto) | ALTO | Eliminar claves; activar política `iam.disableServiceAccountKeyCreation`; usar identidad del servicio |
| 1.4 | **Cloud Run** [CONSOLA] | Servicios públicos, ingress, SA de ejecución, variables en claro | **LEGADO — NO EJECUTAR COMO PROCEDIMIENTO DE PRODUCCIÓN ACTUAL** (ver Anexo B). Referencia, sin imprimir el recurso completo ni valores de variables: `gcloud run services describe <svc> --region us-central1 --project=base-maestra-gn --account=bdccenter@grupogranauto.mx --format="value(metadata.annotations.'run.googleapis.com/ingress',spec.template.spec.serviceAccountName)"`; para variables, usar las consultas de solo nombres del Anexo B; `gcloud run services get-iam-policy <svc> --region us-central1 --project=base-maestra-gn --account=bdccenter@grupogranauto.mx` (buscar `allUsers`) | MEDIO | Ver Fase 9 |
| 1.5 | **Secretos** [CONSOLA] | Quién puede leer `ftp-*`; existe `credenciales-json` en el mismo proyecto | `gcloud secrets get-iam-policy ftp-user --project=base-maestra-gn --account=bdccenter@grupogranauto.mx` (solo política, sin leer versiones); `gcloud projects get-iam-policy base-maestra-gn --account=bdccenter@grupogranauto.mx …` filtrando `secretmanager.*` | ALTO | Ver Fase 8 |
| 1.6 | **BigQuery** [CONSOLA] | Accesos por dataset (¿`allAuthenticatedUsers`, `projectReaders` amplios?), cuentas con `bigquery.admin` | Respuesta parcial de `datasets.get`, con token de `bdccenter@grupogranauto.mx` (comando en el Anexo B): `GET https://bigquery.googleapis.com/bigquery/v2/projects/base-maestra-gn/datasets/catalog_manager?fields=access(role,specialGroup,iamMember,domain)`. Detecta ciertos accesos amplios; **NO sirve para auditar todos los accesos individuales** ni reemplaza una auditoría completa de permisos: la máscara excluye tipos de principal individuales, y una entrada solo con `role` puede corresponder a un principal fuera de la máscara, no a una ausencia de acceso. No usar `bq show` (metadata completa y cuenta activa implícita); `gcloud projects get-iam-policy base-maestra-gn --account=bdccenter@grupogranauto.mx … --filter="bindings.role:bigquery"` | ALTO | Ver Fase 4 |
| 1.7 | **Endpoints** [CÓDIGO] | Cada ruta tiene dependencia de auth y chequeo de organización/rol | Inventario de la Fase 5 (hecho) | — | Ver Fase 5 |
| 1.8 | **CORS** [CÓDIGO] | Orígenes explícitos, sin `*` con credenciales | `grep allow_origins backend/app/main.py` (hecho: lista desde `CORS_ORIGINS`) | OK | Verificar el valor en producción |
| 1.9 | **FTP** [CÓDIGO+EXTERNO] | Cifrado (hecho), cuenta compartida con acceso a todo el hosting, fotos en `public_html` (públicas por URL) | Ver R-03/R-18 y Fase 7 | ALTO | Usuario FTP enjaulado a `/public_html/Fotos/` |
| 1.10 | **Logs** [CÓDIGO+CONSOLA] | Que no se registren tokens/secretos; Cloud Audit Logs de acceso a datos activados | Revisar `print(` en backend; consola → IAM → Audit logs | MEDIO | Fase 11 |
| 1.11 | **Repositorio** [CONSOLA] | Repo privado, protección de rama, secret scanning, Dependabot, historial sin secretos | GitHub → Settings → Code security; `git log -p -S"FTP_PASSWORD"` | MEDIO | Fase 14 |
| 1.12 | **Docker/CI** [CÓDIGO] | Imágenes sin root (hecho), sin secretos en args (solo `NEXT_PUBLIC_*`), base sin fijar por digest | `Dockerfile` | BAJO/MEDIO | Fase 14 |
| 1.13 | **Variables de entorno** [CÓDIGO] | Ningún secreto en `NEXT_PUBLIC_*` (hecho: solo config pública de Firebase y URL) | `grep NEXT_PUBLIC_ frontend/src` | OK | Restringir la API key en Google Cloud |
| 1.14 | **Frontend** [CÓDIGO] | Sin `dangerouslySetInnerHTML`/`eval` (hecho); falta CSP/headers | `grep` (sin resultados) | MEDIO | Fase 10 |
| 1.15 | **Políticas de organización** [CONSOLA] | `iam.allowedPolicyMemberDomains` puede impedir `allUsers` en Cloud Run | `gcloud resource-manager org-policies describe iam.allowedPolicyMemberDomains --project base-maestra-gn --effective --account=bdccenter@grupogranauto.mx` | INFO | Condiciona el despliegue público |
| 1.16 | **MFA y cuentas** [CONSOLA] | 2SV obligatoria para todos; cuentas compartidas (`bdccenter@`) | Admin de Workspace → Seguridad → Verificación en 2 pasos | ALTO | R-17 |

---

## Fase 2 — Autenticación

### Flujo objetivo
```
Usuario ─▶ Firebase Auth (solo Google) ─▶ ID token (JWT, 1 h)
        ─▶ Next.js (cliente) ──Authorization: Bearer <token>──▶ FastAPI
        ─▶ FastAPI: valida token ─▶ resuelve usuario registrado y activo ─▶ roles por organización
```
Next.js guarda además el token en la cookie `session` (HttpOnly, SameSite=Lax, Secure en prod) **solo para que
el servidor de Next lo reenvíe en lecturas SSR**; la autoridad de decisión es siempre FastAPI.

### R-02 — Identidad: validaciones que faltan
- **Riesgo**: `resolve_current_user` acepta cualquier token Firebase de nuestro proyecto sin comprobar
  `email_verified`, proveedor, dominio ni estado del usuario, y crea automáticamente la fila en `usuarios`.
- **Escenario**: (a) si en Firebase hay Email/Password habilitado, un atacante registra
  `gduran@grupogranauto.mx` **sin verificarlo** y su token trae ese `email`; como el SUPER_ADMIN se decide con
  `email in SUPER_ADMIN_EMAILS`, obtiene control total. (b) Cualquier cuenta de Gmail que inicie sesión
  crea una fila en `usuarios` (spam de DML, ruido y superficie). (c) Un usuario dado de baja
  (`activo = FALSE`) sigue entrando porque `activo` nunca se consulta.
- **Impacto**: escalamiento a SUPER_ADMIN (lectura/modificación/borrado de todas las organizaciones).
- **Solución**: validar claims, no auto-crear usuarios desconocidos, respetar `activo`, cachear certificados.
- **Pasos** (cambio acotado en `auth_service.py` / `utils/auth.py`):
  1. En Firebase: dejar solo Google; confirmar dominios autorizados (1.1).
  2. Verificación del token (pseudocódigo):
```python
def get_current_user(authorization: str | None = Header(None)) -> Principal:
    token = parse_bearer(authorization)                 # 401 si falta, >4 KB o no tiene 3 segmentos
    claims = verify_firebase_token(token)               # certs en caché (R-11), aud == proyecto,
                                                        # iss == f"https://securetoken.google.com/{proyecto}",
                                                        # exp/iat válidos
    if claims.get("firebase", {}).get("sign_in_provider") != "google.com":
        raise 401
    if claims.get("email_verified") is not True:
        raise 401
    email = claims["email"].lower()
    if ALLOWED_EMAIL_DOMAINS and email.rsplit("@", 1)[-1] not in ALLOWED_EMAIL_DOMAINS:
        raise 403                                       # p. ej. {"grupogranauto.mx"}
    user = repo.get_user_by_email(email)                # SIN auto-crear (ya existe pre-registro)
    if user is None and email not in SUPER_ADMIN_EMAILS:
        raise 403                                       # "Usuario no registrado"
    if user and not user.activo:
        raise 403
    return Principal(user, roles=load_roles(user), is_super_admin=email in SUPER_ADMIN_EMAILS)
```
  3. `SUPER_ADMIN_EMAILS` solo aplica si además `email_verified` y `sign_in_provider == google.com`.
  4. Cachear los certificados de Google (respetar `Cache-Control`) en lugar de bajarlos por petición.
  5. (Opcional, ver CA-5) revocación inmediata: Firebase Admin SDK `verify_id_token(check_revoked=True)`.
- **Comprobar**: pruebas unitarias con tokens simulados (`email_verified=false`, `provider=password`,
  dominio ajeno, usuario `activo=false`, usuario desconocido) → 401/403; con Email/Password
  habilitado en un proyecto de pruebas, registrar el correo del SUPER_ADMIN sin verificar y confirmar 401.

> Efecto colateral a decidir: dejar de auto-crear usuarios obliga a **pre-registrarlos** (ya existe: asignar
> rol a alguien que nunca entró lo crea). Los usuarios nuevos sin rol dejarían de generar filas.

---

## Fase 3 — Autorización (RBAC + organización)

### Cadena de decisión (por petición)
```
Principal ─▶ ¿activo? ─▶ rol efectivo en la organización del recurso ─▶ ¿rol ∈ roles permitidos de la acción?
   ▲                                  ▲
   │ del token verificado             │ organización derivada SIEMPRE del servidor:
   │                                  │ registro → tabla del catálogo → catálogo → organización
```
Regla de oro: **nunca** tomar `organizacion_id` de la URL/cuerpo para decidir permisos (salvo en
`GET /catalogs?organization_id=` y `POST /catalogs`, donde se valida contra los roles del usuario).

Registro del 2026-10-19: la regla se cumplía **[CÓDIGO]**: todas las rutas hacían `catalog = get_catalog(catalog_id)` y `check_org_permission(user, catalog["organizacion_id"], ROLES)`. Desde `8b11a87` (2026-10-21) lo sustituye `authorize_catalog(…, Permission.X)` en el código local; estado en producción **NOT VERIFIED**. Un usuario de Granauto que llame a
`GET /catalogs/{id_de_Mena}/records` recibe 403 aunque cambie la URL.

### Mejora: un único punto de decisión (sin reescribir rutas)
```python
def authorize_catalog(user, catalog_id, allowed_roles, *, log_denied=True) -> dict:
    catalog = catalog_service.get_catalog(catalog_id)           # 404 si no existe/inactivo
    if not has_role(user, catalog["organizacion_id"], allowed_roles):
        if log_denied:
            security_event("authz_denied", user=user.id, org=catalog["organizacion_id"],
                           catalog=catalog_id, needed=sorted(allowed_roles))
        raise HTTPException(403)
    return catalog
```
Beneficios: (1) sitio único para auditar; (2) registro de **denegaciones** (al 2026-10-19 no existía, ver R-13; A-16 la añadió en el código local);
(3) fácil prueba automática de la matriz (Fase 5).

- **Pruebas de comprobación** (a automatizar): matriz rol × organización × endpoint con usuarios de prueba:
  A=ADMIN(org1), E=EDITOR(org1), V=VIEWER(org1), X=ADMIN(org2), N=sin rol. Para cada ruta, comprobar el código
  esperado (200/403) y que X/N **nunca** obtienen datos de org1.

---

## Fase 4 — Seguridad de BigQuery

### ¿Son razonables los permisos actuales?
| Permiso actual | Evaluación | Se puede reducir |
|---|---|---|
| `roles/bigquery.jobUser` (proyecto `base-maestra-gn`) | Mínimo para ejecutar consultas | No (es el rol más pequeño) |
| `WRITER` (≈`dataEditor`) en `catalog_manager` | Necesario para escribir metadatos; **pero** permite borrar/alterar `auditoria`, `usuarios`, `usuario_organizacion` | **Sí, parcialmente**, ver R-06 |
| `WRITER` en `raw_catalogos` de 7 proyectos | Necesario: la app crea/altera/borra tablas de catálogo; **pero** alcanza *todas* las tablas del dataset (incluidas las de BI) | **Sí**, ver R-04 (control en la app) y CA-3 (IAM condicional) |
| Sin `bigquery.admin`, sin `dataOwner`, sin permisos de proyecto distintos a `jobUser` | Correcto | — |

**Conclusión**: el nivel de privilegio es razonable para el diseño actual (una sola identidad de servicio), pero el
**alcance por dataset** es más amplio que el necesario. La reducción realista no es quitar `WRITER`, sino
(1) impedir que la app opere sobre tablas que no creó y (2) proteger los datasets de control.

### R-04 — Adopción de tablas existentes (acceso a tablas arbitrarias del dataset)
- **Riesgo**: `create_physical_table` hace `get_table` y, si la tabla ya existe, ejecuta `ALTER TABLE … ADD COLUMN`;
  la app luego hace `SELECT *`, `INSERT`, `UPDATE`, `DELETE` sobre ella. El nombre de la tabla lo elige el ADMIN
  al crear el catálogo (`tabla_bigquery`).
- **Escenario**: un ADMIN de Mena crea un catálogo con `tabla_bigquery = "nis_apv_app"` o cualquier tabla de
  BI del mismo dataset. Al pulsar "Crear tabla" se le agregan columnas técnicas; sus usuarios pueden **leer**
  su contenido y un EDITOR puede **modificar/borrar filas**. Si luego un SUPER_ADMIN aprueba el borrado con
  "borrar tabla física", se ejecuta `DROP TABLE` sobre una tabla de BI.
- **Impacto**: corrupción de pipelines de BI, fuga de datos dentro del dataset, pérdida de tablas.
- **Solución (sin cambio de arquitectura)**: la app solo opera tablas que **ella creó**.
- **Pasos**:
  1. Al crear la tabla: usar `CREATE TABLE` **sin** `IF NOT EXISTS` y con etiqueta
     `OPTIONS(labels=[("managed_by","catalog-manager"),("catalogo_id","<id>")])`.
  2. Si la tabla ya existe: rechazar (409) salvo adopción explícita por SUPER_ADMIN (acción auditada) que
     añada la etiqueta.
  3. Antes de cualquier DML/ALTER/DROP: `get_table` y exigir la etiqueta `managed_by=catalog-manager` y que
     `catalogo_id` coincida (caché corta).
  4. Convención de nombre: prefijo/sufijo reservado (p. ej. `cm_`), obligatorio en catálogos nuevos.
  5. Migración: etiquetar las tablas actuales (script de una vez, con simulación).
- **Comprobar**: prueba que intenta crear un catálogo sobre una tabla existente sin etiqueta → 409; que
  `approve_deletion` con `delete_physical_table` sobre tabla sin etiqueta → rechazo; revisar en BigQuery
  que las tablas gestionadas tienen la etiqueta.

### Inyección SQL y consultas arbitrarias
- **Estado [CÓDIGO]**: valores parametrizados; identificadores (`proyecto`, `dataset`, `tabla`, columnas)
  validados con regex antes de interpolarse; filtros del export: registro del 2026-10-19, en Python; desde `b0a7d88` (2026-10-21), en SQL parametrizado en el código local; no existe
  endpoint que acepte SQL del cliente. **Riesgo residual** (registro del 2026-10-19): el regex admitía `-` y mayúsculas (válido para
  BigQuery) y **no** impedía nombres reservados ni colisiones con columnas técnicas (`registro_id`,
  `fecha_creacion`…). Desde A-29 (`6b3585b`, 2026-10-22) los campos nuevos usan una gramática estricta y rechazan nombres reservados en el código local; los campos heredados conservan la gramática antigua (`docs/nombres-campos-seguros.md`). Estado en producción **NOT VERIFIED**.
- **Pasos**: (1) lista de nombres reservados para `nombre_campo`; (2) test que intenta `;`, `` ` ``, `--`,
  espacios, `../` en `tabla_bigquery`, `nombre_campo`, `field_name`, `registro_id` → 400/parametrizado;
  (3) en `sql` dinámico usar siempre backticks por identificador.

### R-07 — Consultas costosas / abuso de costo
- **Riesgo** (registro del 2026-10-19): `get_records` y `export` hacían `SELECT *` sin `LIMIT`; no había tope de bytes por consulta. Desde `b0a7d88` (2026-10-21, A-09), en el código local el export aplica búsqueda y filtros en SQL antes de `LIMIT`, con 50 000 filas por defecto y filas × columnas ≤ 1 000 000, y las lecturas llevan `maximum_bytes_billed`. Estado en producción **NOT VERIFIED**.
- **Escenario**: una tabla grande (o muchas peticiones repetidas) genera facturación elevada y latencia/DoS.
- **Solución**: tope de bytes facturados por consulta, etiquetas de job, límite de filas, cuotas.
- **Pasos**:
  1. `QueryJobConfig(maximum_bytes_billed=...)` por defecto en `bigquery_service` (p. ej. 2 GiB) y
     etiquetas `labels={"app":"catalog-manager"}` (también permite medir costo de la app).
  2. `LIMIT` configurable + paginación en servidor para catálogos > N filas (el frontend paginaba en cliente al 2026-10-19; el código local actual envía `limit` y `offset`).
  3. Cuota personalizada de consultas diarias por proyecto/usuario (BigQuery → Cuotas).
  4. Alertas de presupuesto (Fase 15).
- **Comprobar**: una consulta que exceda el tope falla con error claro; el job aparece con la etiqueta.

### Acceso cruzado entre organizaciones a nivel de datos
- Cada organización tiene su propio `proyecto.dataset`; la app usa **una** identidad con acceso a todos. El
  aislamiento descansa **en la capa de aplicación** (Fase 3/6). No hay aislamiento por IAM entre organizaciones.
- **CAMBIO ARQUITECTÓNICO RECOMENDADO (CA-1, opcional a largo plazo)**: una cuenta de servicio por
  organización (o impersonación por organización) para que un bug de autorización no pueda tocar otras
  organizaciones. *Motivo*: defensa en profundidad. *Riesgo que elimina*: fallo de autorización = fuga
  entre organizaciones. *Impacto*: refactor del cliente BigQuery y del despliegue; *esfuerzo*: alto.
  No es obligatorio para publicar si se cumple la matriz de pruebas de la Fase 3.

---

## Fase 5 — Seguridad de endpoints

Clasificación **[CÓDIGO]** de las rutas reales (tu lista usaba nombres aproximados):

### Públicos (sin token)
| Ruta | Nota |
|---|---|
| `GET /health` | Mantener; sin datos sensibles |
| `GET /` | Devuelve `application`, `version`, `environment`: **reducir** a `{"status":"ok"}` en producción |

### Autenticados, cualquier usuario con sesión
| Ruta | Nota |
|---|---|
| `GET /auth/me` | Devuelve el usuario y sus roles |
| `POST /catalogs/preview-file` | **Sin chequeo de rol ni límite de tamaño** → exigir EDITOR+ en alguna organización y límite (R-08) |

### Lectura por organización: VIEWER, EDITOR, ADMIN (+SUPER_ADMIN)
`GET /organizations` (filtrado por rol), `GET /catalogs?organization_id=`, `GET /catalogs/{id}`,
`GET /catalogs/{id}/schema`, `GET /catalogs/{id}/table-status`, `GET /catalogs/{id}/records`,
`GET /catalogs/{id}/records/{registro_id}`, `GET /catalogs/{id}/export` *(decidir si VIEWER debe exportar)*,
`GET /images/catalogs/{id}/records/{registro_id}/exists`.

### Escritura de registros: EDITOR, ADMIN (+SUPER_ADMIN)
`POST/PUT/DELETE /catalogs/{id}/records[/{registro_id}]`, `POST /images/catalogs/{id}/records/{registro_id}`,
`GET /catalogs/{id}/import-template`, `POST /catalogs/{id}/import-records`.

### Estructura: solo ADMIN (+SUPER_ADMIN)
`POST /catalogs`, `POST /catalogs/import-file`, `POST /catalogs/{id}/create-table`,
`POST/PUT/DELETE /catalogs/{id}/fields…`, `DELETE /catalogs/{id}` (desactivar),
`POST /catalogs/{id}/reactivate`, `POST /catalogs/{id}/request-deletion`.

### Administrativos: solo SUPER_ADMIN
`POST/PUT /organizations`, `/users/organizations/{id}/roles` (GET/POST), `DELETE /users/roles/{id}`,
`GET /users/organizations/{id}/audit`, `GET /admin/deletion-requests`,
`POST /catalogs/{id}/approve-deletion`, `DELETE /catalogs/{id}/deletion-request`.

**Pasos**: (1) test automatizado que recorre `app.routes` y falla si una ruta (salvo las 2 públicas) no
declara dependencia de autenticación; (2) la matriz de la Fase 3 como test de integración; (3) retirar
`/images/ftp-test` del código de producción (o dejarlo detrás de un flag) — al 2026-10-19 listaba un directorio fijo; la ruta se eliminó con A-19.
**Comprobar**: el test de "ruta sin auth" rompe el CI si alguien añade un endpoint abierto.

---

## Fase 6 — IDOR: `DELETE /catalogs/{id}/records/{registro_id}`

Registro del 2026-10-19 **[CÓDIGO]** (`delete_catalog_record`). El código local actual usa `authorize_catalog(…, Permission.WRITE_RECORDS)` y el orden de A-28 (primero el registro; la imagen va a la papelera); estado en producción **NOT VERIFIED**. Secuencia registrada entonces:
1. `catalog = get_catalog(catalog_id)` → 404 si no existe/inactivo. ✔
2. `check_org_permission(user, catalog["organizacion_id"], EDITOR_ROLES)` → 403 si no tiene rol en **esa** organización. ✔
3. `get_record_image_files` → `get_record(catalog_id, registro_id)` lee `WHERE registro_id = @id` **en la tabla de ese catálogo**: un `registro_id` de otro catálogo/organización no existe en esa tabla → 404. ✔ (pertenencia garantizada por construcción)
4. Se borran las imágenes en FTP y luego el registro (`DELETE` parametrizado) y se audita.

**Brechas registradas el 2026-10-19** (el orden cambió después con A-28)
- **Orden** (al 2026-10-19): se borraban las imágenes del FTP **antes** de borrar el registro; si el borrado en BigQuery fallaba,
  se perdían fotos con el registro intacto. Invertir (primero registro, luego imágenes con reintento) o hacer
  la imagen "mover a papelera".
- **Nombre de archivo sin validar** al borrar (R-03).
- **Respuestas distintas** (404 vs 403) permiten enumerar IDs de catálogos de otras organizaciones: aceptable
  (UUID v4), pero si se quiere evitar, devolver 404 uniforme cuando el catálogo existe pero el usuario no tiene
  rol (decisión de política).
- **Borrado masivo**: sin límite; ver alertas (Fase 15) y papelera.

**Comprobar**: tests: (a) X(ADMIN org2) → DELETE registro de org1 → 403; (b) E(org1) con `registro_id` de otro
catálogo → 404; (c) V(org1) → 403; (d) E(org1) → 200 y fila `DELETE_RECORD` en auditoría con usuario/organización.

---

## Fase 7 — Seguridad de archivos (imágenes)

### R-03 — Path traversal en FTP (CRÍTICA)
- **Riesgo**: el nombre de archivo se sanea **solo en la subida** (`re.sub(r"[^A-Za-z0-9_-]", "_", …)`). Pero:
  - el renombrado automático usa `new_filename = f"{new_name_value}{extension}"` con `new_name_value` tomado
    **directamente del cuerpo de la petición** (`data.get(campo_nombre_imagen)`), sin sanear;
  - los campos de tipo IMAGEN aceptan cualquier texto en `POST/PUT /records` (el formulario envía `null`, pero la
    API no lo impide) y esos valores se usan después como nombres de archivo (`delete`, `exists`, `rename`).
- **Escenario**: un EDITOR de la organización A llama a la API con `campo_nombre_imagen = "../../Mena/APV/ana"`.
  Si el registro tiene una imagen, el backend ejecuta `ftp.rename("foto.png", "../../Mena/APV/ana.png")`:
  **mueve/inyecta archivos en la carpeta de otra organización** (o fuera de `Fotos/`, p. ej. al sitio web).
  Con `delete_image`, la comprobación `filename in nlst()` lo frena por casualidad, pero no es un control.
- **Impacto**: manipulación y sobrescritura de archivos de otras organizaciones; publicación de contenido en el
  hosting; destrucción de fotos.
- **Solución**: validar **todo nombre y toda ruta** en un único punto (`ftp_service`), no confiar en quien llama.
- **Pasos**:
```python
SAFE_NAME = re.compile(r"[A-Za-z0-9_-]{1,100}\.(?:jpg|jpeg|png|webp)")
ALLOWED_ROOT = "/public_html/Fotos/"

def safe_filename(name: str) -> str:
    if not SAFE_NAME.fullmatch(name):
        raise ValueError("Nombre de archivo no permitido")
    return name                                    # sin '/', '\', '..', NUL, espacios

def safe_dir(path: str) -> str:
    norm = posixpath.normpath("/" + path.strip("/")) + "/"
    if not norm.startswith(ALLOWED_ROOT) or ".." in norm.split("/"):
        raise ValueError("Ruta FTP no permitida")
    return norm
```
  1. Llamar `safe_filename`/`safe_dir` dentro de `upload_image`, `replace_image`, `delete_image`,
     `file_exists`, `rename_file`, `list_directory` (defensa en profundidad).
  2. En el renombrado: construir el nombre nuevo con el **mismo saneado que la subida**, no con el valor crudo.
  3. En `create/update_record`: para campos IMAGEN aceptar solo `null` o un nombre que cumpla `SAFE_NAME`
     (el único camino legítimo para escribirlos es la subida).
  4. `ruta_ftp_base` (la fija el SUPER_ADMIN) y `ruta_imagenes`: validar contra `ALLOWED_ROOT/<organización>/`.
  5. Usuario FTP **enjaulado** (chroot) a `/public_html/Fotos/` (R-18).
- **Comprobar**: pruebas unitarias con `../x.png`, `..\\x.png`, `a/b.png`, `%2e%2e%2f`, `x.php.png`, nombres con
  NUL/espacios/unicode, rutas con `..`; intento real contra un FTP de pruebas: el renombrado hacia otra carpeta
  falla y se audita.

### R-08 — Subidas de archivos
| Control | Hoy [CÓDIGO] | Meta |
|---|---|---|
| Tamaño | `await file.read()` **y luego** compara con 5 MB (carga todo en memoria; Cloud Run admite hasta 32 MiB) | Rechazar por `Content-Length` > 5 MB y leer en trozos con tope; límite global en Cloud Run/proxy |
| Extensión | Lista blanca por extensión (`.jpg .jpeg .png .webp`) | Mantener |
| MIME / contenido | No se valida | Validar **firmas** (JPEG `FF D8 FF`, PNG `89 50 4E 47 0D 0A 1A 0A`, WEBP `RIFF…WEBP`) y que el MIME declarado coincida |
| Contenido malicioso / EXIF | No | Recodificar con Pillow (elimina metadatos y polyglots), límite de dimensiones/píxeles (bomba de descompresión). *Agrega la dependencia Pillow* |
| Nombre | Se deriva del campo `campo_nombre_imagen` y se sanea | Mantener + R-03 |
| Sobrescritura | `STOR` pisa silenciosamente; dos registros con el mismo nombre comparten archivo | Decidir política: unicidad del campo de nombre por catálogo, o sufijo `-{registro_id[:8]}`; confirmar antes de reemplazar y auditar el reemplazo |
| Duplicados | No se detectan | Hash SHA-256 opcional en auditoría |
| `preview-file`/importaciones (CSV/XLSX) | Sin límite de tamaño ni de filas; XLSX es un ZIP (bomba) | Límite de bytes (p. ej. 10 MB), de filas (p. ej. 50 000) y de columnas; `openpyxl` en `read_only`; rol mínimo EDITOR |
- **Comprobar**: subir 6 MB → 413/400 sin consumir memoria apreciable; archivo `.png` con contenido PHP → rechazo
  por firma; XLSX bomba → rechazo por límite.

### FTP vs FTPS vs SFTP (decisión)
| | FTP | **FTPS explícito** | SFTP |
|---|---|---|---|
| Cifrado | No (usuario/contraseña/datos en claro) | Sí (TLS 1.3 verificado) | Sí (SSH) |
| Disponible en tu servidor | Sí | **Sí** (puerto 21 con AUTH TLS) | **No** (puerto 22 cerrado) |
| Cambio en la app | — | Ya hecho | Reescribir cliente (`paramiko`) y habilitarlo en el hosting |
| Validación de identidad | No | Certificado Let's Encrypt de `svgs422.serverneubox.com.mx` | Clave de host |

**Decisión: FTPS explícito (ya implementado)**. SFTP sería marginalmente mejor (un solo puerto, menos problemas
de modo pasivo y NAT) pero hoy no está disponible; solo vale la pena si el proveedor lo habilita. Pendiente:
certificado para `ftp.bi-grupogranauto.mx` (o mantener el nombre `svgs422…`), fijar FTPS como obligatorio en
el servidor (desactivar FTP plano en el hosting) y vigilar la renovación del certificado.

### R-18 — Fotos públicas y cuenta FTP compartida
- **Riesgo**: las imágenes viven en `public_html` (accesibles por URL sin autenticación) con nombres derivados de
  datos (p. ej. nombre del vendedor → enumerables). Una sola cuenta FTP sirve a todas las organizaciones y a todo
  el hosting.
- **Escenario**: cualquiera que conozca el patrón de URL descarga fotos de empleados; si se filtra la contraseña
  FTP, se puede modificar todo el sitio.
- **Solución**: (1) crear un usuario FTP **enjaulado** a `/public_html/Fotos/` (idealmente uno por
  organización) y usar ese en `ftp-user`/`ftp-password`; (2) clasificar si las fotos pueden ser públicas;
  (3) **CAMBIO ARQUITECTÓNICO RECOMENDADO (CA-4, opcional)**: servir las fotos desde Cloud Storage privado con URLs
  firmadas de corta duración. *Motivo*: confidencialidad de datos personales. *Impacto*: migrar fotos y cambiar
  cómo se muestran/consumen (BI, otras apps). *Esfuerzo*: alto.
- **Comprobar**: el usuario FTP no puede listar `/` ni `public_html/`; solo `Fotos/`.

---

## Fase 8 — Secret Manager

> **LEGADO — NO USAR COMO PROCEDIMIENTO DE PRODUCCIÓN ACTUAL.** Esta fase documenta el diseño Cloud Run + Secret Manager previsto en octubre de 2026; ese despliegue no se ejecutó (A-26) y `catalog-manager-api` no aparece como servicio Cloud Run en la verificación del 2026-11-06 documentada en el Anexo B. Las referencias a `catalog-manager-api`, Secret Manager y `--set-secrets` describen ese diseño, salvo las verificaciones IAM históricas (A-04, 2026-10-19; A-36, 2026-10-22), que no prueban el runtime actual. El backend local lee `FTP_USER` y `FTP_PASSWORD` mediante variables de entorno. La producción observada usa Coolify; la identidad de runtime y la entrega actual de secretos permanecen **NOT VERIFIED**.

| Tema | Diseño |
|---|---|
| Acceso de Cloud Run | `--set-secrets "FTP_USER=ftp-user:<VERSION>,FTP_PASSWORD=ftp-password:<VERSION>"` con la SA `catalog-manager-api`; se montan como variables de entorno al arrancar |
| Limitar `secretAccessor` | Solo a esa SA y solo sobre `ftp-user` y `ftp-password`: binding por secreto o, si no es posible, binding de proyecto con **condición** `resource.name.startsWith("projects/573195873234/secrets/ftp-")` |
| Versiones | Producción: fijar la **versión** (`ftp-password:3`) en lugar de `latest` para que una rotación no aplique por sorpresa; desplegar una revisión nueva al rotar |
| Exposición en logs | No imprimir `settings`/entorno; no registrar excepciones de `ftplib` con credenciales; filtros de log (Fase 11) |
| Secretos en frontend | Ninguno: `NEXT_PUBLIC_*` contiene solo configuración pública de Firebase y la URL de la API |
| Secretos en Docker | `.dockerignore` excluye `.env*` (hecho); no usar `ARG`/`ENV` para secretos; solo `NEXT_PUBLIC_*` como build args |
| Secretos en Git | `.gitignore` (hecho) + **GitHub secret scanning y push protection** + `gitleaks` en CI; ya se verificó el primer commit |
| Rotación | Contraseña FTP: cada 90 días y **antes del primer despliegue** (ha estado en `.env` locales y se leyó para crear el secreto); procedimiento: crear versión nueva en el hosting → `gcloud secrets versions add` → desplegar → deshabilitar la versión anterior → verificar subida de foto |
| Auditoría | Activar Data Access audit logs de Secret Manager y alerta ante acceso por identidades distintas a la SA |

- **Comprobar**: `gcloud secrets get-iam-policy ftp-user --project=base-maestra-gn --account=bdccenter@grupogranauto.mx` solo lista la SA; desde otra identidad el acceso falla;
  (LEGADO, Cloud Run) las consultas de solo nombres del Anexo B muestran un `secretKeyRef` para cada secreto y **ninguna** variable
  sensible sin referencia, sin imprimir el recurso completo ni valores.

---

## Fase 9 — Cloud Run

> **LEGADO — NO EJECUTAR COMO PROCEDIMIENTO DE PRODUCCIÓN ACTUAL.** Esta fase corresponde a una arquitectura anterior. Se conserva
> como referencia; ver las condiciones de reutilización en el Anexo B.

### ¿Cuándo es aceptable que Cloud Run sea público (`allUsers`)?
Cuando (1) la aplicación autentica **cada** petición (Firebase), (2) el servicio no expone secretos ni rutas de
administración sin auth, (3) existe limitación de abuso, y (4) los logs/alertas permiten detectar uso anómalo.
Un frontend de navegador **no puede** presentar una identidad IAM, así que el backend consumido por el navegador
debe ser invocable públicamente; la seguridad la aporta el token. Alternativas (IAP, API Gateway, balanceador con
Cloud Armor) son mejoras de capa de red, no sustitutos de la validación en backend.

| Aspecto | Configuración recomendada |
|---|---|
| Autenticación | App-level (Fase 2); `allUsers` solo con `roles/run.invoker` en **backend y frontend** |
| Ingress | `all` para ambos (el navegador llama al backend). Opción futura: frontend con SSR llamando al backend por red interna + `internal-and-cloud-load-balancing` |
| Cuenta de servicio | Dedicada y mínima (`catalog-manager-api`); el frontend con **otra** SA sin permisos (no usa BigQuery) |
| Variables | Solo no secretas; secretos por `--set-secrets` |
| HTTPS | Obligatorio (Cloud Run lo impone); añadir HSTS desde Next (Fase 10) |
| CORS | `CORS_ORIGINS` = URL exacta del frontend; sin `*` |
| Escalado | `--max-instances 3` (acota costo/abuso); `--concurrency` 40–80; `--timeout` 60 s; `--memory 512Mi` |
| Abuso | Fase 11/15: límites por usuario, alertas; opcional Cloud Armor con balanceador |
| Revisiones | Despliegues solo desde CI (Fase 14); sin `gcloud run deploy` manual de cuentas personales |
| Comprobación | `gcloud run services get-iam-policy` (solo `allUsers: run.invoker`), `describe` con los campos mínimos del Anexo B (SA, ingress, nombres de variables y referencias a secretos; nunca valores) |

---

## Fase 10 — Seguridad del frontend

| Tema | Estado [CÓDIGO] | Acción |
|---|---|---|
| `NEXT_PUBLIC_*` | Solo URL de API y config pública de Firebase | **Restringir la API key de Firebase** en Google Cloud (restricciones de HTTP referrer al dominio de la app y a las APIs necesarias) |
| Token | SDK de Firebase lo persiste en IndexedDB; copia en cookie `session` HttpOnly/SameSite=Lax/Secure(prod), 1 h | Mantener; la cookie es solo transporte SSR. `POST /api/session` no verifica el token (inofensivo: solo lo guarda para el propio navegador) pero conviene validar formato/tamaño |
| XSS | React escapa; sin `dangerouslySetInnerHTML`/`eval` | Añadir **CSP** (abajo); tratar datos de catálogos como no confiables |
| CSRF | Las escrituras usan `Authorization: Bearer` (no cookies) → no CSRF clásico; `POST/DELETE /api/session` eran manipulables (otro sitio podía plantar su token o cerrar la sesión) | Hecho 2026-12-19: `/api/session` responde 403 si `Origin` no es el propio sitio o `Sec-Fetch-Site` no es `same-origin` (`frontend/src/lib/sameOrigin.ts`) |
| Rutas protegidas | `RequireAuth` (cliente) + errores 401/403 del backend | Son **cortesía visual**: nunca autorización; documentado y probado |
| Controles visuales | Botones ocultos por rol (`SuperAdminOnly`) | No confiar: el backend decide (Fase 3) |
| Cabeceras | **Ninguna configurada** | Añadir en `next.config.ts` |

Cabeceras propuestas (empezar con CSP en modo `Report-Only` para no romper el login con Google):
```ts
// next.config.ts → async headers()
{ key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains" },
{ key: "X-Content-Type-Options",    value: "nosniff" },
{ key: "Referrer-Policy",           value: "strict-origin-when-cross-origin" },
{ key: "Permissions-Policy",        value: "camera=(), microphone=(), geolocation=()" },
{ key: "X-Frame-Options",           value: "DENY" },
{ key: "Content-Security-Policy-Report-Only", value:
  "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'; " +
  "script-src 'self' 'unsafe-inline' https://apis.google.com https://www.gstatic.com; " +
  "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https://<host-de-fotos> https://lh3.googleusercontent.com; " +
  "connect-src 'self' <URL_API> https://identitytoolkit.googleapis.com https://securetoken.googleapis.com; " +
  "frame-src https://accounts.google.com https://<proyecto>.firebaseapp.com" },
```
- **Comprobar**: securityheaders.com / `curl -I`; en consola sin violaciones de CSP durante un recorrido completo
  (login, subir foto, importar, exportar); luego pasar a `Content-Security-Policy` obligatorio.

---

## Fase 11 — Logs y auditoría

### Esquema recomendado para `catalog_manager.auditoria` (ampliación compatible)
| Columna | Tipo | Nota |
|---|---|---|
| `auditoria_id` | STRING | UUID (existe) |
| `fecha_evento` | TIMESTAMP | existe; particionar por día |
| `usuario_id` | STRING | existe |
| `usuario_email` | STRING | **nuevo**: se desnormaliza para que el rastro no dependa del JOIN con `usuarios` |
| `rol_efectivo` | STRING | **nuevo** (ADMIN/EDITOR/VIEWER/SUPER_ADMIN) |
| `organizacion_id`, `catalogo_id`, `registro_id` | STRING | existen |
| `accion` | STRING | existe (`CREATE_RECORD`, `UPDATE_RECORD`, …) |
| `resultado` | STRING | **nuevo**: `OK` / `DENEGADO` / `ERROR` |
| `motivo` | STRING | **nuevo**: causa corta de denegación/error (sin datos sensibles) |
| `campo`, `valor_anterior`, `valor_nuevo` | STRING | existen; truncar a N caracteres; **enmascarar** campos sensibles |
| `ip_origen` | STRING | **nuevo**: de `X-Forwarded-For` (primer salto de confianza) |
| `user_agent`, `request_id` | STRING | **nuevos**: correlación con Cloud Logging (`X-Cloud-Trace-Context`) |

### Qué NO debe almacenarse nunca en logs ni en auditoría
Tokens (Firebase ID token, cookies), cabecera `Authorization`, contraseñas/usuarios FTP, secretos, claves de API,
contenido de archivos subidos, filas completas de catálogos con datos personales, consultas SQL con valores,
trazas completas de excepciones con parámetros. Registrar **IDs y metadatos**, no contenido.

### R-13 — Brechas de auditoría y de integridad
- **Riesgo**: (1) no se registran **denegaciones** ni errores; (2) `audit_service.log` traga excepciones con
  `print` (la acción ocurre sin rastro si falla); (3) la SA tiene WRITER sobre `catalog_manager`: quien la
  comprometa puede `UPDATE/DELETE` sobre `auditoria`; (4) `valor_anterior/nuevo` guardan texto libre.
- **Escenario**: un EDITOR intenta repetidamente leer/borrar en otra organización (403): no queda rastro; un
  atacante con la SA borra sus huellas.
- **Solución**: (a) registrar `authz_denied`, `auth_failed`, `*_ERROR` como eventos; (b) emitir **también** cada
  evento como log estructurado JSON a stdout (Cloud Logging, inmutable y con retención propia) y alertar si falla
  la escritura en BigQuery; (c) **CAMBIO ARQUITECTÓNICO RECOMENDADO (CA-2)**: enviar la auditoría a Cloud Logging
  y exportarla con un *log sink* a un dataset `catalog_manager_audit` donde la SA de la app **no** tiene permisos
  (solo el sink escribe). *Motivo*: rastro append-only. *Riesgo que elimina*: manipulación de auditoría tras
  compromiso de la SA. *Impacto*: la pantalla de Auditoría lee de ese dataset (cambio de una consulta).
  *Esfuerzo*: medio.
- **Comprobar**: provocar un 403 → aparece `authz_denied` en Cloud Logging y en `auditoria`; con la SA de la
  app, `DELETE FROM …auditoria_sink` → 403.

### Logging seguro en el backend
Formato JSON con lista blanca de campos; un `logger` común; **prohibir `print(error)`** (hoy:
`audit_service`); middleware que registre método, ruta *plantilla*, estado, duración, `usuario_id`, `request_id`
(nunca cuerpo ni cabeceras).

### R-09 — Errores que filtran información
- **Riesgo/escenario**: `detail=str(error)` (6 sitios: `images.py`, `catalogs.py`, `organizations.py`,
  `utils/auth.py`) devuelve mensajes de BigQuery/FTP (nombres de proyecto, dataset, host FTP, rutas).
- **Solución**: manejador global de excepciones que devuelve `{"detail":"Error interno","request_id":…}` y registra
  el detalle en logs; mantener mensajes de negocio (400/403/404/409) tal cual.
- **Comprobar**: forzar un error de BigQuery → el cliente solo ve el mensaje genérico + `request_id`.

---

## Fase 12 — Backups y recuperación (BigQuery)

| Aspecto | Propuesta |
|---|---|
| Time travel | `ALTER SCHEMA catalog_manager SET OPTIONS (max_time_travel_hours = 168)` (7 días, máximo); recuperación puntual sin costo adicional significativo |
| Fail-safe | 7 días adicionales gestionados por Google (solo recuperación asistida) |
| Snapshots de tablas críticas | Diario, con consulta programada: `CREATE SNAPSHOT TABLE catalog_manager_backup.catalogos_YYYYMMDD CLONE catalog_manager.catalogos OPTIONS(expiration_timestamp = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL 30 DAY))` |
| Prioridad | `catalogos`, `catalogos_campos`, `organizaciones`, `usuarios`, `usuario_organizacion` (diario, 30 días); `auditoria`, `storage_config` (diario, 90 días) |
| Tablas de catálogo (datos) | Semanal por organización a un dataset `…_backup` y retención 30 días; críticas bajo demanda antes de importaciones masivas/actualizaciones |
| Aislamiento | El dataset `catalog_manager_backup` **sin acceso de la SA de la app** (solo la identidad de la consulta programada y administradores) |
| Exportación fría | Exportación mensual de metadatos a Cloud Storage (Parquet) con retención/bloqueo de objeto |
| Imágenes (FTP) | Confirmar con Neubox backups del hosting (frecuencia/retención); copia mensual de `Fotos/` |
| Recuperación ante borrado de registros | `SELECT * FROM tabla FOR SYSTEM_TIME AS OF TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 2 HOUR)` y reinsertar; para una tabla eliminada: `CREATE TABLE … CLONE … FOR SYSTEM_TIME AS OF …` dentro de 7 días |
| Pruebas | **Simulacro trimestral**: restaurar `usuario_organizacion` de ayer en una tabla temporal y comparar conteos |
| RPO/RTO objetivo | RPO ≤ 24 h (metadatos), RTO ≤ 2 h |

---

## Fase 13 — DEV / QA / PROD

Hoy: **un solo entorno**; el backend local corre con credenciales personales con `bigquery.admin` y apunta a
datos reales (organizaciones reales, FTP real).

| Recurso | Recomendación |
|---|---|
| Proyecto | Ideal: proyecto separado para no-producción (p. ej. `base-maestra-gn-dev`). Realista a corto plazo: mismo proyecto con recursos separados por sufijo |
| Datasets | `catalog_manager_dev` (metadatos) + organizaciones de prueba apuntando a datasets sandbox (`raw_catalogos_dev`); la app ya lo permite: `CATALOG_MANAGER_DATASET` y las filas de `organizaciones` deciden `proyecto/dataset` |
| Cuentas de servicio | `catalog-manager-api-dev` solo con acceso a los datasets dev; los desarrolladores **suplantan** esa SA en local (`gcloud auth application-default login --impersonate-service-account=…`) en lugar de usar cuentas de administrador |
| Secretos | `ftp-user-dev`/`ftp-password-dev` apuntando a una carpeta FTP de pruebas (`/public_html/Fotos-dev/`) con usuario enjaulado distinto |
| Cloud Run | `catalog-manager-api-dev`/`-web-dev` (sin dominio público definitivo, acceso restringido) |
| Firebase | Proyecto Firebase de desarrollo (o al menos dominios autorizados y proveedores distintos) |
| Datos | Nunca copiar datos reales a dev sin anonimizar |
- **CAMBIO ARQUITECTÓNICO RECOMENDADO (CA-3)**: separación en proyectos distintos dev/prod. *Motivo*: pruebas
  contra datos reales y credenciales de administrador en laptops. *Riesgo que elimina*: modificación/borrado
  accidental o malicioso de producción desde desarrollo. *Impacto*: crear proyecto/SA/secretos/servicios y
  datos de prueba. *Esfuerzo*: medio. Paso intermedio barato: dataset dev + SA dev + FTP dev.

---

## Fase 14 — CI/CD

| Área | Riesgo | Control |
|---|---|---|
| Disparador | Despliegues manuales con cuentas personales | **Cloud Build trigger** desde GitHub (`main`, tras PR aprobado); sin `gcloud run deploy` manual en producción |
| Cuenta de Cloud Build | SA por defecto (Compute/Cloud Build) con permisos amplios | SA de build dedicada: `artifactregistry.writer`, `run.developer` solo sobre los 2 servicios, `iam.serviceAccountUser` solo sobre las SAs de ejecución; nada de Editor |
| Artifact Registry | Imágenes modificables/expuestas | Repo privado; solo la SA de build escribe; **Artifact Analysis** (escaneo de vulnerabilidades) activado; políticas de limpieza |
| Dockerfile | Bases sin fijar | Fijar por **digest** (`python:3.14-slim@sha256:…`, `node:24-alpine@sha256:…`); contenedor sin root (hecho) |
| Variables de build | `NEXT_PUBLIC_*` incrustadas | Aceptable (públicas); jamás secretos como `--build-arg` |
| Dependencias Python/npm | Vulnerabilidades y cadena de suministro | `requirements.txt` fijado (hecho); `package-lock.json` (hecho); `pip-audit`, `npm audit --omit=dev`; **Dependabot**; `npm ci` en builds |
| Secretos en repo | Fugas | GitHub **push protection** + `gitleaks` en CI |
| GitHub | Cambios sin revisión | Protección de `main`: PR + 1 revisión + checks verdes, sin force-push; 2FA obligatoria en la organización |

**Validaciones automáticas antes de desplegar** (todas deben pasar):
1. `python -m unittest discover -s tests` (ya 74 pruebas) + las nuevas de seguridad (matriz de roles, path
   traversal, token, rutas sin auth).
2. `pip-audit -r backend/requirements.txt` y `npm audit --omit=dev --audit-level=high`.
3. `npx tsc --noEmit`, `npm run lint`, `npm run build`.
4. `gitleaks detect` sobre el diff/historial.
5. Construcción de imágenes + escaneo (Trivy o Artifact Analysis; bloquear críticas/altas).
6. Comprobación de que `/docs` responde 404 con `ENVIRONMENT=production` (prueba de humo del contenedor).
7. Verificación de que ningún servicio queda con la SA por defecto.

---

## Fase 15 — Monitoreo y alertas

Base: logs estructurados (Fase 11) + métricas basadas en logs + política de alertas en Cloud Monitoring.

| Alerta | Fuente / filtro (ejemplo) | Umbral inicial | Acción |
|---|---|---|---|
| Picos de 401 | Cloud Run `httpRequest.status=401` | > 50 en 5 min | Revisar abuso/token inválido; posible bot |
| Picos de 403 | `httpRequest.status=403` + `security_event="authz_denied"` | > 20 en 5 min por usuario | Posible intento de acceso entre organizaciones |
| **Intentos entre organizaciones** | evento `authz_denied` con `org` ≠ roles del usuario | ≥ 3 por usuario en 10 min | Notificar y revisar la cuenta |
| Muchas eliminaciones | consulta sobre `auditoria`: `COUNT(accion IN ('DELETE_RECORD','DELETE_FIELD')) por usuario > 20 / 10 min` | umbral | Aviso inmediato; considerar bloquear usuario |
| Fallos FTP | logs `ftp_error`/excepciones de `ftp_service` | > 5 en 10 min | Revisar credenciales, bloqueo por IP del hosting, certificado |
| Errores BigQuery | `severity>=ERROR` con `bigquery`/5xx | > 10 en 5 min | Permisos, cuota, esquema |
| Picos de tráfico | `request_count` de Cloud Run | > 5× línea base | Abuso/DoS |
| Picos de costo | Alertas de presupuesto (50/90/100 %) + `INFORMATION_SCHEMA.JOBS` por etiqueta `app=catalog-manager` | según presupuesto | Revisar consultas costosas |
| Cambios IAM | Cloud Audit Logs (Admin Activity): `SetIamPolicy`, `CreateServiceAccountKey`, cambios en ACL de datasets (`google.cloud.bigquery.v2.DatasetService.UpdateDataset`) | cualquier evento | Notificar a seguridad |
| Acceso a secretos | Data Access audit logs de Secret Manager (`AccessSecretVersion`) por identidad ≠ SA de la app | cualquier evento | Investigar |
| Disponibilidad | *Uptime check* a `/health` | 2 fallos | Guardia |

Canales: correo del equipo + chat; propietario de cada alerta definido en la tabla de acción.

---

## Riesgos adicionales detallados

### R-01 — Cloud Run público (`allUsers`)
- **Escenario**: bots/escáneres llaman a rutas sin token; un bug de autorización quedaría expuesto a internet.
- **Impacto**: abuso de costo, enumeración, explotación de cualquier fallo.
- **Solución**: Fase 9 + test "toda ruta (salvo `/health` y `/`) exige token" (Fase 5) + `max-instances`.
- **Comprobar**: `curl <backend>/catalogs` → 401; `curl <backend>/docs` → 404.

### R-05 — Acceso cruzado entre organizaciones (vista de conjunto)
- **Escenario**: usuario de Granauto cambia IDs en URL/API para leer/modificar Mena.
- **Estado** (registro del 2026-10-19): bloqueado por `check_org_permission` derivado del catálogo **[CÓDIGO]**; en el código local actual lo hace `authorize_catalog`; riesgo residual por
  nuevas rutas sin el chequeo y por el caché de roles (≤60 s tras revocación; se vacía al asignar/revocar).
- **Solución**: Fase 3 (`authorize_catalog`) + matriz de pruebas automatizada en CI.
- **Comprobar**: la matriz completa en verde; revisión de PR que añada rutas.

### R-06 — Compromiso de la cuenta de servicio del backend

> Registro del 2026-10-19. El riesgo y las mitigaciones 1, 2 y 4 asumen la cuenta dedicada `catalog-manager-api` del plan Cloud Run, que pasó a **LEGADO** (A-26). El código local posterior (desde 2026-10-22) exige en producción una credencial JSON de la cuenta compartida `autoinsights@` mediante `GOOGLE_SERVICE_ACCOUNT_JSON`, única identidad aceptada por ese flujo; `docs/despliegue-railway-completo.md` documenta que esa identidad no cumple aislamiento ni mínimo privilegio y que el riesgo fue aceptado. Por tanto, «Sin claves JSON» y «Mínimo privilegio ya aplicado» no describen ese flujo posterior. Acciones relacionadas en la Fase 16: A-12, A-32 y A-33 (parciales) y A-36 (proceso). El riesgo no está cerrado. Las revisiones IAM posteriores son evidencia histórica, no prueba del runtime actual; la identidad de runtime en producción permanece **NOT VERIFIED**.

- **Escenario**: RCE/SSRF en el backend, imagen manipulada o despliegue malicioso permiten usar el token de
  metadatos de la SA.
- **Impacto**: lectura/modificación de **todos** los catálogos de las 8 ubicaciones; auto-asignación de roles
  (`usuario_organizacion`), borrado de auditoría, lectura de los 2 secretos FTP.
- **Solución (capas)**:
  1. Sin claves JSON; nadie con `iam.serviceAccountUser`/`run.admin` sobre esa SA salvo el pipeline (Fase 14).
  2. Mínimo privilegio ya aplicado; **no** agregar roles (sin `dataOwner`, sin `bigquery.admin`).
  3. CA-2 (auditoría fuera del alcance de la SA) y CA-1 (SA por organización) como endurecimiento.
  4. Alertas de IAM y de uso anómalo de la SA (Fase 15); revisar *Cloud Audit Logs* de `catalog-manager-api`.
  5. Binary Authorization / firma de imágenes (opcional, madurez).
  6. Revisión de dependencias (Fase 14) para reducir RCE.
- **Comprobar**: `gcloud iam service-accounts keys list --iam-account=<sa> --managed-by=user --project=base-maestra-gn --account=bdccenter@grupogranauto.mx` sin claves de usuario; la SA no puede
  `bigquery.datasets.update` ni crear otras SAs; prueba de "contención": con la SA, intentar leer otro dataset
  no autorizado → 403.

### R-10 — Clave de Firebase y dominios
- **Riesgo**: la API key del navegador sin restricciones permite abusar de cuota/enumeración.
- **Solución**: restringir por referrer y por APIs (Identity Toolkit, Secure Token); limitar dominios
  autorizados al de producción; deshabilitar proveedores no usados (1.1).
- **Comprobar**: llamada con otro `Referer` → 403.

### R-11 — Abuso y limitación de tasa
- **Riesgo/escenario**: un usuario autenticado (o un atacante con tokens inválidos) satura exports, importaciones,
  subidas o la verificación de token (descarga certificados por petición, ~0,2 s de latencia saliente).
- **Solución**: (1) caché de certificados y rechazo temprano de tokens mal formados; (2) límite **por usuario**
  (clave = `usuario_id`) en memoria por instancia (p. ej. `slowapi`): lecturas 300/min, subidas 30/min, export 10/min,
  importar 5/min, creación de catálogo 10/h; (3) `max-instances` y `concurrency`; (4) opcional Cloud Armor con
  balanceador si hay tráfico hostil real.
- **Comprobar**: prueba de carga ligera → 429 al superar el límite y alerta de Fase 15.

### R-12 — Rotación y vida de credenciales
Ver Fase 8; además: tokens Firebase de 1 h; cookie de sesión de 1 h; sin sesiones largas.

### R-14 — Backups
Ver Fase 12.

### R-15 — DEV/PROD
Ver Fase 13.

### R-16 — Cadena de suministro
Ver Fase 14.

### R-17 — Cuentas administrativas, MFA y uso de Owner **[CONSOLA]**
- **Riesgo**: la preparación del despliegue requirió cuentas distintas (`gduran`, `drivera`, `bdccenter`,
  `aarellano`) porque los permisos están repartidos; `bdccenter@` podría ser una cuenta **compartida/funcional**
  con permisos amplios (confirmar quién es su titular); existe un único Owner; `drivera` reúne
  `organizationAdmin`, Editor, `bigquery.admin`, `iam.serviceAccountAdmin` (lectura del IAM del 2026-10-17).
- **Escenario**: phishing/robo de una cuenta con permisos amplios sin MFA = control del proyecto y de los datos.
- **Solución**: (1) Verificación en 2 pasos **obligatoria** en todo el dominio, llaves de seguridad (FIDO2) para
  administradores; (2) **no** usar cuentas compartidas: identificar al titular de `bdccenter@` y reemplazarla por
  personas con roles nominales o por una cuenta de break-glass con MFA física y alerta de uso; (3) **Owner/
  organizationAdmin no para el trabajo diario**: usar cuentas separadas para administración y para trabajo, con
  elevación temporal (*Privileged Access Manager* o roles condicionados por tiempo); (4) segundo Owner de respaldo;
  (5) revisión trimestral de `get-iam-policy`; (6) quitar `bigquery.admin` permanente a cuentas que solo
  desarrollan.
- **Comprobar**: informe de 2SV de Workspace al 100 %; `get-iam-policy` sin cuentas personales con Owner;
  alerta de uso de la cuenta break-glass.

---

## Fase 16 — Plan de acción

Responsables: **Dev** = equipo de desarrollo (tú + asistente); **GCP** = administrador de Google Cloud
(drivera/aarellano); **WS** = administrador de Workspace; **Host** = Neubox/admin del FTP; **Seg** = responsable de seguridad.
Estados: Pendiente · En curso · Hecho · Por verificar.

| ID | Acción | Riesgo actual | Prioridad | Esfuerzo | Responsable | Dependencias | Estado |
|---|---|---|---|---|---|---|---|
| A-01 | Centralizar `safe_filename`/`safe_dir` en `ftp_service` y usarlas en subir/renombrar/borrar/existe; sanear nombre nuevo del renombrado; validar IMAGEN en create/update (R-03) | Path traversal entre organizaciones | **CRÍTICA** | Bajo | Dev | — | Corregido |
| A-02 | Validar `email_verified`, proveedor `google.com`, dominio, `activo`; no auto-crear usuarios; `iss`; caché de certificados (R-02) | Escalamiento a SUPER_ADMIN / usuarios espurios | **CRÍTICA** | Medio | Dev | Decisión de dominios permitidos | Corregido |
| A-03 | Dejar solo Google en Firebase Auth; revisar dominios autorizados (1.1) | Cuentas falsificadas | **CRÍTICA** | Bajo | GCP/Dev | — | Corregido (2026-10-19; ver `docs/firebase-auth.md`) |
| A-04 | Conceder `secretAccessor` a `ftp-*` (binding condicional) | Backend no arranca / acceso a secretos | **CRÍTICA** (bloqueante) | Bajo | GCP | — | Corregido (verificado; ver `docs/pendiente-owner.md`) |
| A-05 | Rotar la contraseña FTP y crear usuario FTP enjaulado a `Fotos/` (R-03/R-18) | Robo de credencial / acceso al hosting | **CRÍTICA** | Bajo | Host + Dev | A-04 | **Cancelada**: no hay autorización para crear otra cuenta FTP/FTPS en el hosting. Producción sigue con la credencial actual (`FTP_USER` / `FTP_PASSWORD` en Railway); riesgo residual abierto |
| A-06 | Protección contra adopción de tablas: etiqueta `managed_by`, rechazo si existe sin etiqueta, verificación antes de DML/ALTER/DROP (R-04) | Alteración/lectura de tablas de BI | **ALTA** | Medio | Dev | — | Corregido (2026-10-20): 4 tablas migradas, 0 tablas ajenas modificadas; `nis_fandi` aún sin crear (nacerá etiquetada). Ver `docs/tablas-administradas.md` |
| A-07 | Endurecer subidas: tope por `Content-Length` y lectura en trozos, firmas MIME, recodificación, política de sobrescritura (R-08) | Memoria/archivos maliciosos/pérdida de fotos | **ALTA** | Medio | Dev | Decidir Pillow como dependencia | Corregido (2026-10-21; Pillow 13.0.0; ver `docs/imagenes-seguridad.md`) |
| A-08 | Rol mínimo y límites (tamaño/filas) en `preview-file` e importaciones (R-08) | Abuso de recursos | **ALTA** | Bajo | Dev | — | Corregido (2026-10-21; ver `docs/importaciones-seguridad.md`) |
| A-09 | `maximum_bytes_billed`, etiquetas de job, límite/paginación servidor en records/export (R-07) | Costo y DoS | **ALTA** | Medio | Dev | — | Corregido (2026-10-21; smoke test real con `bdccenter`; ver `docs/consultas-bigquery.md`) |
| A-10 | Manejador global de errores sin `str(error)` + `request_id` (R-09) | Fuga de información | **ALTA** | Bajo | Dev | — | Corregido (2026-10-21; ver `docs/manejo-errores.md`) |
| A-11 | Verificación en 2 pasos obligatoria, llaves FIDO para admins; revisar `bdccenter@`; separar cuentas Owner/diario (R-17) | Toma de control de la plataforma | **CRÍTICA** | Medio | WS + GCP | — | Parcial (2026-10-21): backend sin bypass verificado y procedimiento de alta/baja documentado; falta verificar/exigir 2SV por un administrador de Workspace (ver `docs/mfa-administradores.md`) |
| A-12 | Auditoría de IAM (1.2, 1.3): Editor en SAs por defecto, claves JSON de usuario, `allUsers` | Privilegios heredados/claves vivas | **ALTA** | Medio | GCP | — | Parcial (2026-10-21): inventario de IAM (**fe de erratas A-36**: el inventario original reportó 0 claves de usuario por un error de inventario; hay 16 USER_MANAGED en 8 cuentas de `base-maestra-gn` y 43 en 24 cuentas de los 7 proyectos, ya existentes antes de A-12; A-36 hizo el inventario correcto); la cuenta de Catalog Manager mantiene mínimo privilegio; sin cambios en GCP (`bdccenter` no puede modificar IAM y el IAM de la organización no es visible). La reducción la decide un Owner (ver `docs/iam-auditoria.md`) |
| A-13 | Restringir la API key de Firebase por referrer/APIs (R-10) | Abuso de cuota | **MEDIA** | Bajo | GCP | Dominio final | Corregido (2026-10-21; key restringida a `localhost:3000` y al `authDomain` y a Identity Toolkit + Secure Token; falta agregar la URL productiva antes del deploy, ver `docs/firebase-api-key.md`) |
| A-14 | Cabeceras de seguridad + CSP (Report-Only → enforce) (Fase 10) | XSS/clickjacking | **MEDIA** | Medio | Dev | URL de fotos/API | Corregido (2026-10-21; CSP con nonce en modo enforce + cabeceras en frontend y API; falta HSTS definitivo y reconstruir con la URL productiva, ver `docs/headers-seguridad.md`) |
| A-15 | Limitación de tasa por usuario + caché de certificados (R-11) | Abuso | **MEDIA** | Medio | Dev | A-02 | Corregido (2026-10-21; limitador en memoria **por instancia** con límites por categoría y cubo de fallos de autenticación por IP; ver `docs/rate-limiting.md`. Antes del deploy: fijar `RATE_LIMIT_TRUSTED_PROXY_HOPS` y revisar `max-instances`, A-26) |
| A-16 | Ampliar `auditoria` (email, rol, resultado, IP, request_id) y registrar denegaciones/errores; log estructurado (R-13) | Sin rastro de ataques | **ALTA** | Medio | Dev | — | Corregido (2026-10-21; servicio central, acciones/resultados normalizados, `request_id`, metadata sanitizada, 6 columnas nuevas; sin IP a propósito; fail-open y riesgo residual → A-32; ver `docs/auditoria.md`) |
| A-17 | `authorize_catalog` único + matriz de pruebas rol×organización×endpoint en CI (Fase 3/5) | Regresión de autorización | **ALTA** | Medio | Dev | — | Corregido (2026-10-21; `authorize_organization`/`authorize_catalog` con matriz única, organización real resuelta en el servidor, rechazos auditados; matriz de pruebas por ASGI; ver `docs/autorizacion.md`) |
| A-18 | Test que falla si una ruta no exige autenticación (excepto `/health`, `/`); reducir `/` (Fase 5) | Endpoint abierto accidental | **MEDIA** | Bajo | Dev | — | Corregido (2026-10-21; manifiesto explícito de las 39 rutas (método + plantilla) con guardia en CI que falla ante una ruta o método nuevo sin clasificar; 401/403/404/429/preflight/auditoría/trabajo caro probados sobre las rutas reales; `/` sigue público y expone nombre/versión/entorno, su reducción queda pendiente; ver `docs/pruebas-autorizacion-rutas.md`) |
| A-19 | Quitar o proteger `GET /images/ftp-test` en producción | Información de infraestructura | **MEDIA** | Bajo | Dev | — | Corregido (2026-10-21; ruta eliminada de la API: 404 incluso con SUPER_ADMIN, sin conexión al FTP, fuera de OpenAPI; diagnóstico FTPS solo con herramienta local/QA; ver `docs/despliegue.md`) |
| A-20 | Backups: time travel 7 días, snapshots diarios de tablas críticas, dataset `backup` aislado, simulacro (Fase 12) | Pérdida de metadatos/datos | **ALTA** | Medio | GCP + Dev | — | **Parcial** (2026-10-22; BigQuery: snapshots de las 7 tablas de control y de los catálogos administrados en `catalog_manager_backups` (aislado, sin acceso de la app), retención 30 d/12 sem/12 m, backup y restore verificados con `scripts/backup_catalog_manager.py`; RPO 24 h. **Pendiente**: imágenes del FTPS sin respaldo verificable (A-05/hosting), copia externa a GCS y job programado al desplegar; ver `docs/backups-recuperacion.md`) |
| A-21 | Separar DEV de PROD (dataset dev + SA dev + FTP dev + suplantación local) (Fase 13) | Pruebas sobre datos reales | **ALTA** | Medio | Dev + GCP | — | **Parcial** (2026-10-22; entorno `development`/`test`/`production` centralizado y nunca production por omisión; DEV y PROD no se mezclan: validación al arrancar, guardia por consulta a BigQuery, clientes reales bloqueados en TEST, scripts exigen `--environment production`, validación en el frontend; datasets DEV sintéticos `catalog_manager_dev` y `raw_catalogos_dev`. **Pendiente**: proyecto de GCP, Firebase y cuenta de servicio DEV dedicados, secretos `dev-*` y FTP DEV; DEV y PROD aún comparten `base-maestra-gn` y Firebase Auth; ver `docs/entornos-dev-prod.md`) |
| A-22 | CI/CD: Cloud Build trigger, SA de build mínima, escaneo, `pip-audit`/`npm audit`, `gitleaks`, imágenes por digest (Fase 14) | Cadena de suministro/despliegue manual | **ALTA** | Alto | Dev + GCP | A-21 | **Parcial** (2026-10-22; CI completo y validado en local, sin ejecutar en GitHub: escaneo de secretos propio, reglas de seguridad de los workflows con pruebas negativas, backend/frontend/lint/tipos/build, imágenes etiquetadas por SHA sin push, permisos `contents: read`, sin secretos ni llaves JSON; CD preparado y **bloqueado** (fail-closed). **Pendiente**: WIF, cuenta de despliegue, proyecto DEV (A-21), Cloud Run/digest (A-26), checks obligatorios y entornos protegidos (A-23), auditoría de dependencias (`npm audit` hoy reporta 1 crítica y 6 altas; sin `pip-audit`); ver `docs/ci-cd.md`) |
| A-23 | GitHub: protección de `main`, secret scanning/push protection, Dependabot, 2FA (Fase 14) | Código/secretos | **ALTA** | Bajo | Dev/Seg | — | **Parcial** (2026-10-22; política objetivo y secuencia segura documentadas en `docs/github-protecciones.md`, con checks esperados y comprobaciones anti-bloqueo. **No se aplicó ni se auditó nada en GitHub**: no hay `gh` ni sesión de administrador. Pendiente: ruleset de `main` (PR, sin force push ni borrado), ajustes de Actions, checks obligatorios tras el primer push/CI (A-22), revisor independiente y `CODEOWNERS` (solo hay un autor), protección de `production`, funciones de seguridad de GitHub) |
| A-24 | Alertas (401/403/cross-org/eliminaciones/FTP/BigQuery/costo/IAM/secretos) (Fase 15) | Detección tardía | **ALTA** | Medio | GCP + Dev | A-16 | **Parcial** (2026-10-22; eventos operativos JSON con campos fijos y sin datos sensibles (`app/utils/ops_events.py`: auditoría fallida, arranque rechazado, errores, BigQuery, FTPS, pico de 403 y de 429), script `scripts/configure_monitoring_alerts.py` (dry-run, solo `bdccenter`, alcance cerrado, fail-closed sin canal) y runbook, todo probado con dobles. **No se creó nada en GCP**: sin Cloud Run (A-26), sin canal de notificación aprobado, umbrales provisionales y sesión de `bdccenter` caducada para inventariar; ver `docs/monitoreo-alertas.md`) |
| A-25 | Presupuesto con alertas 50/90/100 % | Sobrecosto | **MEDIA** | Bajo | GCP/Finanzas | — | **Parcial** (2026-10-22; script `scripts/configure_budget_alerts.py` (dry-run, solo `bdccenter`, proyecto fijo, solo crea, exige monto/moneda/canal/permiso y no habilita la API), umbrales 50/90/100 %, etiquetas de jobs `application`/`environment` y documentación, probados con dobles. **No se creó ningún presupuesto**: `bdccenter` no tiene permiso sobre la cuenta de facturación, la API de presupuestos está deshabilitada y el monto, la moneda y el canal están pendientes. El presupuesto mide el gasto total del proyecto compartido, no solo el de Catalog Manager; ver `docs/presupuesto-costos.md`) |
| A-26 | Cloud Run: `max-instances`, `concurrency`, SA distinta para frontend, `allUsers` solo invoker (Fase 9) | Abuso/privilegio | **ALTA** | Bajo | GCP | A-04 | **LEGADO** (plan Cloud Run no ejecutado; producción observada posteriormente en Coolify). Estado previo: **Parcial** (2026-10-22; Catalog Manager **no está desplegado**. Preparado y probado: `scripts/deploy_cloud_run.py` (dry-run por defecto; proyecto, servicio `catalog-manager-api-prod` y runtime SA fijos; rechaza la cuenta de Compute por defecto, imágenes sin digest/`:latest`/`--source`, max instances sin definir, `development`, secretos en texto o sin versión fija), valores provisionales (max 3, min 0, concurrencia 10, 300 s, 1 CPU/1 GiB, ingress `all`), residuales multi-instancia de A-15 y A-17 y rollback documentados en `docs/cloud-run-seguridad.md`. **Pendiente**: imagen por digest en Artifact Registry, WIF/SA de despliegue (A-22), URL de producción, decisión y permiso del invoker público (A-12), validación del proxy/IP y QA en un Cloud Run real, versiones de secretos (A-27)) |
| A-27 | Cambiar `secretAccessor` a versiones fijas y procedimiento de rotación documentado (Fase 8) | Rotación sorpresa | **MEDIA** | Bajo | GCP/Dev | A-04 | **Corregido** (2026-10-22; todo despliegue de producción pasa por `scripts/deploy_cloud_run.py`: versiones numéricas fijas de `ftp-user`/`ftp-password` (allowlist cerrada; `latest` y `credenciales-json` imposibles), la versión debe existir y estar ENABLED, validación solo con metadata (sin leer payloads); rollback y rotación documentados en `docs/secretos-versiones.md`; sin referencias operativas a `latest`. Sin cambios en GCP; Catalog Manager sigue sin desplegarse (A-26) y no se rotó nada (A-05)) |
| A-28 | Orden de borrado (registro primero, luego imágenes) o papelera de imágenes (Fase 6) | Pérdida de fotos | **MEDIA** | Bajo | Dev | A-01 | **Corregido** (2026-10-22; `approve_permanent_deletion` valida en el servidor y la propiedad A-06 en cada intento, marca `DELETING`, borra la tabla con `delete_table` (no `DROP` con la referencia incrustada), deja la constancia `TABLE_DELETED`, borra campos y **la fila principal al final**; fallos parciales reintentables e idempotentes, tabla ausente sin constancia = 409 (solo se continúa confirmándolo), tabla reemplazada nunca se borra, reactivar/rechazar bloqueados mientras está en curso, auditoría del avance, sin tocar FTPS ni respaldos; probado con un doble con estado e inyección de fallos; ver `docs/eliminacion-catalogos.md`. **Requiere** aplicar `scripts/migrate_catalog_delete_state.py` (columna `borrado_estado`) antes del primer despliegue: no aplicada en GCP). **Registros e imágenes**: `DELETE …/records/{id}` elimina primero la fila en BigQuery (constancia durable previa en `imagenes_pendientes`) y después MUEVE la imagen a `_papelera` (rename, sin borrado definitivo ni purga); si el FTPS falla la imagen queda en su sitio y la limpieza pendiente se reintenta (`POST /admin/image-cleanup/retry`, idempotente, sobrevive a reinicios e instancias); imagen compartida protegida, rutas/otra organización bloqueadas; ver `docs/eliminacion-registros-imagenes.md`. **Requiere** aplicar `scripts/migrate_image_cleanup_table.py` antes del primer despliegue: no aplicada en GCP) |
| A-29 | Lista de nombres de campo reservados y tests de inyección de identificadores (Fase 4) | Colisión/errores | **BAJA** | Bajo | Dev | — | **CORREGIDO** (2026-10-22). Utilidad central `backend/app/utils/sql_identifiers.py`: campos nuevos `[A-Za-z][A-Za-z0-9_]{0,63}`, reservados (columnas internas + pseudocolumnas de BigQuery) sin distinguir mayúsculas, duplicados sin distinguir mayúsculas, tipos por allowlist, columnas siempre entre comillas invertidas y parámetros posicionales; las cabeceras de importación no pueden controlar el SQL. Campos legacy intactos (sin renombrar ni ALTER). Ver `docs/nombres-campos-seguros.md`. |
| A-30 | Decidir política de exportación para VIEWER y clasificación de fotos como públicas (Fase 0/7) | Exposición de datos personales | **MEDIA** | Bajo | Negocio/Seg | — | **PARCIAL** (2026-10-22). Aplicado: la exportación solo lee y entrega columnas del esquema (sin `SELECT *` ni columnas internas), scope por catálogo del servidor, límites A-09, auditoría sin datos, CSV neutraliza también `-`, y las respuestas de imagen ya no devuelven `ftp_path`. **Pendiente de decisión de Negocio/Seg**: si VIEWER debe exportar (hoy sí, matriz A-17) y si las fotos activas pueden ser públicas. **Pendiente del Owner del hosting**: bloqueo HTTP de `_papelera`, sin listado de directorios y validación con archivo sintético. Ver `docs/exportacion-fotografias.md` |
| A-31 | Revocación inmediata de tokens (`check_revoked`) — CA-5 | Ventana de 1 h tras baja | **BAJA** | Medio | Dev | A-02 | **PARCIAL** (2026-10-22). Implementado y probado `check_revocation` (equivale a `check_revoked=True`: usuario eliminado, deshabilitado o `iat` < `validSince`; falla cerrada 503; sin llaves JSON; una consulta por token cada 60 s por instancia; frontend cierra sesión ante 401). Apagado por defecto (`TOKEN_REVOCATION_CHECK=off`): para cerrar falta conceder `roles/firebaseauth.viewer` a la cuenta de runtime y activar `enforce` al desplegar. Mientras tanto la baja local (`activo=false`) bloquea en ≤ 60 s. Ver `docs/revocacion-tokens.md` |
| A-32 | CA-2: auditoría append-only vía Cloud Logging + sink | Manipulación de auditoría | **MEDIA** | Medio | Dev + GCP | A-16 | **PARCIAL** (2026-10-22). Implementada y probada la copia append-only (`app/utils/audit_archive.py`: mismo `event_id`/`request_id`, sin valores de negocio, hash de la fila, emitida antes del INSERT y sin recursión) y `scripts/configure_audit_archive.py` (dry-run, solo-crear, sin lock ni IAM). **Falta el destino real**: `bdccenter` no tiene `logging.buckets.create`/`logging.sinks.create`, la retención no está aprobada, no hay Cloud Run de Catalog Manager y el bloqueo del bucket es una decisión irreversible del Owner. Hoy la runtime SA es `WRITER` del dataset (puede modificar `auditoria`). Cambios GCP: ninguno. Ver `docs/auditoria-append-only.md` |
| A-33 | CA-1: cuenta de servicio por organización | Aislamiento por IAM | **BAJA** | Alto | Dev + GCP | A-26 | **PARCIAL** (2026-10-22). Inventario real (11 organizaciones; solo Huerpel y Mena tienen catálogos; cinco comparten `base-maestra-gn.raw_catalogos`), blast radius y 5 arquitecturas evaluadas; recomendación: mantener la SA única y endurecerla (E+A), con D+B como piloto posterior. No se crearon SAs ni IAM: B no reduce el compromiso de la runtime, C cuesta N servicios para 2 organizaciones, y `bdccenter` no puede `setIamPolicy`; depende de A-26 y A-12. **Fe de erratas A-36**: A-33 había afirmado que la runtime tenía `secretAccessor` a nivel proyecto sin evaluar la condición IAM; A-36 confirmó que está condicionado a `ftp-*` (A-04 vigente; el exceso de secretos es de la cuenta Compute por defecto). Ver `docs/identidades-por-organizacion.md` |
| A-34 | CA-4: fotos privadas en Cloud Storage con URLs firmadas | Confidencialidad de fotos | **BAJA/MEDIA** | Alto | Dev + Negocio | A-30 | **PARCIAL** (2026-10-22). Preparado y probado (sin conectar a las rutas): `GcsImageStorage` (nombres opacos del servidor, precondiciones de generación, papelera privada con copia+verificación+borrado idempotente, sin respaldo a FTPS ni URL pública) y `scripts/configure_private_image_bucket.py` (dry-run, UBLA=ON, PAP=enforced, solo-crear). **Falta**: bucket y ubicación aprobados, IAM de la runtime (`bdccenter` solo puede crear/listar buckets), decisión de negocio A-30, migración de metadatos y de las fotos legacy. La app no muestra ni sirve fotos: no se crearon URLs firmadas. Cambios GCP: ninguno. Ver `docs/fotografias-privadas-gcs.md` |
| A-35 | Certificado FTP para `ftp.bi-grupogranauto.mx` y FTP plano desactivado en el servidor | Degradación a texto plano | **MEDIA** | Bajo | Host | — | **PARCIAL** (2026-10-22). Cliente endurecido y probado: contexto TLS explícito (CERT_REQUIRED, nombre, TLS ≥ 1.2), AUTH TLS antes del login, PROT P, cierre y aborto ante cualquier fallo, y `FTP_SECURITY=plain` rechazado en producción/servidor real (el arranque de producción lo rechaza). Verificación real de solo lectura: `svgs422.serverneubox.com.mx` con certificado válido (Let's Encrypt, TLS 1.3, vence 2026-12-11). **Pendiente del Host**: el alias `ftp.bi-grupogranauto.mx` no coincide con el certificado, y el servidor acepta `USER` sin TLS (FTP plano no deshabilitado; depende de A-05 por cuenta compartida). Ver `docs/ftps-tls.md` |
| A-36 | Revisión trimestral de IAM, accesos a datasets, usuarios/roles y claves | Deriva de permisos | **MEDIA** | Bajo | Seg | — | **CORREGIDO** (2026-10-22) como proceso: `scripts/quarterly_iam_review.py` (solo lectura, `bdccenter`, 7 proyectos de datos, resumen sanitizado, comparación entre trimestres, con pruebas), `docs/revision-trimestral-iam.md` (cada 3 meses, responsables, checklist, severidades) y primera revisión (`docs/iam-reviews/2026-Q4.json`). Sin cambios en GCP. Hallazgos abiertos para el Owner: 43 llaves USER_MANAGED en 24 cuentas (A-12 reportó 0: error de inventario), Owner/Editor/Token Creator amplios, 6 Cloud Run públicos ajenos. Runtime de Catalog Manager sin llaves y sin acceso a respaldos/DEV; A-04 vigente. NO VERIFICABLE: IAM de la organización y de buckets. Pendiente: sign-off del Owner/Seguridad y próxima revisión (≤ enero 2027) |

**Ya hecho** (para trazabilidad): consultas parametrizadas, validación de identificadores, autorización por
organización derivada del catálogo, allowlist de campos, CORS restringido por entorno, `/docs` oculto en producción,
FTPS con validación, contenedores sin root y sin secretos, cuenta de servicio dedicada con escritura limitada a
8 datasets + `jobUser`, secretos creados en Secret Manager, caché con invalidación, auditoría básica.

---

## Fase 17 — Orden de implementación

> Registro del 2026-10-19: este era el orden previsto antes de publicar. Para el estado posterior de cada acción prevalece la tabla A-xx de la Fase 16: A-05 quedó **CANCELADA** y A-26 pasó a **LEGADO** (plan Cloud Run no ejecutado; producción observada posteriormente en Coolify). El estado en producción permanece **NOT VERIFIED**.

### Antes de publicar (obligatorio)
1. **A-01** path traversal FTP (+ pruebas). 2. **A-02/A-03** identidad (token, `email_verified`, `activo`, sin
auto-crear, solo Google). 3. **A-04** acceso a secretos. 4. **A-05** rotar contraseña FTP y usuario enjaulado.
5. **A-11/A-12** MFA y auditoría rápida de IAM/claves/`allUsers`. 6. **A-06** protección de tablas ajenas.
7. **A-07/A-08/A-09/A-10** subidas, límites de importación, tope de costo, errores genéricos. 8. **A-17/A-18**
matriz de autorización y test de rutas abiertas en CI. 9. **A-26** configuración segura de Cloud Run.
10. **A-16** (mínimo: log estructurado + denegaciones) y **A-25** presupuesto. 11. Prueba de humo (runbook) y
revisión de logs.

### Primera semana tras publicar
A-14 CSP (Report-Only → enforce), A-13 restringir API key, A-15 limitación de tasa, A-24 alertas, A-20 backups y
primer simulacro, A-19 retirar `ftp-test`, A-23 GitHub, A-27 versiones fijas de secretos, A-28 orden de borrado.

### Primer mes
A-21 separación DEV/PROD (dataset + SA + FTP dev), A-22 CI/CD completo, A-32 auditoría append-only,
A-35 certificado FTP definitivo, A-30 decisiones de política, A-29, A-36 (primera revisión de permisos).

### Largo plazo (madurez y gobierno)
A-33 SA por organización, A-34 fotos privadas, A-31 revocación inmediata, Binary Authorization/firma de imágenes,
proyecto Google Cloud dedicado a producción, *Privileged Access Manager*, pruebas de penetración externas
anuales, revisión de seguridad por cada cambio mayor, plan de respuesta a incidentes (contactos, rotación de
credenciales, restauración) y ejercicios semestrales.

---

## Anexo A — Lista de comprobaciones para QA (resumen ejecutable)

| # | Prueba | Resultado esperado |
|---|---|---|
| 1 | Token de otro proyecto Firebase / sin firma / expirado | 401 |
| 2 | Token con `email_verified=false` o proveedor `password` | 401 |
| 3 | Usuario no registrado (cuenta Google cualquiera) | 403 y **no** se crea fila en `usuarios` |
| 4 | Usuario con `activo=false` | 403 |
| 5 | Correo del SUPER_ADMIN sin verificar | 401 (no obtiene SUPER_ADMIN) |
| 6 | VIEWER intenta `POST/PUT/DELETE` records, import, upload | 403 |
| 7 | EDITOR intenta crear tabla/campos/catálogo | 403 |
| 8 | ADMIN de org2 llama a rutas de catálogos de org1 | 403 |
| 9 | `registro_id` de otro catálogo en `/records/{id}` | 404 |
| 10 | `campo_nombre_imagen="../../x"` en `PUT /records` | 400 (y no se mueve ningún archivo) |
| 11 | Subir `.png` con contenido no imagen / 6 MB / `.php.png` | 400 / 413 |
| 12 | Crear catálogo con `tabla_bigquery` de una tabla existente sin etiqueta | 409 |
| 13 | `tabla_bigquery`/`nombre_campo` con `;`, `` ` ``, `--`, espacios | 400 |
| 14 | Consulta que excede `maximum_bytes_billed` | Error controlado, sin costo |
| 15 | Error interno forzado | Mensaje genérico + `request_id` (sin SQL/host) |
| 16 | `GET /docs` en producción | 404 |
| 17 | CORS desde un origen no permitido | Sin `Access-Control-Allow-Origin` |
| 18 | (LEGADO) `gcloud run services get-iam-policy` | Solo `allUsers: roles/run.invoker` |
| 19 | `gcloud secrets get-iam-policy ftp-user --project=base-maestra-gn --account=bdccenter@grupogranauto.mx` | Solo la SA del backend |
| 20 | `gcloud iam service-accounts keys list --iam-account=<sa> --managed-by=user --project=base-maestra-gn --account=bdccenter@grupogranauto.mx` | Vacío |
| 21 | Cabeceras (`curl -I`) | HSTS, nosniff, CSP, frame-ancestors/XFO |
| 22 | Denegación forzada (403) | Evento `authz_denied` en logs y auditoría |
| 23 | Alerta de cambio de IAM | Llega notificación al modificar un binding de prueba |
| 24 | Simulacro de restauración | Tabla restaurada con conteos correctos |

## Anexo B — Comandos de auditoría de solo lectura (para quien administre GCP)
```powershell
# IAM del proyecto y cuentas con roles amplios
gcloud projects get-iam-policy base-maestra-gn --account=bdccenter@grupogranauto.mx --format="table(bindings.role,bindings.members)"
# Claves JSON de usuario en todas las cuentas de servicio
foreach ($sa in (gcloud iam service-accounts list --project base-maestra-gn --account=bdccenter@grupogranauto.mx --format="value(email)")) { "$sa"; gcloud iam service-accounts keys list --iam-account $sa --managed-by=user --project base-maestra-gn --account=bdccenter@grupogranauto.mx --format="value(name)" }
# LEGADO — NO EJECUTAR COMO PROCEDIMIENTO DE PRODUCCIÓN ACTUAL. Servicios Cloud Run públicos y su configuración, de una arquitectura anterior.
# `catalog-manager-api` no aparece como servicio Cloud Run en `base-maestra-gn` (consulta del 2026-11-06), así que su estado actual queda NOT VERIFIED.
# Antes de reutilizar estos comandos, verificar la plataforma actual. No probarlos contra otros servicios para validar la sintaxis.
# Cualquier infraestructura potencialmente compartida: SHARED IMPACT = UNKNOWN; ver un recurso no autoriza a modificarlo.
# FORMAT FIELD NAMES: verified against local SDK schema. LIVE SERVICE VALIDATION: NOT VERIFIED.
gcloud run services list --project base-maestra-gn --account=bdccenter@grupogranauto.mx --format="table(metadata.name,region)"
gcloud run services get-iam-policy <servicio> --region us-central1 --project base-maestra-gn --account=bdccenter@grupogranauto.mx
# Salida mínima: no usar --format=yaml/json ni imprimir `env[].value`. `--format` solo limita lo que se muestra, no lo que descarga gcloud.
gcloud run services describe <servicio> --region us-central1 --project base-maestra-gn --account=bdccenter@grupogranauto.mx --format="value(metadata.annotations.'run.googleapis.com/ingress',spec.template.spec.serviceAccountName)"
# Solo nombres de variables y de referencias a secretos, sin valores (containers[0] = primer contenedor). Nunca leer el secreto referenciado.
gcloud run services describe <servicio> --region us-central1 --project base-maestra-gn --account=bdccenter@grupogranauto.mx --format="value(spec.template.spec.containers[0].env[].name)"
gcloud run services describe <servicio> --region us-central1 --project base-maestra-gn --account=bdccenter@grupogranauto.mx --format="value(spec.template.spec.containers[0].env[].valueFrom.secretKeyRef.name)"
# Accesos amplios a un dataset: respuesta parcial del servidor con `datasets.get` e identidad fijada en el token.
# No usar `bq show`: devuelve toda la metadata y usa la cuenta activa de gcloud (no tiene --account).
# Detecta ciertos accesos amplios; NO sirve para auditar todos los accesos individuales ni reemplaza una auditoría completa de permisos.
# La máscara excluye tipos de principal individuales: una entrada solo con `role` puede corresponder a un principal fuera de la máscara, no a una ausencia de acceso. Los correos con acceso son metadata potencialmente
# sensible e innecesaria para esta comprobación. Un HTTP distinto de 2xx es NOT VERIFIED o ERROR.
$bqHeaders = @{ Authorization = "Bearer $(gcloud auth print-access-token --account=bdccenter@grupogranauto.mx)" }
Invoke-RestMethod "https://bigquery.googleapis.com/bigquery/v2/projects/base-maestra-gn/datasets/catalog_manager?fields=access(role,specialGroup,iamMember,domain)" -Headers $bqHeaders | ConvertTo-Json -Depth 4
# Secretos: solo la política de acceso; no usar `gcloud secrets versions access`.
gcloud secrets get-iam-policy ftp-user --project base-maestra-gn --account=bdccenter@grupogranauto.mx
# Política de organización relevante
gcloud resource-manager org-policies describe iam.allowedPolicyMemberDomains --project base-maestra-gn --effective --account=bdccenter@grupogranauto.mx
# Proveedores de Firebase Auth: solo campos no sensibles, con máscara del lado del servidor (`fields`).
# No descargar `config` ni los proveedores completos para filtrarlos localmente: pueden incluir `hashConfig` o `clientSecret`.
# Un HTTP distinto de 2xx es NOT VERIFIED o ERROR, nunca «0», «vacío» ni «no existe». Más detalle en `docs/firebase-auth.md`.
$t = gcloud auth print-access-token --account=bdccenter@grupogranauto.mx
$h = @{ Authorization = "Bearer $t"; "x-goog-user-project" = "base-maestra-gn" }
$base = "https://identitytoolkit.googleapis.com/admin/v2/projects/base-maestra-gn"
Invoke-RestMethod "$base/config?fields=signIn.email.enabled,signIn.anonymous.enabled,signIn.phoneNumber.enabled,authorizedDomains,multiTenant,mfa.state" -Headers $h | ConvertTo-Json -Depth 4
Invoke-RestMethod "$base/defaultSupportedIdpConfigs?fields=defaultSupportedIdpConfigs(name,enabled)" -Headers $h | ConvertTo-Json -Depth 4
Invoke-RestMethod "$base/oauthIdpConfigs?fields=oauthIdpConfigs(name,enabled)" -Headers $h | ConvertTo-Json -Depth 4   # OIDC
Invoke-RestMethod "$base/inboundSamlConfigs?fields=inboundSamlConfigs(name,enabled)" -Headers $h | ConvertTo-Json -Depth 4   # SAML
```

## Anexo C — Cambios arquitectónicos recomendados (resumen)
| ID | Cambio | Motivo | Riesgo que elimina | Impacto | Esfuerzo | ¿Obligatorio para publicar? |
|---|---|---|---|---|---|---|
| CA-1 | Cuenta de servicio por organización | Aislamiento por IAM | Fuga entre organizaciones ante bug de autorización | Cliente BigQuery por organización, más SAs y permisos | Alto | No |
| CA-2 | Auditoría vía Cloud Logging + sink a dataset inaccesible para la app | Rastro inmutable | Borrado/alteración de auditoría tras compromiso | Cambia la consulta de la pantalla de Auditoría | Medio | No (recomendado primer mes) |
| CA-3 | Proyectos distintos DEV/PROD | Separar datos y credenciales | Pruebas destructivas sobre producción | Nuevo proyecto, SAs, secretos y servicios | Medio | No (paso intermedio con dataset dev sí recomendado) |
| CA-4 | Fotos privadas en Cloud Storage con URLs firmadas | Confidencialidad de datos personales | Descarga pública/enumeración de fotos | Migración de fotos y de consumo (BI/otras apps) | Alto | No (depende de la clasificación de datos) |
| CA-5 | Verificación con Firebase Admin SDK y `check_revoked` | Revocación inmediata | Sesiones vivas hasta 1 h tras la baja | Dependencia y permisos adicionales | Medio | No |
