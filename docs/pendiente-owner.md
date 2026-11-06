# Permisos que solo un Owner de `base-maestra-gn` puede otorgar

> **LEGACY / NOTA DE DESPLIEGUE:** Los permisos de este documento (`secretAccessor` condicional sobre `ftp-*`, etc.) corresponden al diseño histórico de Cloud Run y al periodo posterior en Railway. Railway ya no se utiliza y el proyecto fue eliminado. La producción actual corre en **Coolify**; el almacenamiento y la entrega actuales de secretos en Coolify permanecen **NOT VERIFIED**.

> **Actualización 2026-10-19 (verificado con `bdccenter`, solo lectura):** los 3
> permisos de abajo **ya están aplicados**. `catalog-manager-api` tiene
> `roles/bigquery.jobUser` y un `roles/secretmanager.secretAccessor` **condicional**
> de proyecto ("solo-secretos-ftp-catalog-manager",
> `resource.name.startsWith("projects/573195873234/secrets/ftp-")`), que cubre
> `ftp-user` y `ftp-password` y no `credenciales-json`. Por eso las políticas IAM
> de cada secreto están vacías (es lo esperado con este binding). Los comandos de
> abajo quedan como referencia/alternativa por secreto. Ver A-04 en
> `docs/plan-seguridad.md`.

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

## Verificación del acceso a secretos (A-04, solo lectura)

Los comandos 2) y 3) de arriba son el binding **por secreto** (mínimo privilegio;
con solo dos secretos no hace falta el binding condicional de proyecto). Después de
aplicarlos, quien tenga permisos puede comprobar que quedó así. Ningún comando
imprime el valor de un secreto.

```powershell
$sa = "catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com"

# a) Políticas por secreto: vacías si se usa el binding condicional de proyecto; con
#    binding por secreto debe aparecer solo la SA del backend con secretAccessor
gcloud secrets get-iam-policy ftp-user --project base-maestra-gn
gcloud secrets get-iam-policy ftp-password --project base-maestra-gn

# b) Roles de la SA a nivel proyecto: NO debe tener secretAccessor sin condición ni
#    owner / editor / secretmanager.admin / iam.securityAdmin / resourcemanager.projectIamAdmin
gcloud projects get-iam-policy base-maestra-gn --flatten="bindings[].members" --filter="bindings.members:serviceAccount:$sa" --format="table(bindings.role,bindings.condition.title)"

# c) Quién más tiene roles de Secret Manager en el proyecto (hallazgos, no se borra nada)
gcloud projects get-iam-policy base-maestra-gn --flatten="bindings[].members" --filter="bindings.role:roles/secretmanager" --format="table(bindings.role,bindings.members,bindings.condition.title)"

# d) Acceso real de la SA (requiere poder suplantarla; la salida se descarta)
foreach ($s in "ftp-user", "ftp-password") {
  gcloud secrets versions access 1 --secret=$s --project=base-maestra-gn --impersonate-service-account=$sa *> $null
  "$s : " + $(if ($LASTEXITCODE -eq 0) { "ACCESS OK" } else { "DENIED" })
}

# e) Otro secreto (distinto de ftp-*): debe dar DENIED. Elegir uno no sensible; la salida se descarta
$otro = "NOMBRE_DE_OTRO_SECRETO"
gcloud secrets versions access 1 --secret=$otro --project=base-maestra-gn --impersonate-service-account=$sa *> $null
"$otro : " + $(if ($LASTEXITCODE -eq 0) { "ACCESS OK (hallazgo)" } else { "DENIED (esperado)" })
```

El backend no llama a la API de Secret Manager: Cloud Run inyecta los secretos como
variables (`--set-secrets "FTP_USER=ftp-user:<VERSION>,FTP_PASSWORD=ftp-password:<VERSION>"`,
ver `docs/runbook-despliegue.md`, paso 4) y `app/config.py` las lee como
`FTP_USER` / `FTP_PASSWORD`. Las versiones son numéricas y fijas (A-27, `docs/secretos-versiones.md`); estas verificaciones de acceso son solo del Owner (leen el valor y lo descartan), no un procedimiento de despliegue.
