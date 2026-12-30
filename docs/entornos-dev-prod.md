# Entornos DEV / PROD (A-21)

Objetivo: que desarrollo, pruebas y QA no puedan escribir **por accidente** en recursos productivos.
Estado: **PARCIAL**. Hay separación efectiva en el software (configuración, consultas, scripts, frontend, pruebas)
y datasets DEV propios con datos sintéticos, pero **no existen** un proyecto de GCP, un proyecto de Firebase ni una
cuenta de servicio DEV dedicados (ver "Qué falta").

## Entornos soportados

`ENVIRONMENT` (backend) es un enumerado: `development`, `test`, `production`. Un valor desconocido (`prod`,
`staging`…) **impide arrancar**. Sin definir es `development`, **nunca** `production`; y como DEV no admite los
recursos de PROD, un servicio sin configurar no arranca contra producción.

| Entorno | Para qué | Recursos que admite |
|---|---|---|
| `test` | suite de pruebas (la fuerza `unittest`/`pytest`; no lee `.env`) | ninguno real: los clientes reales de BigQuery y FTP fallan antes de la red |
| `development` | trabajo local / QA | solo recursos DEV (tabla de abajo) |
| `production` | servicio desplegado | solo recursos PROD |

La pertenencia de un recurso a un entorno sale de **listas permitidas** en `backend/app/environments.py`, no de
adivinar por el nombre: un dataset que termine en `_dev` pero no esté en la lista tampoco vale.

## Recursos por entorno

> **Nota histórica:** las celdas que muestran Railway como entorno de producción corresponden al despliegue anterior. Railway ya no se utiliza y el proyecto fue eliminado. La producción actual corre en **Coolify** (estado verificado en [`docs/coolify-produccion.md`](coolify-produccion.md)): servicios y dominios **VERIFIED**; inventario de nombres de variables **VERIFIED sin leer valores**; identidad de runtime **NOT VERIFIED**. Los demás detalles específicos del entorno actual deben considerarse **NOT VERIFIED** cuando no estén documentados explícitamente para Coolify.

| Recurso | TEST | DEV | PROD |
|---|---|---|---|
| Proyecto GCP (BigQuery) | cualquiera (doble) | `base-maestra-gn` (**compartido**, sin proyecto DEV) | `base-maestra-gn` |
| Dataset de control | doble | `catalog_manager_dev` | `catalog_manager` |
| Catálogos (destinos) | doble | `base-maestra-gn.raw_catalogos_dev` | el proyecto y dataset que registre cada organización (sin lista fija, 30-12-2026); nunca los datasets internos, de DEV ni de planes. El límite son los permisos IAM de la cuenta del servicio. Planes: `raw_objetivos` del proyecto |
| Auditoría | doble | `catalog_manager_dev.auditoria` | `catalog_manager.auditoria` |
| Backups (A-20) | script con doble | no aplica | `catalog_manager_backups` (solo `--environment production`) |
| Firebase Auth | doble | `base-maestra-gn` (**compartido con PROD**) | `base-maestra-gn` |
| FTPS / imágenes | `ftp.test.invalid` (bloqueado) | FTP **local o falso** (`localhost`, `127.0.0.1`, `*.invalid`, `*.test`) | `svgs422.serverneubox.com.mx` (A-05 cancelada) |
| Secretos | valores falsos | variables locales (nunca los de PROD) | **Variables de Railway** del backend (`FTP_USER`, `FTP_PASSWORD`, `GOOGLE_SERVICE_ACCOUNT_JSON`). Secret Manager (`ftp-user`, `ftp-password`, `credenciales-json`) es LEGADO del plan de Cloud Run |
| Cuenta de servicio | n/a | credenciales del desarrollador (ADC `bdccenter`) | cuenta aprobada en `GOOGLE_SERVICE_ACCOUNT_JSON` (`docs/despliegue-railway-completo.md`); `catalog-manager-api@…` es LEGADO |
| Backend | ASGI en memoria | `http://127.0.0.1:8000` | Railway: `catalog-manager-api-prod` |
| Frontend | n/a | `http://localhost:3000` | Railway: `catalog-manager-web-prod` |
| CORS | n/a | `localhost:3000` | solo `https`, sin `localhost` |
| `/docs`, `/openapi.json` | n/a | disponibles | ocultos |

