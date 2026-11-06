# Firebase Authentication: configuración y revisión (A-03)

> **NOTA DE PLATAFORMA:** Al 2026-10-29 este documento daba por producción a **Railway**; las menciones a variables de Railway y al dominio `up.railway.app` corresponden a ese despliegue histórico. **Railway ya no se utiliza y el proyecto fue eliminado.** La producción actual corre en **Coolify**. El dominio actual de producción y su autorización efectiva en Firebase no se verifican en este bloque y permanecen **NOT VERIFIED**.

Regla final:

> **Firebase decide quién puede autenticarse con Google.**
> **Catalog Manager decide qué dominios de correo y qué usuarios registrados pueden entrar.**

## Dos controles distintos (no confundir)

| | Firebase "Authorized domains" | `ALLOWED_EMAIL_DOMAINS` (backend) |
|---|---|---|
| Qué es | Dominios **web** desde los que puede ejecutarse el login | Dominios de **correo** que pueden usar la app |
| Dónde se configura | Consola de Firebase → Authentication → Settings | Variable de entorno del backend (Railway / `.env`) |
| Ejemplos | `localhost`, `catalog-manager-web-xxxx.run.app`, `catalogos.<dominio>` | `grupogranauto.mx`, `huerpel.com`, `mena.com.mx` |
| Autoridad sobre quién entra | No | **Sí** (final) |

No se agregan dominios de correo a los Authorized domains pensando que limitan los
correos: no lo hacen.

## Qué valida el backend (código, A-02 + A-03)

Firma, `exp`, `aud` e `iss` del token → `firebase.sign_in_provider == google.com`
→ `email_verified == true` → correo en un dominio de `ALLOWED_EMAIL_DOMAINS` →
usuario registrado → activo → SUPER_ADMIN solo si el correo ya validado está en
`SUPER_ADMIN_EMAILS`. Un SUPER_ADMIN **no** tiene excepción de dominio: si
`admin@huerpel.com` está en `SUPER_ADMIN_EMAILS`, `huerpel.com` debe estar en
`ALLOWED_EMAIL_DOMAINS`.

### `ALLOWED_EMAIL_DOMAINS`
- Lista separada por comas; se normaliza (minúsculas, sin espacios, sin `@` inicial,
  sin vacíos ni repetidos). Comparación **exacta** del dominio completo: un
  subdominio (`sub.huerpel.com`) se lista aparte.
- `*` y cualquier valor que no sea un dominio (`a@b.com`, `localhost`, rutas…) es un
  error de configuración: el servicio no arranca.
- Vacía: en `ENVIRONMENT=production` el servicio no arranca
  (`ALLOWED_EMAIL_DOMAINS debe contener al menos un dominio en producción`);
  en otros entornos significa que no entra nadie. Nunca "todos".
- Agregar dominios: cambiar la variable, sin tocar código. Ejemplo:
  `ALLOWED_EMAIL_DOMAINS=grupogranauto.mx,huerpel.com,mena.com.mx`
  (**en producción se edita la variable `ALLOWED_EMAIL_DOMAINS` del backend en Railway**, ver `docs/runbook-despliegue.md`; el comando de Cloud Run es LEGADO: en Cloud Run con `--update-env-vars "^@^ALLOWED_EMAIL_DOMAINS=a.com,b.com"`; el
  prefijo `^@^` evita que gcloud parta la lista por las comas).
- Valor por defecto del código (si la variable no existe): `grupogranauto.mx`.

## Cuenta de GCP para todo esto

Toda operación de Google Cloud / Firebase / BigQuery / Secret Manager / IAM /
Cloud Run se hace **exclusivamente con `bdccenter@grupogranauto.mx`**
(`--account=bdccenter@grupogranauto.mx`); no se usan ADC personales ni otras
cuentas como alternativa. Si le falta un permiso, se detiene y se reporta.

## Estado verificado de Firebase Auth (2026-10-19, solo lectura con `bdccenter`)

Fuente: Identity Toolkit Admin API de `base-maestra-gn` (`config`,
`defaultSupportedIdpConfigs`, `oauthIdpConfigs`, `inboundSamlConfigs`) y
`getProjectConfig`.

