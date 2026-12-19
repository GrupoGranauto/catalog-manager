# Cabeceras de seguridad y CSP (A-14)

Objetivo: reducir XSS, clickjacking, MIME sniffing y fuga de referrer, **sin romper** el login con
Google, Firebase Auth, las llamadas frontend → backend, la subida de imágenes, la importación ni la
exportación. La política sale del inventario real del frontend, no de una lista copiada.

## Dónde se aplica cada cosa

| Pieza | Archivo | Qué hace |
|---|---|---|
| Generador (módulo puro, probado) | `frontend/src/lib/csp.ts` | arma la CSP y las cabeceras fijas |
| CSP **con nonce por petición** | `frontend/src/proxy.ts` | pone `Content-Security-Policy` en los documentos HTML (en Next 16 `middleware` se llama `proxy`) |
| Cabeceras fijas del frontend | `frontend/next.config.ts` (`headers()`) | `nosniff`, `Referrer-Policy`, `Permissions-Policy`, `X-Frame-Options`, HSTS (solo producción) |
| Renderizado por petición | `frontend/src/app/layout.tsx` (`dynamic = "force-dynamic"`) | Next solo aplica el nonce al renderizar bajo demanda |
| Cabeceras de la API | `backend/app/utils/security_headers.py` | middleware ASGI, el más externo |

Cada cabecera se define **una sola vez** (hay pruebas que lo vigilan). No hay `<meta>` de CSP.

## Inventario real de recursos del frontend

| Tipo | Origen real | Necesario | Motivo / evidencia |
|---|---|---|---|
| scripts | `'self'` + nonce; los que ellos cargan (`'strict-dynamic'`) | sí | 12 scripts de Next/React, todos con nonce; el cargador de Firebase Auth inyecta scripts de Google en tiempo de ejecución |
| styles | `'self'` + nonce | sí | Tailwind 4 se compila a archivos `.css` propios; 0 `<style>` en línea en producción |
| fonts | `'self'` | sí | `Maven_Pro` vía `next/font/google` **se descarga en el build y se sirve desde el propio dominio** (no hay tráfico a Google Fonts) |
| images | `'self'` + `blob:` | sí | imágenes locales (`/brand/*.png`); `blob:` = vista previa de la imagen elegida (`UploadZone`). No hay `data:` ni imágenes remotas |
| connect/fetch | `'self'`, backend, Identity Toolkit, Secure Token | sí | `NEXT_PUBLIC_API_URL` (hoy `http://127.0.0.1:8000`); Firebase Auth usa solo esas dos APIs (las mismas de la API key, A-13) |
| frames | `https://<authDomain>` | sí | iframe de `signInWithPopup` en `base-maestra-gn.firebaseapp.com` |
| workers | ninguno | no | no hay workers (cae en `default-src`) |
| media | ninguno | no | `media-src 'none'` |
| objects / manifest | ninguno | no | `object-src 'none'`; no hay PWA |
| descargas | `blob:` en un `<a download>` | no requiere CSP | exportación (`ExportButton`) y plantilla (`ImportRecordsForm`) |

## CSP de producción

```text
default-src 'self';
script-src 'self' 'nonce-<N>' 'strict-dynamic';
style-src 'self' 'nonce-<N>';
style-src-attr 'unsafe-hashes' 'sha256-zlqnbDt84zf1iSefLU/ImC54isoprH/MRiVZGskwexk=';
img-src 'self' blob:;
font-src 'self';
connect-src 'self' <origen del backend> https://identitytoolkit.googleapis.com https://securetoken.googleapis.com;
frame-src https://<authDomain>;
object-src 'none'; media-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'
[; upgrade-insecure-requests   ← solo si el backend es https]
```

`<N>` es un nonce aleatorio por petición. El origen del backend y el `authDomain` salen de
`NEXT_PUBLIC_API_URL` y `NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN` (se incrustan al compilar): **no hay que editar
la política al cambiar de URL**, solo reconstruir el frontend.