Convención sugerida para el despliegue futuro (no se crea nada ahora): `catalog-manager-api-dev` /
`catalog-manager-api-prod` y `catalog-manager-web-dev` / `catalog-manager-web-prod`; secretos `dev-ftp-user`,
`dev-ftp-password`; cuenta `catalog-manager-api-dev`.

## Guardias anti-producción

1. **Arranque** (`validate_settings`, en `Settings`): DEV con el dataset de control de PROD, con otro proyecto, con
   el FTP real o con un Firebase no permitido → no arranca. PROD con un dataset DEV, `localhost` o `http` en CORS,
   CORS vacío, un FTP local/falso o un Firebase no permitido → no arranca. El mensaje nombra el recurso, nunca
   valores secretos.
2. **Cada consulta a BigQuery** (`GovernedClient`, A-09, con `check_sql` / `check_table_ref`): todo
   `proyecto.dataset.tabla` entre comillas que mencione la consulta debe pertenecer al entorno activo; si no,
   `EnvironmentViolation` **antes** de salir al API. Como los destinos de los catálogos salen de la tabla
   `organizaciones` (datos), esta guardia es la que impide que un `catalog_id` o una organización DEV apunten a una
   tabla PROD (y al revés).
   En PROD la guardia admite cualquier proyecto y dataset salvo los internos y los de DEV; en DEV sigue limitada a su lista. Las etiquetas `managed_by` de A-06 no bastan para considerar una tabla "de este entorno".
3. **Auditoría**: usa el dataset de control activo; DEV no puede escribir en `catalog_manager.auditoria`
   (bloqueado por la guardia del punto 2).
4. **TEST**: `install_test_guards` hace que `bigquery.Client.query/get_table/...` y `ftplib.FTP.connect` reales lancen
   `RealResourceInTest`. Los dobles de las pruebas, que reemplazan la clase, no se ven afectados. La suite no lee
   `.env` ni necesita credenciales.
5. **Scripts administrativos**: `migrate_audit_schema.py`, `label_managed_tables.py`, `grant_bigquery_access.py` y
   `backup_catalog_manager.py` operan sobre **PROD**: escribir exige `--environment production` y
   `--environment development` los rechaza (no tienen modo DEV). Sin ese argumento solo hacen dry-run. Los scripts FTP
   (A-05) no se tocaron. La identidad (`bdccenter`) y el entorno son controles distintos: ser `bdccenter` no decide
   dónde se escribe.
6. **Frontend** (`src/lib/appEnvironment.ts`, ejecutado en `next.config.ts`): `NEXT_PUBLIC_APP_ENV=development` solo
   admite un backend local; `production`, un backend `https` no local; sin `NEXT_PUBLIC_APP_ENV` y con un backend
   remoto → error (no se asume production); `authDomain` debe corresponder al `projectId`. **Es una ayuda contra
   errores, no una barrera de seguridad**: la seguridad real está en el backend y en GCP. La lista de backends DEV
   desplegados (`DEV_API_ORIGINS`) está vacía hasta que exista uno.
7. **Arranque visible**: el log registra `environment=… gcp_project=… control_dataset=… firebase_project=…` (sin
   secretos).

A-14 (CSP, CORS), A-15 (rate limit) y A-18 (rutas, docs solo fuera de producción) no cambian.

## Datos DEV (sintéticos)

Creados con `bdccenter` en `base-maestra-gn` (ubicación `US`, etiquetas `environment=development`, acceso solo
`projectOwners` y `bdccenter`):

