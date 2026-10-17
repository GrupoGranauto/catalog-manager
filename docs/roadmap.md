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
- [x] `ENVIRONMENT=production` oculta `/docs`, `/redoc` y `/openapi.json` (verificado: 404 en producción, 200 en desarrollo). `/images/ftp-test` ya exige SUPER_ADMIN.
- [x] Cookie `session` verificada: `HttpOnly`, `SameSite=Lax`, `Secure` en producción, 1 hora.
- [x] Variables, secretos y credenciales de BigQuery documentados (cuenta de servicio con permisos mínimos); se aplican en el Paso 4.
- [ ] Decisiones abiertas para el Paso 4: ¿el servidor FTP soporta FTPS?, ¿restringe por IP?, dominio del frontend.

## Paso 2.5 · Rendimiento (lentitud al cambiar de página)
Medición (2026-10-17, lecturas de solo consulta): cada consulta a BigQuery tarda
~0.7–1.0 s y, además, cada petición autenticada repite verificación del token
(~0.2 s) + 2 consultas (usuario y roles, ~1.6 s) antes de hacer su trabajo.
`JOB_CREATION_OPTIONAL` no mejoró los tiempos (descartado).
- [ ] Backend: caché corta (≈60 s) de la resolución de usuario/roles, invalidada al asignar o revocar roles.
- [ ] Backend: caché corta (≈30 s) de metadatos (organizaciones, catálogo, campos), vaciada tras cualquier POST/PUT/DELETE.
- [ ] Frontend: pedir en paralelo esquema y registros en la página del catálogo (hoy van en serie).
- Nota: `npm run dev` es más lento que producción (compila cada ruta al visitarla; el indicador "Rendering…" es de Next en desarrollo).

## Paso 3 · Cierre de huecos funcionales conocidos
- Matriz de pruebas del import aún no ejercitada en vivo: omitir duplicados, claves repetidas en el archivo, fila con clave vacía, clave de varios campos, mensajes de cabeceras mal ordenadas.
- Import en modo "actualizar" no renombra la foto en el FTP cuando cambia el campo que nombra la imagen.
- Asignar roles a personas que aún no han iniciado sesión (hoy exige un primer login).
- Vista global de solicitudes de borrado pendientes (todas las organizaciones).
- Búsqueda de pantalla vs. exportación: diferencias en TIMESTAMP, decimales y "Activo/Baja".
- Tipos: declarar `tabla_bigquery` en `services/catalogSchema.ts`.

## Paso 4 · Despliegue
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
