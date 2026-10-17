# Permisos que solo un Owner de `base-maestra-gn` puede otorgar

Estado (2026-10-17): ya se creó la cuenta de servicio del backend, los secretos del
FTP y el acceso a los 8 datasets de BigQuery. Faltan **3 permisos IAM** que
requieren `resourcemanager.projects.setIamPolicy` / `secretmanager.secrets.setIamPolicy`
(ninguna de las cuentas usadas los tiene). Quien sea Owner (hoy:
aarellano@grupogranauto.mx) puede ejecutarlos tal cual:

```powershell
# 1) Que el backend pueda ejecutar consultas en BigQuery (se facturan a este proyecto)
gcloud projects add-iam-policy-binding base-maestra-gn --member "serviceAccount:catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com" --role roles/bigquery.jobUser

# 2) y 3) Que el backend pueda leer SOLO estos dos secretos (usuario y contraseña del FTP)
gcloud secrets add-iam-policy-binding ftp-user --project base-maestra-gn --member "serviceAccount:catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com" --role roles/secretmanager.secretAccessor
gcloud secrets add-iam-policy-binding ftp-password --project base-maestra-gn --member "serviceAccount:catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com" --role roles/secretmanager.secretAccessor
```

Alcance: el rol `bigquery.jobUser` solo permite crear consultas; el acceso a los
datos sigue limitado a los 8 datasets ya configurados. Los secretos son nuevos
(`ftp-user`, `ftp-password`); no afecta a `credenciales-json` ni a los otros
servicios del proyecto (auto-version, inventario-api, kommo-webhook, etc.).

Para deshacer: `gcloud projects remove-iam-policy-binding ...` / `gcloud secrets
remove-iam-policy-binding ...` con los mismos argumentos.