- `catalog_manager_dev`: las 7 tablas de control con el esquema de PROD (`CREATE TABLE … LIKE`, sin datos) y una
  organización ficticia `Demo DEV` (`proyecto_bigquery=base-maestra-gn`, `dataset_catalogos=raw_catalogos_dev`).
- `raw_catalogos_dev`: vacío; los catálogos DEV se crean desde la propia app.

No se copió ningún dato real. Los usuarios se registran solos al iniciar sesión (cuentas reales de Google, sobre
Firebase compartido), por lo que `catalog_manager_dev.usuarios` guarda correos de quienes prueben.

## Procedimiento local

1. `backend/.env` a partir de `backend/.env.example` (ya viene en modo DEV): `ENVIRONMENT=development`,
   `CATALOG_MANAGER_DATASET=catalog_manager_dev`, `FTP_HOST=localhost`, `FTP_USER`/`FTP_PASSWORD` falsos,
   `SUPER_ADMIN_EMAILS` propio. **Un `.env` antiguo que apunte a `catalog_manager` o al FTP real dejará de arrancar
   (a propósito).** Para probar imágenes en DEV hace falta un FTP local o falso; sin él, subir/consultar imágenes
   falla con el mensaje genérico (no toca el FTP real).
2. `frontend/.env.local`: `NEXT_PUBLIC_APP_ENV=development`, `NEXT_PUBLIC_API_URL=http://127.0.0.1:8000`.
3. Arrancar y comprobar en el log la línea `Catalog Manager starting environment=development …`.
4. Pruebas: `python -m unittest discover -s tests` desde `backend/` (entorno `test`, sin red).

## Procedimiento futuro (Cloud Run, A-22 / A-26) — LEGADO

> La producción actual corre en Coolify (Railway ya no se utiliza y su proyecto fue eliminado; `docs/runbook-despliegue.md` es LEGACY); esta sección describe el plan de Cloud Run que no se ejecutó. Un entorno DEV desplegado, si se crea, tendría que definirse sobre la plataforma de producción actual (Coolify).

- Servicio `-prod`: `ENVIRONMENT=production`, `CATALOG_MANAGER_DATASET=catalog_manager`, FTP real y secretos desde
  Secret Manager, `CORS_ORIGINS` con la URL https del frontend. Frontend: `_APP_ENV=production` en `cloudbuild.yaml`.
- Servicio `-dev`: `ENVIRONMENT=development`, `catalog_manager_dev`, FTP falso, secretos propios `dev-*`
  (**no** montar los de PROD), cuenta de servicio propia. Su origen se agrega a `DEV_API_ORIGINS` del frontend.
- Para una organización nueva con otro proyecto de BigQuery hay que agregarlo a `PROD_CATALOG_DESTINATIONS`
  (`backend/app/environments.py`) y desplegar; sin eso la guardia bloquea sus consultas (a propósito).

## Qué falta (por eso PARCIAL)

| Pendiente | Efecto hoy |
|---|---|
| Proyecto de GCP DEV dedicado | DEV y PROD comparten `base-maestra-gn`; la separación es por dataset + guardias de software. Quien tenga ADC de `bdccenter` puede escribir en ambos datasets: **IAM no impide el cruce**, solo el código |
| Firebase DEV | un solo Firebase Auth para DEV y PROD (mismos usuarios y misma API key, A-13) |
| Cuenta de servicio DEV y secretos `dev-*` | no existen; DEV usa credenciales del desarrollador |
| FTP DEV | no hay servidor falso preparado; el FTP real queda bloqueado en DEV (A-05 cancelada) |
| Cloud Run DEV/PROD | LEGACY: PROD corrió en Railway (ya no se utiliza) y corre actualmente en Coolify; no hay despliegue DEV |

La creación de un proyecto, la facturación, Firebase DEV, IAM y secretos DEV queda fuera de A-21 (A-12 sigue PARCIAL).
Las guardias de nombres por sí solas **no** son una separación completa: este documento declara el nivel alcanzado.
