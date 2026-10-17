# Notas de despliegue (producción)

Proyecto de Google Cloud donde se despliega la app: **base-maestra-gn**
(el mismo donde ya viven el dataset `catalog_manager` y Firebase).
Nada de esto se ejecuta todavía: son las decisiones y requisitos para el Paso 4.

## Variables de entorno

### Backend
| Variable | Local | Producción |
|---|---|---|
| `ENVIRONMENT` | `development` | `production` (oculta `/docs`, `/redoc` y `/openapi.json`) |
| `GOOGLE_CLOUD_PROJECT` | `base-maestra-gn` | `base-maestra-gn` |
| `CATALOG_MANAGER_DATASET` | `catalog_manager` | `catalog_manager` |
| `CORS_ORIGINS` | no se define (usa `localhost:3000`) | URL(s) exacta(s) del frontend, sin `/` final |
| `FTP_HOST`, `FTP_PORT`, `FTP_USER`, `FTP_PASSWORD` | `.env` | Secret Manager |
| `SUPER_ADMIN_EMAILS` | `.env` | variable del servicio |

### Frontend
Todas son `NEXT_PUBLIC_*` (públicas por diseño): `NEXT_PUBLIC_API_URL` (URL del
backend en producción) y las seis de Firebase. Ver `frontend/.env.example`.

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

## Riesgos y decisiones abiertas
- **FTP sin cifrar:** `ftp_service.py` usa `ftplib.FTP` (texto plano). Si el
  servidor soporta FTPS, conviene migrar a `FTP_TLS`. Pendiente de confirmar con
  quien administra el servidor.
- **IP de salida:** si el servidor FTP restringe por IP, Cloud Run necesita IP de
  salida fija (conector VPC + Cloud NAT). Confirmar antes de desplegar.
- **Ruta `/images/ftp-test`:** es una sonda de infraestructura; ya exige
  SUPER_ADMIN. Se puede retirar del todo antes de abrir la app a más usuarios.
- **Firebase:** agregar el dominio de producción a "Dominios autorizados" de
  Firebase Auth, o el login con Google fallará.
