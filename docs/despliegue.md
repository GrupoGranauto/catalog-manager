# Notas de despliegue (producción)

Proyecto de Google Cloud donde se despliega la app: **base-maestra-gn**
(el mismo donde ya viven el dataset `catalog_manager` y Firebase).
Nada de esto se ejecuta todavía: son las decisiones y requisitos para el Paso 4.

## Variables de entorno

### Backend
| Variable | Local | Producción |
|---|---|---|
| `ENVIRONMENT` | `development` (sin definir es development, nunca production) | `production` (oculta `/docs`, `/redoc` y `/openapi.json`; exige recursos y CORS de producción, A-21) |
| `GOOGLE_CLOUD_PROJECT` | `base-maestra-gn` | `base-maestra-gn` |
| `CATALOG_MANAGER_DATASET` | `catalog_manager_dev` (A-21; con `catalog_manager` no arranca) | `catalog_manager` |
| `CORS_ORIGINS` | no se define (usa `localhost:3000`) | URL(s) exacta(s) del frontend, `https` y sin `/` final (`localhost` o `http` impiden arrancar, A-21) |
| `FTP_HOST`, `FTP_PORT`, `FTP_USER`, `FTP_PASSWORD` | `.env` | Secret Manager |
| `SUPER_ADMIN_EMAILS` | `.env` | variable del servicio |
| `ALLOWED_EMAIL_DOMAINS` | `.env` (por defecto `grupogranauto.mx`) | variable del servicio (no es secreto); dominios de correo separados por coma, obligatoria: vacía impide arrancar |

### Frontend
Todas son `NEXT_PUBLIC_*` (públicas por diseño): `NEXT_PUBLIC_APP_ENV` (`development` | `production`, A-21),
`NEXT_PUBLIC_API_URL` (URL del backend en producción) y las seis de Firebase. Detalle: `docs/entornos-dev-prod.md`. Ver `frontend/.env.example`.

## Credenciales de BigQuery
Hoy el backend usa las credenciales del usuario que ejecutó
`gcloud auth application-default login` (se nota en la advertencia "end user
credentials"). En producción debe usar una **cuenta de servicio** del servicio
de Cloud Run, sin llaves JSON descargadas.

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
  restringe por IP, Cloud Run necesita IP de salida fija (conector VPC + Cloud NAT).
- **Diagnóstico FTPS (A-19):** la ruta `/images/ftp-test` se **eliminó** de la API (pedirla da 404 incluso con
  SUPER_ADMIN y no conecta al FTP). Las comprobaciones de FTPS se hacen fuera de la API, desde una máquina
  autorizada, con `scripts/ftp_account_qa.py` (A-05) o desde el runbook; nunca con un endpoint HTTP.
- **Firebase:** agregar el dominio de producción a "Dominios autorizados" de
  Firebase Auth, o el login con Google fallará.
