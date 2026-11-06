# Roadmap hacia producción

Estado (2026-10-17): funcionalidad del MVP completa y rediseño visual cerrado.
Falta dejar el sistema listo para uso real. Se trabaja un paso a la vez; cada
paso se marca como hecho solo cuando el usuario lo prueba.

## Paso 1 · Control de versiones y higiene del repositorio
- [x] Instalar git (2.55, vía winget).
- [x] Revisar `.gitignore` (secretos, `.venv`, `node_modules`, `.next`, `.checkpoints`, `.claude`) y agregar `.env.example` en backend y frontend.
- [x] Primer commit local (`main`, 137 archivos, sin secretos; verificado con búsqueda de patrones y de valores reales de `.env`).
- [x] `README.md` con instrucciones de arranque.
- [x] Repositorio remoto: https://github.com/GrupoGranauto/catalog-manager (rama `main` publicada). Paso 1 completo.

## Paso 2 · Endurecimiento previo al despliegue (sin cambiar funcionalidad)
Detalle técnico en `docs/despliegue.md`.
- [x] CORS desde la variable `CORS_ORIGINS` (por defecto sigue siendo solo localhost) y restringido a los métodos y cabeceras que usa la app.
- [x] `ENVIRONMENT=production` oculta `/docs`, `/redoc` y `/openapi.json` (verificado: 404 en producción, 200 en desarrollo). `/images/ftp-test` se eliminó en A-19.
- [x] Cookie `session` verificada: `HttpOnly`, `SameSite=Lax`, `Secure` en producción, 1 hora.
- [x] Variables, secretos y credenciales de BigQuery documentados (cuenta de servicio con permisos mínimos); se aplican en el Paso 4.
- [ ] Decisiones abiertas para el Paso 4: ¿el servidor FTP soporta FTPS?, ¿restringe por IP?, dominio del frontend.

## Paso 2.5 · Rendimiento (lentitud al cambiar de página)
Medición (2026-10-17, lecturas de solo consulta): cada consulta a BigQuery tarda
~0.7–1.0 s y, además, cada petición autenticada repite verificación del token
(~0.2 s) + 2 consultas (usuario y roles, ~1.6 s) antes de hacer su trabajo.
`JOB_CREATION_OPTIONAL` no mejoró los tiempos (descartado).
- [x] Backend: caché de la resolución de usuario/roles (60 s, nunca más allá de la expiración del token), vaciada al asignar o revocar roles. `app/utils/cache.py`.
- [x] Backend: caché de metadatos (30 s: organizaciones, catálogo, campos, tabla existente), vaciada por los métodos que escriben metadatos (también dentro de una misma petición, p. ej. importar catálogo desde archivo) y tras cualquier POST/PUT/DELETE. Los registros NO se cachean.
- [x] Frontend: esquema + registros (página del catálogo) y catálogos + organización (página de la organización) se piden en paralelo.
- Pruebas: 19 comprobaciones del caché OK; lecturas reales: `get_catalog` 830 ms → 0 ms, `get_catalog_fields` 966 ms → 0 ms, identificación del usuario 1788 ms → 0 ms (segunda vez).
- Límite conocido: los cachés son por instancia; un cambio hecho directamente en BigQuery (fuera de la app) o en otra instancia puede tardar hasta 60 s (usuarios/roles) o 30 s (metadatos) en verse.
- Nota: `npm run dev` es más lento que producción (compila cada ruta al visitarla; el indicador "Rendering…" es de Next en desarrollo).

