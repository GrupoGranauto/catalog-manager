# API key web de Firebase (A-13)

## La key web NO es un secreto

`NEXT_PUBLIC_FIREBASE_API_KEY` viaja dentro del JavaScript del navegador por diseño: cualquiera
que abra la aplicación puede copiarla. **No** se oculta, no se mueve a Secret Manager, no se
sirve desde el backend y no se rota solo por estar visible. Lo que se hace es **limitar qué
puede hacer quien la copie**:

```text
key pública → restricción de sitio web (HTTP referrers) → restricción de APIs (solo Firebase Auth)
```

Y **no sustituye** a la autenticación. Una restricción de referrer es una capa adicional: la
cabecera `Referer` puede falsificarse fuera de un navegador (las pruebas de A-13 lo hicieron
con una simple petición HTTP), así que la restricción de **APIs** es la parte que más pesa. Los controles
principales siguen siendo: Firebase Auth, validación del JWT en el backend, usuario activo,
`ALLOWED_EMAIL_DOMAINS`, roles por organización y la propiedad de tablas (A-06).

El valor de la key no se copia a este repositorio, a la documentación, a pruebas ni a logs
(`frontend/.env.example` lleva el valor vacío; `.env.local` está ignorado por Git).

## La key de Catalog Manager

| | |
|---|---|
| Nombre en la consola | `Browser key (auto created by Firebase)` |
| Recurso | `projects/573195873234/locations/global/keys/3e755b54-1290-4f43-a603-65cb36bcec2a` |
| Cómo se identificó | su valor es idéntico al de `frontend/.env.local` (comparación local, sin imprimirlo) |
| App web de Firebase que la usa | `catalog-manager-web` (la **única** app web del proyecto; 0 apps Android/iOS) |
| `authDomain` | `base-maestra-gn.firebaseapp.com` |

No se tocó ninguna de las otras 7 claves del proyecto (Gemini, Text-to-Speech y Maps de otros
sistemas): ninguna tiene restricción de aplicación (ver "Hallazgos derivados").

## Antes y después (2026-10-21, `bdccenter`, `base-maestra-gn`)

| | Antes (creada 2026-09-11) | Después |
|---|---|---|
| Restricción de aplicación | `browserKeyRestrictions` **vacía**: cualquier sitio podía usarla | solo estos referrers: `http://localhost:3000/*` y `https://base-maestra-gn.firebaseapp.com/*` |
| Restricción de APIs | 27 APIs (Realtime Database, Hosting, Rules, Cloud SQL Admin, Datastore, Firestore, Storage, Vertex AI, ML Kit, Logging, Remote Config, FCM, Installations…) | **2**: `identitytoolkit.googleapis.com` y `securetoken.googleapis.com` |
| Clasificación | parcialmente restringida | correctamente restringida |

Cambio aplicado sobre la **misma** key (no se creó, borró ni rotó nada; solo `restrictions`).

### Por qué estos valores

- **APIs**: el frontend solo usa `firebase/auth` (`signInWithPopup`, `onIdTokenChanged`, `signOut`;
  ver `frontend/src/lib/firebase.ts`). Eso usa **Identity Toolkit** (inicio de sesión, consulta de la
  cuenta, configuración del proyecto) y **Secure Token** (renovación del ID token). Nada más: no hay
  Firestore, Storage, Analytics, FCM ni Installations. Las APIs habilitadas en el proyecto no se
  tocaron (otros sistemas las usan).
- **`http://localhost:3000/*`**: desarrollo local. No se agregó `127.0.0.1` porque Firebase tampoco lo
  tiene como dominio autorizado (el login no funcionaría ahí).
- **`https://base-maestra-gn.firebaseapp.com/*`**: es el `authDomain`. El iframe y la ventana emergente
  de `signInWithPopup` se ejecutan en ese origen y llaman a las APIs con esa key; sin este referrer
  el login se rompería.
- **No** se agregó `base-maestra-gn.web.app` (Authorized domain, pero la app no se sirve ahí), ni
  comodines (`*`, `https://*`).
- Producción: **pendiente**, ver el siguiente apartado.

## URL productiva: pendiente (requisito antes del deploy)

Catalog Manager **aún no tiene URL productiva**; no se inventó ninguna. Antes de publicar el frontend:

1. Conocer la URL real del frontend.
2. Agregarla a Firebase **Authorized domains** (ver `docs/firebase-auth.md`).
3. Agregarla a los **HTTP referrers** de esta key, **conservando los existentes** (el
   comando de actualización reemplaza la lista completa).
