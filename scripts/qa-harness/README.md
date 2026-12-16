# Arnés de QA de navegador (CAT-LOOKUP)

Arnés reutilizable, **solo para pruebas locales con datos sintéticos**. No toca el producto: Firebase se sustituye por stubs en una *copia* del frontend y el backend es un servidor en memoria (`127.0.0.1`, sin red ni BigQuery).

```powershell
# 1) copia ejecutable del frontend (directorio FUERA de frontend/)
node scripts/qa-harness/prepare.mjs <salida>
# 2) backend simulado
node scripts/qa-harness/mock_backend.mjs 8765
# 3) frontend (desde <salida>), con variables sintéticas
$env:NEXT_PUBLIC_APP_ENV="development"; $env:NEXT_PUBLIC_API_URL="http://127.0.0.1:8765"
$env:NEXT_PUBLIC_FIREBASE_API_KEY="x"; $env:NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN="x.firebaseapp.com"; $env:NEXT_PUBLIC_FIREBASE_PROJECT_ID="x"; $env:NEXT_PUBLIC_FIREBASE_APP_ID="1:1:web:1"
npx next dev --webpack -p 3100
```

- Rol: `localStorage.qa_role = "admin" | "editor" | "viewer" | "super"` (por omisión admin); `localStorage.qa_signed_out` simula sesión cerrada.
- `POST /__qa/state {"feature": false}` apaga la función de referencias y reinicia los datos; `{"consumers": true}` simula datos publicados de OBJ sobre «Clientes».
- Navegación por rol: el mismo `POST /__qa/state` admite `{"organizations": 2, "singleCatalog": true, "role": "VIEWER"}` (acordeón, acceso directo y cambio de rol).
- `GET /__qa/log` lista las escrituras recibidas (para comprobar contratos).
- Datos: Clientes (origen, llave CLAVE), Ventas (campo REFERENCIA CLIENTE → Clientes), Plazas (normal), Precios (histórico).
- Es una simulación: no sustituye la validación real en DEV.

## Importador

`import_server.py` ejecuta las rutas reales de importación (vista previa incluida) sin BigQuery. Arranca `python scripts/qa-harness/import_server.py 8766 http://127.0.0.1:8765` y el backend simulado con `QA_IMPORT_BACKEND=http://127.0.0.1:8766`.

`POST /__qa/state` admite además `tableless: true` (el segundo catálogo sin tabla) y `revoked: ["Nombre"]` (catálogos retirados). Para cambiar de cuenta: «Cerrar sesión», fijar `localStorage.qa_role` y volver a entrar.