| Proveedor | Estado real | Acción |
|---|---|---|
| Google (`google.com`) | **HABILITADO** (único `defaultSupportedIdpConfig`) | Mantener |
| Email/Password y Email link | **NO HABILITADO** (`signIn.email` ausente; `allowPasswordUser` ausente/falso) | Ninguna |
| Anonymous | **NO HABILITADO** (`signIn.anonymous` ausente; `enableAnonymousUser` ausente/falso) | Ninguna |
| Phone | **NO HABILITADO** (`signIn.phoneNumber` ausente) | Ninguna |
| Facebook, Microsoft, Apple, GitHub, Twitter/X y otros | **NO CONFIGURADOS** (no figuran en `defaultSupportedIdpConfigs`) | Ninguna |
| OIDC / SAML personalizados | **NO CONFIGURADOS** (listas vacías) | Ninguna |
| MFA | Deshabilitado | Ninguna |

No hizo falta modificar nada: Firebase ya estaba en el estado objetivo.

> Atención: sin máscara de campos, la respuesta de `defaultSupportedIdpConfigs`
> **incluye el `clientSecret` del cliente OAuth de Google**. No pegar esa salida en
> chats, tickets ni commits; los comandos de abajo piden al servidor solo los
> campos necesarios.

### Authorized domains (dominios WEB, no de correo)

| Dominio web | Estado | Recomendación |
|---|---|---|
| `localhost` | Presente | Mantener (desarrollo local) |
| `base-maestra-gn.firebaseapp.com` | Presente | Mantener: es el `authDomain` que usa el frontend (`NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN`) |
| `base-maestra-gn.web.app` | Presente (por defecto) | Mantener: dominio de hosting del proyecto; no se puede confirmar que ninguna versión dependa de él |
| URL del frontend de producción (Railway: `catalog-manager-web-prod-production.up.railway.app`) | Debe estar autorizada | verificar en la consola de Firebase (esta auditoría no consultó Firebase) |

No se eliminó ni agregó ninguno.

### Código del frontend

Solo existen `GoogleAuthProvider` y `signInWithPopup`
(`frontend/src/app/login/page.tsx`, `frontend/src/lib/firebase.ts`). No hay
código para email/contraseña, enlace por correo, anónimo, teléfono ni otros
proveedores.

### Revisión manual en consola (alternativa)

Consola de Firebase → proyecto `base-maestra-gn` → **Authentication** →
*Sign-in method* (solo Google habilitado) y *Settings → Authorized domains*.

### Comandos de lectura/cambio por línea de comandos (con `bdccenter`)

> **SEGURIDAD**
>
> No consultar ni imprimir `hashConfig` completo durante revisiones ordinarias.
>
> `hashConfig` puede contener material utilizado para el hash de contraseñas,
> incluido `signerKey`.
>
> Para inventarios y auditorías utilizar máscaras de campos del lado del servidor.

**NO descargar la configuración completa para después filtrarla localmente.** Un
filtro local (`Select-Object`, `jq`, `.campo`) llega tarde: el contenido sensible ya
llegó al equipo. Cada consulta pide al servidor solo sus campos con el parámetro
`fields` y no solicita `hashConfig`, `signerKey`, hashes, salts ni secretos OAuth.

Lectura (necesita `roles/serviceusage.serviceUsageConsumer` y un rol de
Firebase Auth/Editor):
```powershell
$t = gcloud auth print-access-token --account=bdccenter@grupogranauto.mx
$h = @{ Authorization = "Bearer $t"; "x-goog-user-project" = "base-maestra-gn" }
$base = "https://identitytoolkit.googleapis.com/admin/v2/projects/base-maestra-gn"
(Invoke-RestMethod "$base/config?fields=signIn.email.enabled,signIn.phoneNumber.enabled,signIn.anonymous.enabled,mfa.state" -Headers $h) | ConvertTo-Json -Depth 4   # email / phoneNumber / anonymous (ausentes = no habilitados)
(Invoke-RestMethod "$base/config?fields=authorizedDomains" -Headers $h).authorizedDomains
(Invoke-RestMethod "$base/defaultSupportedIdpConfigs?fields=defaultSupportedIdpConfigs(name,enabled)" -Headers $h).defaultSupportedIdpConfigs
(Invoke-RestMethod "$base/oauthIdpConfigs?fields=oauthIdpConfigs(name,enabled)" -Headers $h) | ConvertTo-Json -Depth 4      # OIDC personalizados
(Invoke-RestMethod "$base/inboundSamlConfigs?fields=inboundSamlConfigs(name,enabled)" -Headers $h) | ConvertTo-Json -Depth 4   # SAML
(Invoke-RestMethod "$base/config?fields=multiTenant" -Headers $h) | ConvertTo-Json -Depth 4   # allowTenants ausente = multi-tenant no habilitado
```
Inventario de proveedores por usuario (solo agregados; no imprimir la respuesta por
usuario, ni correos o UID):
```powershell
$users = "https://identitytoolkit.googleapis.com/v1/projects/base-maestra-gn/accounts:batchGet?maxResults=500&fields=users(providerUserInfo/providerId,passwordUpdatedAt,disabled),nextPageToken"
# Si hay nextPageToken, repetir con &nextPageToken=<valor> y contar por proveedor.
```
Deshabilitar (solo después de revisar la lectura anterior). La respuesta de un `PATCH`
también es el recurso actualizado: pedir en ella solo los campos modificados.
```powershell
$body = '{"signIn":{"email":{"enabled":false},"phoneNumber":{"enabled":false},"anonymous":{"enabled":false}}}'
Invoke-RestMethod -Method Patch "$base/config?updateMask=signIn.email.enabled,signIn.phoneNumber.enabled,signIn.anonymous.enabled&fields=signIn.email.enabled,signIn.phoneNumber.enabled,signIn.anonymous.enabled" -Headers $h -ContentType "application/json" -Body $body

# Para cada proveedor distinto de google.com que aparezca habilitado (ejemplo: facebook.com):
Invoke-RestMethod -Method Patch "$base/defaultSupportedIdpConfigs/facebook.com?updateMask=enabled&fields=name,enabled" -Headers $h -ContentType "application/json" -Body '{"enabled":false}'
```