4. Desplegar.
5. Probar el login con Google.

Si se despliega sin el paso 3, el login fallará con `API_KEY_HTTP_REFERRER_BLOCKED`.

Ejemplo (PowerShell, con `bdccenter`; ajusta la URL real). Es la misma llamada usada en A-13:

```powershell
$tok  = gcloud auth print-access-token --account=bdccenter@grupogranauto.mx
$name = "projects/573195873234/locations/global/keys/3e755b54-1290-4f43-a603-65cb36bcec2a"
$body = @{ restrictions = @{
  browserKeyRestrictions = @{ allowedReferrers = @(
    "http://localhost:3000/*",
    "https://base-maestra-gn.firebaseapp.com/*",
    "https://URL-REAL-DEL-FRONTEND/*"
  ) }
  apiTargets = @( @{ service = "identitytoolkit.googleapis.com" }, @{ service = "securetoken.googleapis.com" } )
} } | ConvertTo-Json -Depth 8
Invoke-RestMethod -Method Patch -Uri "https://apikeys.googleapis.com/v2/$name`?updateMask=restrictions" `
  -Headers @{ Authorization = "Bearer $tok" } -ContentType "application/json" -Body $body
```

## Cómo probar después de un cambio (y evitar un bloqueo)

1. **Antes** de cambiar, guardar la configuración actual (metadatos, sin la key) para poder revertir:
   `GET https://apikeys.googleapis.com/v2/<recurso>`.
2. Aplicar el cambio. La propagación puede tardar unos minutos; las comprobaciones de referrer
   se propagaron en segundos en A-13, las de API un poco más. No confundir propagación con error.
3. Con la app local (`npm run dev`) y el backend (`uvicorn app.main:app --port 8000`): abrir
   `http://localhost:3000/login`, **iniciar sesión con Google**, comprobar que entra y que `/auth/me` responde 200.
4. Si el login falla, mirar la pestaña Red del navegador: el motivo de Google
   (`API_KEY_HTTP_REFERRER_BLOCKED` o `API_KEY_SERVICE_BLOCKED`) dice exactamente qué falta
   (el referrer o la API). **Agregar solo eso**; no quitar todas las restricciones como primer recurso.

## Validación realizada

Automática (peticiones HTTP con la key, sin imprimirla, y un navegador real en `localhost:3000`):

| Prueba | Antes | Después |
|---|---|---|
| Identity Toolkit con referrer `localhost:3000` | 200 | **200** |
| Identity Toolkit con referrer `base-maestra-gn.firebaseapp.com` | 200 | **200** |
| Secure Token (renovación con un token inválido) desde ambos orígenes | llega a Google (`INVALID_REFRESH_TOKEN`) | **igual**: la key es aceptada |
| Referrer `https://evil.example/` | 200 (permitido) | **403 `API_KEY_HTTP_REFERRER_BLOCKED`** |
| Sin referrer | 200 | **403 `API_KEY_HTTP_REFERRER_BLOCKED`** |
| Referrer `base-maestra-gn.web.app` | 200 | **403 `API_KEY_HTTP_REFERRER_BLOCKED`** |
| API fuera de la lista (Text-to-Speech, Generative Language) | 403 `API_KEY_SERVICE_BLOCKED` | 403 `API_KEY_SERVICE_BLOCKED` |
| API que antes estaba permitida (Logging) | permitida (estaba en la lista) | **403 `API_KEY_SERVICE_BLOCKED`** |

Dentro de un navegador real (`http://localhost:3000` y `https://base-maestra-gn.firebaseapp.com`): la
clave del propio bundle de la app funciona con Identity Toolkit y Secure Token, y queda bloqueada para
APIs no autorizadas.

**Prueba manual de login completo (Google + `/auth/me`)**: realizada por una persona en
`http://localhost:3000/login` el 2026-10-21, con la key ya restringida: el login con Google
funciona. No se automatiza: requiere la cuenta de la persona y su segundo factor.

## Hallazgos derivados (no se tocaron)

- Las otras 7 claves del proyecto (Gemini ×4, Text-to-Speech, Maps ×2) **no tienen restricción de
  aplicación** (referrer, IP o app); solo restricción de API. Si alguna está en un servidor, conviene
  restringirla por IP; si está en un navegador, por referrer. Pertenecen a otros sistemas: se
  decidirá con sus dueños (A-12/A-26).
- Las claves de Gemini sin restricción de aplicación pueden generar costo si se filtran.
