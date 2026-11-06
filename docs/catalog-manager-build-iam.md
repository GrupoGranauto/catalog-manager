# Identidad de build de Catalog Manager: handoff para el Owner

> **LEGACY / NOTA DE DESPLIEGUE:** Este documento prepara el build con **Cloud Build / Artifact Registry** para Cloud Run, plan que **nunca se ejecutó**. Posteriormente la producción utilizó Railway, pero Railway ya no se utiliza y su proyecto fue eliminado. La producción actual corre en **Coolify**. El mecanismo exacto de build y publicación utilizado actualmente por Coolify permanece **NOT VERIFIED**.

Estado: **BUILD BLOQUEADO hasta que el Owner configure la identidad.** El repositorio de imágenes (`catalog-manager-prod`, Docker, `us-central1`) existe y su política propia está vacía (sin `allUsers` ni `allAuthenticatedUsers`).
Este documento no se ha ejecutado: no se creó ninguna cuenta ni binding, no se construyó ni subió ninguna imagen. Prepara una única build controlada.

Tres identidades **distintas** (nunca se mezclan):

| Identidad | Para qué | Estado |
|---|---|---|
| `catalog-manager-build@base-maestra-gn.iam.gserviceaccount.com` | ejecutar el build y subir la imagen | **no existe** (a crear por el Owner; 0 llaves) |
| quien despliega (`bdccenter` con `scripts/deploy_cloud_run.py`) | crear la revisión de Cloud Run | existe |
| `catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com` | runtime del servicio | existe (0 llaves) |

## Por qué no se usa otra cuenta

- **Cuenta heredada de Cloud Build** (`573195873234@cloudbuild.gserviceaccount.com`, la que usaría `gcloud builds submit` por defecto): solo tiene `roles/cloudbuild.builds.builder` a nivel de proyecto, pero lo comparten otros sistemas
  y ese rol permite escribir en **cualquier** repositorio de Artifact Registry y en objetos de **cualquier** bucket del proyecto compartido. Un paquete comprometido durante el build podría sobrescribir imágenes ajenas.
- **Cuenta de Compute por defecto**: roles amplios y `secretAccessor` sin condición (A-36). **Nunca** para Catalog Manager.
- **Runtime `catalog-manager-api`**: el build no debe poder actuar con la identidad del servicio.
- **Llaves JSON / `GOOGLE_APPLICATION_CREDENTIALS` / `credenciales-json`**: no se usan. La cuenta nueva debe nacer con **0 llaves USER_MANAGED**.

## REQUIRED (solo lo necesario para construir y subir la imagen)

La cuenta de build lee la fuente, ejecuta `docker build`, sube a `catalog-manager-prod` y escribe sus logs. Nada más.

| Principal | Recurso | Rol | Motivo | Evidencia |
|---|---|---|---|---|
| `catalog-manager-build` | repositorio `catalog-manager-prod` (us-central1) | `roles/artifactregistry.writer` | subir la imagen (`artifactregistry.repositories.uploadArtifacts`, `tags.*`) | permisos del rol (`gcloud iam roles describe`) y de `roles/cloudbuild.builds.builder`; **a nivel de repositorio**, no de proyecto ni de otros repositorios |
| `catalog-manager-build` | proyecto `base-maestra-gn` | `roles/logging.logWriter` | escribir los logs del build (`logging.logEntries.create`) con `logging: CLOUD_LOGGING_ONLY`, que es la opción documentada para una cuenta propia | documentación de Cloud Build (con cuenta propia los logs no pueden ir al bucket de Google) y metadatos del rol |
| `catalog-manager-build` | bucket de fuente (ver abajo) | `roles/storage.objectViewer` | leer el código subido (`storage.objects.get`) | permisos de `roles/cloudbuild.builds.builder`; **confirmar en el primer build**: un 403 al leer la fuente indicaría falta de este rol |
| `bdccenter@grupogranauto.mx` | cuenta `catalog-manager-build` (solo esa) | `roles/iam.serviceAccountUser` | `iam.serviceAccounts.actAs`, para iniciar el build con una cuenta propia | documentación (`actAs` para quien usa una cuenta propia); **no** a nivel de proyecto |
| Cloud Build service agent (`service-573195873234@gcp-sa-cloudbuild.iam.gserviceaccount.com`) | — | **ninguno nuevo** | la cuenta de build está en el **mismo** proyecto; conserva `roles/cloudbuild.serviceAgent` | documentación: solo hace falta `roles/iam.serviceAccountTokenCreator` para una cuenta de **otro** proyecto |

