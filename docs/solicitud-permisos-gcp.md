# Solicitud de permisos en Google Cloud (proyecto `base-maestra-gn`)

Para: administrador de Google Cloud / TI de Grupo Gran Auto.
De: gduran@grupogranauto.mx (proyecto Catalog Manager).

## Contexto
Catalog Manager (administrador multiempresa de catálogos) se va a desplegar en
Cloud Run dentro de `base-maestra-gn`, el mismo proyecto donde ya viven sus
metadatos en BigQuery y su Firebase Auth. Al preparar el despliegue se comprobó
que la cuenta gduran@grupogranauto.mx **no puede** crear recursos en ese
proyecto (solo tiene permisos de BigQuery y de crear buckets):

| Permiso comprobado | ¿Lo tiene? |
|---|---|
| Habilitar APIs (`serviceusage.services.enable`) | No |
| Crear cuentas de servicio (`iam.serviceAccounts.create`) | No |
| Crear servicios de Cloud Run (`run.services.create`) | No |
| Crear secretos (`secretmanager.secrets.create`) | No |
| Crear repositorios de Artifact Registry | No |
| Ejecutar Cloud Build | No |
| Leer / modificar la política IAM del proyecto | No |
| Consultas y permisos de datasets de BigQuery | Sí |

## Opción A (recomendada): dar estos roles a gduran@grupogranauto.mx en `base-maestra-gn`
| Rol | Para qué |
|---|---|
| `roles/serviceusage.serviceUsageAdmin` | Habilitar Cloud Run, Cloud Build, Artifact Registry y Secret Manager |
| `roles/iam.serviceAccountAdmin` | Crear la cuenta de servicio del backend |
| `roles/iam.serviceAccountUser` | Desplegar Cloud Run usando esa cuenta de servicio |
| `roles/resourcemanager.projectIamAdmin` | Darle a esa cuenta el rol `bigquery.jobUser` (se puede omitir si el administrador lo otorga él mismo, ver abajo) |
| `roles/run.admin` | Crear y actualizar los servicios de Cloud Run |
| `roles/cloudbuild.builds.editor` | Compilar las imágenes |
| `roles/artifactregistry.admin` | Crear el repositorio de imágenes |
| `roles/secretmanager.admin` | Guardar las credenciales del FTP |
| `roles/storage.admin` | Bucket de código fuente que usa el despliegue |

Atajo temporal equivalente: `roles/editor` + `roles/resourcemanager.projectIamAdmin`
durante el despliegue, retirándolos después.

Además, si el despliegue falla con errores de permisos de Cloud Build, hay que dar
a la cuenta de servicio de Compute por defecto
(`573195873234-compute@developer.gserviceaccount.com`) el rol
`roles/cloudbuild.builds.builder`.

## Opción B: el administrador ejecuta la preparación
Comandos (PowerShell; sustituir la cuenta si se usa otra):
```powershell
gcloud config set project base-maestra-gn
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com
gcloud iam service-accounts create catalog-manager-api --display-name "Catalog Manager API"
gcloud projects add-iam-policy-binding base-maestra-gn --member "serviceAccount:catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com" --role roles/bigquery.jobUser
```
Con eso, el resto (permisos de datasets, secretos, despliegue) lo haría
gduran siguiendo `docs/runbook-despliegue.md`, aunque seguiría necesitando
`roles/run.admin`, `roles/cloudbuild.builds.editor`, `roles/artifactregistry.admin`,
`roles/secretmanager.admin`, `roles/storage.admin` y
`roles/iam.serviceAccountUser` sobre la cuenta de servicio.

## Qué se va a crear (y qué no se toca)
- Cuenta de servicio `catalog-manager-api` con `bigquery.jobUser` en el proyecto y
  escritura únicamente en 8 datasets (`catalog_manager` y `raw_catalogos` de
  base-maestra-gn, y `raw_catalogos` de delbravo, huerpel, mena, sado, sierra y
  gasme-bi). Se hace con un script con simulación, respaldo previo y reversión.
- 2 secretos (credenciales del FTP), 2 servicios de Cloud Run y 1 repositorio de
  imágenes. Región `us-central1`, máximo 3 instancias por servicio.
- No se modifican datos de BigQuery, usuarios, ni el Firebase existente (solo se
  agregará el dominio de la app a los dominios autorizados cuando exista).
