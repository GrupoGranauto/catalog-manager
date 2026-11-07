# Notas de despliegue (producción)

Proyecto de Google Cloud donde se despliega la app: **base-maestra-gn**
(el mismo donde ya viven el dataset `catalog_manager` y Firebase).
> **Producción actual: Coolify.** Railway ya no se utiliza y su proyecto fue eliminado; las referencias a Railway de este documento corresponden al despliegue histórico documentado hasta octubre de 2026. `docs/runbook-despliegue.md` y `docs/despliegue-railway-completo.md` se conservan como documentación LEGACY/histórica. Cloud Run también es **LEGACY** y nunca se utilizó en producción. Cuando este documento describa mecanismos específicos de Railway o Cloud Run, no deben interpretarse como el procedimiento actual de Coolify. El estado de producción actualmente verificado mediante metadata de Coolify se mantiene en [`docs/coolify-produccion.md`](coolify-produccion.md).

## Variables de entorno

> Los nombres de las variables actualmente presentes en Coolify fueron verificados sin leer sus valores. Véase [`docs/coolify-produccion.md`](coolify-produccion.md).

### Backend
| Variable | Local | Producción |
|---|---|---|
| `ENVIRONMENT` | `development` (sin definir es development, nunca production) | `production` (oculta `/docs`, `/redoc` y `/openapi.json`; exige recursos y CORS de producción, A-21) |
| `GOOGLE_CLOUD_PROJECT` | `base-maestra-gn` | `base-maestra-gn` |
| `CATALOG_MANAGER_DATASET` | `catalog_manager_dev` (A-21; con `catalog_manager` no arranca) | `catalog_manager` |
| `CORS_ORIGINS` | no se define (usa `localhost:3000`) | URL(s) exacta(s) del frontend, `https` y sin `/` final (`localhost` o `http` impiden arrancar, A-21) |
| `FTP_HOST`, `FTP_PORT`, `FTP_USER`, `FTP_PASSWORD` | `.env` | **Variables de Railway** del backend (`FTP_USER` y `FTP_PASSWORD` secretas). Secret Manager (`ftp-user`, `ftp-password`) es LEGADO del plan de Cloud Run |
| `SUPER_ADMIN_EMAILS` | `.env` | variable del servicio |
| `ALLOWED_EMAIL_DOMAINS` | `.env` (por defecto `grupogranauto.mx`) | variable del servicio (no es secreto); dominios de correo separados por coma, obligatoria: vacía impide arrancar |

### Frontend
Todas son `NEXT_PUBLIC_*` (públicas por diseño): `NEXT_PUBLIC_APP_ENV` (`development` | `production`, A-21),
`NEXT_PUBLIC_API_URL` (URL del backend en producción) y las seis de Firebase. Detalle: `docs/entornos-dev-prod.md`. Ver `frontend/.env.example`.