`bdccenter` ya tiene `cloudbuild.builds.create` y `artifactregistry.repositories.uploadArtifacts` sobre el repositorio (verificado); no necesita más permisos propios.

### Fuente del build (staging)

`gcloud builds submit` sube el código a Cloud Storage. Por defecto usaría `gs://base-maestra-gn_cloudbuild/source/`, un bucket **compartido** (`US`, UBLA apagado) con fuentes de otros sistemas.
Como tiene UBLA apagado no admite condiciones IAM por prefijo, así que darle `objectViewer` a la cuenta de build sobre ese bucket **le permitiría leer el código de otros sistemas**.

**Recomendado (no creado):** un bucket de fuente dedicado, p. ej. `catalog-manager-build-source` (`us-central1`, UBLA activado, Public Access Prevention `enforced`, borrado de objetos a los 7 días) y subir con
`--gcs-source-staging-dir gs://catalog-manager-build-source/source`. El `objectViewer` se concede **solo sobre ese bucket**. `bdccenter` puede crear el bucket (`storage.buckets.create`) pero no puede conceder IAM: lo concede el Owner.
Alternativa menos segura: aceptar el bucket compartido y su lectura por la cuenta de build.

## NOT REQUIRED

La cuenta de build **no** necesita (y no debe recibir):

| Rol | Por qué no |
|---|---|
| `roles/owner`, `roles/editor` | no administra el proyecto |
| `roles/storage.admin`, `roles/storage.objectAdmin` | solo lee un bucket de fuente |
| `roles/secretmanager.secretAccessor` | el build no usa secretos (los de FTP los recibe el servicio al desplegar, no el build) |
| `roles/run.admin` | no despliega: el despliegue es `scripts/deploy_cloud_run.py` |
| `roles/iam.serviceAccountTokenCreator` | no impersona cuentas |
| `roles/bigquery.*` | no toca datos |
| Firebase (`roles/firebaseauth.*`) | no autentica |
| `roles/logging.admin` | solo escribe logs |
| `roles/artifactregistry.admin` | no administra repositorios; `writer` sobre `catalog-manager-prod` basta |
| llaves JSON | `USER_MANAGED = 0` desde el inicio |

## Pasos del Owner (propuestos; **no ejecutados**)

```bash
gcloud iam service-accounts create catalog-manager-build --project base-maestra-gn --display-name "Catalog Manager - build"
gcloud artifacts repositories add-iam-policy-binding catalog-manager-prod --location us-central1 --project base-maestra-gn \
  --member serviceAccount:catalog-manager-build@base-maestra-gn.iam.gserviceaccount.com --role roles/artifactregistry.writer
gcloud projects add-iam-policy-binding base-maestra-gn \
  --member serviceAccount:catalog-manager-build@base-maestra-gn.iam.gserviceaccount.com --role roles/logging.logWriter
gcloud iam service-accounts add-iam-policy-binding catalog-manager-build@base-maestra-gn.iam.gserviceaccount.com --project base-maestra-gn \
  --member user:bdccenter@grupogranauto.mx --role roles/iam.serviceAccountUser
# fuente (si se acepta el bucket dedicado): crearlo y conceder objectViewer SOLO sobre él a catalog-manager-build
```

## Una sola build controlada (cuando el IAM esté listo)

1. Verificar (solo lectura): la cuenta existe y no está deshabilitada, **0 llaves USER_MANAGED**, y los bindings anteriores (nada más).
2. Confirmar el contexto: `gcloud meta list-files-for-upload backend` debe listar solo `Dockerfile`, `requirements.txt` y `app/**` (`backend/.gcloudignore`, lista blanca; hoy sin él subiría `.env` y `.venv`).
3. Construir (el tag es el commit exacto; nunca `latest`):

   ```bash
   gcloud builds submit backend --config backend/cloudbuild.yaml --project base-maestra-gn --region us-central1 \
     --gcs-source-staging-dir gs://<bucket-de-fuente>/source --substitutions _TAG=$(git rev-parse HEAD)
   ```

4. Resolver el **digest real** del tag (solo lectura) y desplegar **por digest**, nunca por tag:

   ```bash
   gcloud artifacts docker images describe us-central1-docker.pkg.dev/base-maestra-gn/catalog-manager-prod/backend:<sha> \
     --format="value(image_summary.fully_qualified_digest)"
   ```

5. Dry-run de `scripts/deploy_cloud_run.py --image <ese digest> …`; el despliegue real es otro paso.

`cloudbuild.yaml` solo **construye y sube**: no despliega, no lee Secret Manager, no cambia IAM ni ejecuta migraciones.