## Paso 3 · Cierre de huecos funcionales conocidos
- [x] Matriz de pruebas del import (`backend/tests/test_import_records.py`, `python -m unittest discover -s tests -v`): 37 casos sin tocar BigQuery (cliente falso). 34 pasan: cabeceras (exactas, por etiqueta, desordenadas, faltantes, de más, imágenes opcionales), valores (obligatorios, tipos inválidos, bool, filas vacías, fórmulas como texto, lotes de 200, xlsx), duplicados (sin clave, omitir, actualizar, clave repetida, clave vacía, varios campos, mayúsculas/espacios, lotes de 50).
- [x] Hallazgos corregidos (suite actual: 44 casos, todos OK): (1) enteros exactos sin pasar por `float` (también en la creación de catálogo desde archivo); (2) las celdas de fecha+hora de Excel conservan la hora (medianoche sigue guardándose como solo el día; en columnas DATE se conserva solo el día, como antes); (3) las claves INT64/NUMERIC se comparan por valor (`1.50` = `1.5`, `007` = `7`).
- Por verificar en vivo: importar un archivo con una columna DATETIME/TIMESTAMP en formato `AAAA-MM-DD HH:MM:SS` (el cliente de BigQuery lo envía como texto; las pruebas no pueden confirmar que el servicio lo acepte).
- Import en modo "actualizar" no renombra la foto en el FTP cuando cambia el campo que nombra la imagen (decisión: **limitación documentada, no se implementa**: implicaría una operación de FTP por fila y casos de error parcial). La edición normal de un registro sí la renombra y no se ha tocado. Si hace falta actualizar nombres de fotos en masa, hacerlo como caso específico.
- [x] Asignar roles a personas que aún no han iniciado sesión: se pre-registran (nombre = su correo, mostrado como "Pendiente") y al entrar con Google se reconocen por correo y se completa su nombre. Valida el formato del correo. 12 pruebas nuevas en `backend/tests/test_auth_roles.py` (suite total: 56, todas OK).
- [x] Vista global de solicitudes de borrado pendientes: `GET /admin/deletion-requests` (SUPER_ADMIN; consulta de solo lectura validada contra BigQuery real) y página `/deletion-requests` con enlace "Solicitudes de borrado" en el sidebar (solo SUPER_ADMIN). Reutiliza los mismos controles de aprobar/rechazar. 4 pruebas nuevas (suite: 60, todas OK).
- Búsqueda de pantalla vs. exportación (decisión: **documentado, no se cambia**): difieren en TIMESTAMP (`T`/`Z` vs. espacio/`+00:00`), decimales (`1.50` vs `1.5`) y "Activo/Baja" (se busca sobre `true`/`false`). Solo afecta a quien exporta con una búsqueda de texto activa que dependa de esos formatos; los filtros de cabecera y el resto de búsquedas coinciden.
- [x] Tipos: `CatalogSchemaResponse.catalog` ahora usa el tipo `Catalog` completo (incluye `tabla_bigquery`); se eliminó el cast local de la página del catálogo.

**Paso 3 cerrado (2026-10-17).**

## Paso 4 · Despliegue

> **Actualización:** el despliegue documentado en octubre de 2026 se realizó en **Railway** (no en Cloud Run). Railway ya no se utiliza y el proyecto fue eliminado; la producción actual corre en **Coolify**. El runbook Railway se conserva únicamente como historial LEGACY. El texto de este paso corresponde al plan original.

Preparado en el repositorio (sin ejecutar nada en Google Cloud): `backend/Dockerfile`, `frontend/Dockerfile` + `cloudbuild.yaml` (salida `standalone` solo cuando `NEXT_OUTPUT=standalone`; verificado que el build normal y el standalone funcionan), `scripts/grant_bigquery_access.py` (simulación probada: 8 datasets) y `docs/runbook-despliegue.md` con cada comando y recurso. Región elegida: `us-central1` (todos los datasets están en `US`). Falta: aprobación del usuario para ejecutar, `gcloud auth login` (la sesión de gcloud expiró), FTPS/IP del FTP y dominio.
- Backend (FastAPI) en Cloud Run: Dockerfile, cuenta de servicio, variables, health check.
- Salida FTP: confirmar si el servidor FTP restringe por IP; de ser así, IP de salida fija (VPC connector + Cloud NAT).
- Frontend (Next.js): Cloud Run o Vercel; `NEXT_PUBLIC_API_URL` y variables de Firebase.
- Dominio y HTTPS; agregar el dominio a los dominios autorizados de Firebase Auth.
- Prueba de humo en producción con un usuario que no sea SUPER_ADMIN.

## Paso 5 · Operación
- Logs y alertas de errores (5xx del backend, fallos de FTP/BigQuery).
- Respaldo de las tablas de metadatos (`catalogos`, `catalogos_campos`, `usuarios`, `usuario_organizacion`, `auditoria`).
- Política de retención de auditoría.

## Paso 6 · Migración del resto de organizaciones
- Por organización: exportar la hoja a CSV, crear el catálogo desde archivo, revisar tipos y datos, publicar.
- Respetar el criterio ya usado en Mena: tabla nueva `*_app`, sin tocar las tablas externas que alimentan los BI.

## Paso 7 · Documentación y piloto
- Manual corto de usuario (por rol) y runbook (crear organización, asignar usuarios, migrar un catálogo).
- Piloto con usuarios reales (ADMIN / EDITOR / VIEWER) y lista de incidencias.

## Después (baja prioridad)
- Logo por organización.
- Paginación en servidor si algún catálogo supera varios miles de registros.
- Pruebas automatizadas (backend y E2E).