## Credenciales de BigQuery
En **desarrollo local** el backend usa las credenciales del usuario que ejecutó
`gcloud auth application-default login` (se nota en la advertencia "end user
credentials"). En **producción (Railway)** no hay identidad de plataforma de Google:
el backend recibe la llave de una cuenta de servicio aprobada en la variable
`GOOGLE_SERVICE_ACCOUNT_JSON` (detalle y riesgo de la llave compartida en
`docs/despliegue-railway-completo.md`). La idea original de una cuenta de servicio
de Cloud Run sin llaves es **LEGADO**.

El backend abre **un solo cliente** de BigQuery en `base-maestra-gn` y consulta
las tablas de cada organización por nombre completo (`proyecto.dataset.tabla`).
Permisos mínimos de esa cuenta:
- `roles/bigquery.jobUser` en `base-maestra-gn` (ejecutar consultas).
- `roles/bigquery.dataEditor` en el dataset `catalog_manager` de `base-maestra-gn`
  (metadatos: organizaciones, catálogos, usuarios, roles, auditoría).
- `roles/bigquery.dataEditor` **solo en el dataset de catálogos** de cada
  organización (el código crea, altera y borra tablas físicas ahí). Esto agrega
  la cuenta a la política de esos proyectos/datasets pero no modifica datos.

Los datasets/tablas externas ligadas a Google Sheets (p. ej. `nis_apv` de Mena)
no se tocan; si algún día se necesita leerlas, requieren permiso de Drive.

## Sesión (cookie)
`frontend/src/app/api/session/route.ts` guarda el token de Firebase en la cookie
`session` con `HttpOnly`, `SameSite=Lax`, `Secure` cuando `NODE_ENV=production`
y vigencia de 1 hora (igual que el token). Requiere servir el frontend por HTTPS.

## CORS
Solo se aceptan los orígenes de `CORS_ORIGINS`, con métodos GET, POST, PUT,
DELETE y OPTIONS, y cabeceras `Authorization` y `Content-Type`. Si el frontend
cambia de dominio hay que actualizar esa variable.

## Prueba del servidor FTP (2026-10-17, desde la PC de desarrollo)
- Servidor: Pure-FTPd con TLS en hosting de Neubox (`svgs422.serverneubox.com.mx`,
  IP pública 198.59.144.210; `ftp.bi-grupogranauto.mx` apunta a la misma IP).
  Límite del banner: 50 conexiones simultáneas.
- **FTPS explícito (AUTH TLS en el puerto 21): SÍ lo soporta** (TLS 1.3). FTPS
  implícito (990) y SFTP (22): no disponibles.
- **Certificado:** Let's Encrypt válido hasta 2026-12-11, pero emitido para
  `svgs422.serverneubox.com.mx`, **no** para `ftp.bi-grupogranauto.mx`. Con ese
  nombre falla la validación ("Hostname mismatch"). Conectando con el nombre
  `svgs422.serverneubox.com.mx` (misma IP) la validación completa funciona: login,
  canal de datos cifrado, listado y acceso a las rutas de fotos de las
  organizaciones. Cambiar a FTPS sería, en la práctica, usar `FTP_TLS` en
  `ftp_service.py` y poner ese nombre en `FTP_HOST` (o pedir a Neubox un
  certificado para `ftp.bi-grupogranauto.mx`).
- **Restricción por IP:** el servidor es público y aceptó la conexión desde una IP
  de proveedor de internet (189.173.110.5), lo que sugiere que no hay lista
  blanca estricta, pero **una sola prueba no lo demuestra** (esa IP podría ser la
  fija de la oficina). Confirmar desde otra red (datos del celular) o desde
  Cloud Shell (`nc -vz -w 8 ftp.bi-grupogranauto.mx 21`). En hosting compartido
  también puede haber bloqueo automático por intentos fallidos (CSF/LFD).

## Riesgos y decisiones abiertas
- **FTP:** [x] migrado a FTPS explícito (2026-10-17). `ftp_service.py` usa
  `FTP_TLS` (AUTH TLS + login + PROT P) con validación de certificado y nombre.
  Variable `FTP_SECURITY` (`tls` por defecto, `plain` como salida de emergencia).
  `FTP_HOST` debe ser `svgs422.serverneubox.com.mx` (el certificado no cubre
  `ftp.bi-grupogranauto.mx`). Verificado en vivo solo en lectura (listar y existe
  en las rutas de Huerpel y Mena); falta confirmar una **subida** real desde la app.
- **IP de salida:** confirmar con la prueba de otra red (arriba). Si el servidor
  restringe por IP, Railway necesita una IP de salida estática o que el hosting
  permita su salida (ver `docs/despliegue-railway-completo.md`, apartado FTPS). La
  mención original a Cloud Run (conector VPC + Cloud NAT) es LEGADO.
- **Diagnóstico FTPS (A-19):** la ruta `/images/ftp-test` se **eliminó** de la API (pedirla da 404 incluso con
  SUPER_ADMIN y no conecta al FTP). Las comprobaciones de FTPS se hacen fuera de la API, desde una máquina
  autorizada, con `scripts/check_ftps_tls.py` (solo TLS, sin login) o a mano; nunca con un endpoint HTTP. (A-05, la cuenta
  FTPS exclusiva, está **cancelada**.)
- **Firebase:** agregar el dominio de producción a "Dominios autorizados" de
  Firebase Auth, o el login con Google fallará.