| Origen externo | Por qué |
|---|---|
| backend (`NEXT_PUBLIC_API_URL`) | llamadas `fetch` de la aplicación |
| `identitytoolkit.googleapis.com` | inicio de sesión (Google), consulta de cuenta |
| `securetoken.googleapis.com` | renovación del ID token |
| `https://<authDomain>` (`frame-src`) | iframe de Firebase Auth para `signInWithPopup` |

Ningún comodín (`*`), ningún esquema suelto (`https:`, `data:`), ningún `Google Fonts`.

## CSP de desarrollo (`next dev`)

Igual, con estas diferencias, solo en `NODE_ENV=development`:

| Diferencia | Motivo |
|---|---|
| `script-src` + `'unsafe-eval'` | React lo usa para reconstruir pilas de error en desarrollo; no se usa en producción |
| `style-src` con `'unsafe-inline'` en lugar de nonce | el HMR inyecta `<style>` en línea |
| `connect-src` + `ws://localhost:*` `ws://127.0.0.1:*` | WebSocket de HMR |
| sin `style-src-attr` ni `upgrade-insecure-requests` | no hacen falta |

`default-src`, `object-src`, `base-uri`, `frame-ancestors`, `form-action` y la lista de orígenes se
mantienen también en desarrollo.

## Excepciones (todas justificadas)

| Excepción | Dónde | Por qué | Riesgo residual |
|---|---|---|---|
| `'unsafe-eval'` | solo desarrollo | React en `next dev` | ninguno en producción |
| `'unsafe-inline'` | solo desarrollo, `style-src` | HMR | ninguno en producción |
| `style-src-attr 'unsafe-hashes' 'sha256-…'` | producción | `next/image` escribe `style="color:transparent"` en cada `<Image>`; un nonce no aplica a atributos. Se permite **solo ese valor exacto** por hash | un atributo `style` distinto sigue bloqueado; el hash lo recalcula `tests/csp.test.mjs`. En navegadores sin `unsafe-hashes` el efecto es solo que el texto alternativo no sale transparente |
| `blob:` | `img-src` | vista previa local de la imagen elegida | solo imágenes; no es una fuente de scripts |
| `'strict-dynamic'` | `script-src` | deja que los scripts de confianza (con nonce) carguen otros, como el cargador de Firebase Auth | en CSP3 ignora las listas de hosts: por eso no se agregan dominios de Google |

No se usa `data:`, `workers`, `wasm-unsafe-eval`, `'unsafe-inline'` en scripts ni comodines.

## Por qué nonce (y no `'unsafe-inline'`)

El nonce obliga a renderizar por petición. Aquí el costo es bajo: casi toda la app ya era dinámica
(depende de la sesión; `next build` marcaba `ƒ`), el frontend corre como servidor Node en Railway (sin
CDN que cachee páginas) y solo tres rutas pasaron de estáticas a dinámicas (login, 404, alta de
organización). A cambio, `script-src` no necesita `'unsafe-inline'`.

## Otras cabeceras

| Header | Frontend | Backend | Valor / estrategia |
|---|---|---|---|
| `Content-Security-Policy` | sí (nonce, `proxy.ts`) | sí | frontend: arriba · API: `default-src 'none'; frame-ancestors 'none'` (se omite en `/docs`, `/redoc`, `/openapi.json`, que solo existen fuera de producción) |
| `X-Content-Type-Options` | sí | sí | `nosniff` |
| `Referrer-Policy` | sí | sí | frontend `strict-origin-when-cross-origin` (conserva el origen como *referrer* que exige la restricción de la API key de Firebase, A-13; **no** usar `no-referrer`) · API `no-referrer` |
| `Permissions-Policy` | sí | no | desactiva accelerometer, bluetooth, camera, geolocation, gyroscope, magnetometer, microphone, midi, payment, serial, usb |
| `X-Frame-Options` | sí | sí | `DENY` (complementa `frame-ancestors 'none'`; Catalog Manager nunca se embebe) |
| `Strict-Transport-Security` | solo producción | solo producción | `max-age=31536000` (1 año), **sin** `includeSubDomains` **ni** `preload` (otros servicios viven bajo `apps.autoinsights.mx`) |
| `X-Powered-By` / `Server` | no se envía (`poweredByHeader: false`) | no se envía (`--no-server-header`) | no anunciar Next.js ni uvicorn |