## Estado verificado — 2026-11-06

Solo lectura con `bdccenter`, con máscaras de campos del lado del servidor.

- Google provider: enabled
- Email/password: disabled
- Phone: disabled
- Anonymous: disabled
- OIDC providers: 0
- SAML providers: 0
- Multi-tenant: no habilitado (`multiTenant.allowTenants` ausente). El listado de
  tenants respondió `INVALID_PROJECT_ID`: el número de tenants no quedó verificado.
- MFA: disabled
- Firebase users: 10
- Google-only users: 10
- Password users: 0

Con esta configuración, Catalog Manager no utiliza `signerKey` en su flujo de
autenticación actual.

Conclusión: **ROTATION NOT REQUIRED FOR CURRENT CATALOG MANAGER AUTH FLOW**. Esta
nota describe el estado de esa fecha y el flujo actual; no indica que el valor haya
cambiado.

Reevaluar `hashConfig` / `signerKey` antes de:

- habilitar email/password;
- importar usuarios con contraseña;
- migrar hashes de contraseñas;
- incorporar otro sistema que use password auth en el mismo proyecto Firebase.

## Dominios de correo de los usuarios actuales (verificado 2026-10-19, `bdccenter`)

Consulta de solo lectura (solo dominios y conteos, sin correos):
```sql
SELECT
  LOWER(SPLIT(email, '@')[SAFE_OFFSET(1)]) AS dominio,
  COUNT(*) AS usuarios,
  COUNTIF(activo IS TRUE) AS activos
FROM `base-maestra-gn.catalog_manager.usuarios`
WHERE email IS NOT NULL
GROUP BY dominio
ORDER BY usuarios DESC;
```
Resultado:

| Dominio | Usuarios | Activos | Permitido hoy | Recomendación |
|---|---:|---:|---|---|
| `grupogranauto.mx` | 1 | 1 | Sí (valor por defecto) | AUTORIZAR |

No hay usuarios de ningún otro dominio, así que desplegar con
`ALLOWED_EMAIL_DOMAINS=grupogranauto.mx` no deja fuera a nadie. El único
SUPER_ADMIN configurado (`SUPER_ADMIN_EMAILS`) también es de `grupogranauto.mx`.

Para sumar otra empresa (`huerpel.com`, `mena.com.mx`, …) primero hay que tener
la **decisión de negocio** de que ese dominio puede entrar; no se autoriza por
anticipado ni por existir un usuario. Después:
1. Agregar el dominio a `ALLOWED_EMAIL_DOMAINS` (lista completa, separada por coma):
   (LEGADO, Cloud Run; en producción se edita la variable en Railway) `gcloud run services update catalog-manager-api --region us-central1 --account=bdccenter@grupogranauto.mx --update-env-vars "^@^ALLOWED_EMAIL_DOMAINS=grupogranauto.mx,huerpel.com"`
   (en local, la misma variable en `backend/.env`).
2. Registrar a sus usuarios y roles desde la app (un usuario no registrado recibe 403).
3. Si algún SUPER_ADMIN usa ese dominio, también debe estar en la lista (sin excepciones).
4. No tocar los Authorized domains de Firebase: son dominios web, no de correo.

Valor recomendado hoy: `ALLOWED_EMAIL_DOMAINS=grupogranauto.mx`.