Los navegadores ignoran HSTS sobre `http://`, así que `next start` local no se ve afectado.

**No se agregó `Cross-Origin-Opener-Policy`**: `same-origin` rompe `signInWithPopup` (el popup necesita
hablar con la ventana que lo abrió).

**Aviso conocido y inocuo en la consola**: tras iniciar sesión aparece
`Cross-Origin-Opener-Policy policy would block the window.close / window.closed call`. Lo provoca la página
de Google (`accounts.google.com`, que declara su propio COOP) cuando el SDK de Firebase comprueba si el popup
sigue abierto. No es una violación de CSP ni viene de nuestras cabeceras, y el login funciona.

## Validación realizada (2026-10-21)

- Producción local (`next build` + `next start`): 12 de 12 scripts con nonce; cabeceras reales verificadas con
  `Invoke-WebRequest`; `/login` sin violaciones.
- Recorrido manual en Chrome con `gduran@` (popup de Google, organizaciones, catálogo con tabla, vista previa
  de imagen, importación, exportación, roles y auditoría): **0 violaciones de CSP** en la consola. Las peticiones
  del navegador al backend (incluido el preflight CORS) llegaron con 200, lo que confirma `connect-src`.
- `bdccenter` no es usuario de Catalog Manager (no está en `usuarios`): su sesión recibe 403, esperado.

## Backend: orden de middlewares (A-10 + A-14)

El `SecurityHeadersMiddleware` es el más externo, así que las cabeceras salen también en 401/403/404/413,
en el 500 genérico y en el *preflight* CORS, junto con `X-Request-ID` y las cabeceras CORS. Una cabecera
que la respuesta ya traiga no se duplica.

## Cómo probar

```powershell
# Frontend (producción local)
cd frontend; npm test            # 20 pruebas de la política (sin dependencias)
npx next build; npx next start   # y comprobar las cabeceras reales:
(Invoke-WebRequest http://localhost:3000/login -UseBasicParsing).Headers

# Backend
cd backend; python -m unittest discover -s tests -p "test_security_headers.py"
```

En el navegador, con la consola abierta: iniciar sesión con Google, recorrer organizaciones, un catálogo,
nuevo registro (vista previa de imagen), importación (preview), exportación, roles y auditoría. No debe
aparecer ningún mensaje `violates the following Content Security Policy directive`.

Si aparece una violación **no se amplía con comodines**: se identifica el recurso exacto, se justifica y se
agrega solo ese origen en `frontend/src/lib/csp.ts` (con su prueba).

## Antes del despliegue (URL productiva todavía desconocida)

No se inventó ninguna URL. Antes de publicar:

1. Conocer la URL real del frontend y del backend.
2. Agregar la URL del frontend a los **HTTP referrers** de la API key (A-13, `docs/firebase-api-key.md`) y a
   los **Authorized domains** de Firebase si corresponde.
3. Reconstruir el frontend con `NEXT_PUBLIC_API_URL` apuntando al backend real (la CSP toma de ahí el
   `connect-src`; si es `https://`, se agrega `upgrade-insecure-requests`).
4. Revisar la CSP con un navegador real en la URL desplegada (consola sin violaciones) y las cabeceras con
   `curl -I`.
5. Verificar HSTS sobre HTTPS. Desde 2026-12-19 `HSTS_MAX_AGE_SECONDS` es de 1 año
   (`frontend/src/lib/csp.ts` y `backend/app/utils/security_headers.py`), con HTTPS en producción desde
   octubre. `includeSubDomains` y `preload` siguen fuera: afectarían a los servicios hermanos.

## Fuera de alcance

- Reportes de violaciones (`report-uri`/`report-to`) y modo *Report-Only*: se aplicó directamente en modo
  *enforce* tras probar en un navegador real; si se quisiera observar en producción antes de endurecer, basta
  cambiar el nombre de la cabecera en `src/proxy.ts` temporalmente.
- Rate limiting (A-15).
