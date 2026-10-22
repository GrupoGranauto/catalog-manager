# Revisión trimestral de IAM (A-36)

Fila del plan: *"Revisión trimestral de IAM, accesos a datasets, usuarios/roles y claves"* — riesgo: deriva de permisos; responsable: Seguridad. Esta acción es un **proceso**, no una limpieza: inventario de solo lectura → evidencia → hallazgos → responsables → remediación propuesta.
Los cambios de IAM los decide y ejecuta un Owner (A-12). Estado: **CORREGIDO** como proceso (procedimiento + primera revisión ejecutada + herramienta y pruebas). Quedan abiertos: la firma (sign-off) del Owner/Seguridad sobre esta primera revisión,
la visibilidad de la organización y las remediaciones, que no forman parte de A-36.

## Objetivo, frecuencia y alcance

- **Frecuencia: cada 3 meses.** La primera revisión es del 2026-10-22; la siguiente corresponde a más tardar en enero de 2027. No hay fechas corporativas inventadas.
- **Identidad:** exclusivamente `bdccenter@grupogranauto.mx`, proyecto `base-maestra-gn`; sin otra cuenta ni alternativa. Si falta sesión o permiso, la revisión se detiene.
- **Recursos revisados** (lista cerrada en `scripts/quarterly_iam_review.py`): IAM de los 7 proyectos de datos de Catalog Manager (`base-maestra-gn`, `-delbravo`, `gasme-bi`, `-huerpel`, `-mena`, `-sado`, `-sierra`); cuentas de servicio y **llaves USER_MANAGED**;
  Owner/Editor/Admin, Token Creator, `serviceAccountUser`; acceso a datasets (`catalog_manager`, respaldos, DEV, `raw_catalogos` de cada proyecto); Secret Manager (acceso efectivo de la cuenta de runtime); Cloud Run y bindings públicos; Storage, Logging, WIF/roles personalizados.
  La lista de proyectos se compara con `catalog_manager.organizaciones`: un proyecto nuevo ahí sale como hallazgo.
- **No es una auditoría org-wide:** el IAM de la organización (`754725890456`), Google Workspace/2SV y el IAM de los buckets (`bdccenter` no tiene `storage.buckets.getIamPolicy`) son **NO VERIFICABLES** y la herramienta lo declara. Un 403 nunca se interpreta como «sin hallazgos».

## Responsables (roles, no personas)

| Rol | Hace |
|---|---|
| Operador técnico | ejecuta el script (solo lectura), guarda el resumen sanitizado y lo compara con el trimestre anterior |
| Owner / Seguridad | revisa los hallazgos de privilegio, decide la remediación, firma la revisión |
| Dueños de datos / de cada servicio | confirman si un acceso sigue siendo necesario |

## Procedimiento

```bash
python scripts/quarterly_iam_review.py --out docs/iam-reviews/AAAA-Qn.json --compare docs/iam-reviews/<anterior>.json
```

- Solo lectura: `get-iam-policy`, `list`, `bq show`, `SELECT`. Una guardia (`assert_read_only`) rechaza cualquier otro comando; no hay opciones de `--apply`, `--fix`, `--delete`, `--remove`, `--grant` ni `--revoke`; no habilita APIs; no genera comandos de remediación.
- Salida **sanitizada**: personas enmascaradas (`ab***@dominio`), cuentas de servicio técnicas exactas (necesarias para detectar cambios), sin tokens, llaves ni volcados crudos. Los volcados temporales no se guardan en el repositorio.
- El archivo `docs/iam-reviews/AAAA-Qn.json` es la evidencia versionada: fecha, cuenta, proyectos, alcance NO VERIFICABLE, entradas comparables, estado de la cuenta de runtime, Cloud Run/Storage/Logging, hallazgos con severidad, responsable y estado.
- **Comparación:** detecta principales y roles nuevos o retirados, llaves USER_MANAGED nuevas, bindings públicos nuevos y condiciones cambiadas (el identificador de condición incluye el título y un hash de la expresión). Limitación: dos personas con las mismas iniciales y dominio aparecen como el mismo principal enmascarado.

### Checklist

- [ ] cuenta y proyecto correctos (`bdccenter` / `base-maestra-gn`, token válido)
- [ ] IAM de los 7 proyectos; proyecto nuevo en `organizaciones`
- [ ] Owner/Editor de personas y de cuentas de servicio (incluidas las predeterminadas)
- [ ] cuentas de servicio y llaves USER_MANAGED (esperado para Catalog Manager: 0)
- [ ] Token Creator, `serviceAccountUser`, `serviceAccountAdmin`
- [ ] acceso a datasets: `catalog_manager`, respaldos (la runtime NO debe tener acceso), DEV, `raw_catalogos`
- [ ] Secret Manager: acceso efectivo de la runtime = rol + recurso + condición (solo `ftp-*`; `credenciales-json` = no)
- [ ] Cloud Run: servicios públicos (`allUsers`) y si Catalog Manager está desplegado
- [ ] WIF y cuenta de despliegue (A-22); Storage y Logging de Catalog Manager (A-34, A-32); `firebaseauth.viewer` (A-31)
- [ ] principales eliminados y condiciones; dominios externos
- [ ] comparar con el trimestre anterior
- [ ] revisión de Owner/Seguridad y **sign-off** (pendiente en la primera revisión)

### Severidad y estado

CRITICAL / HIGH / MEDIUM / LOW / INFO. Ejemplos: llave USER_MANAGED en la runtime = CRITICAL; Owner, Editor, Token Creator amplio, `secretAccessor` sin condición, `allUsers` inesperado = HIGH; `bigquery.admin`/`storage.admin`/`run.admin` = MEDIUM; sin visibilidad = INFO (no es una vulnerabilidad por sí mismo).
Estados: OPEN, ACCEPTED, BLOCKED, RESOLVED. Un acceso amplio aceptado debe documentar el motivo, el responsable y la fecha de revisión; «aceptado» no significa «seguro».

## Primera revisión (2026-10-22)

Resumen por severidad: HIGH 86, MEDIUM 89, LOW 9, INFO 4 (granular en `docs/iam-reviews/2026-Q4.json`; **todos OPEN o BLOCKED**, ninguno resuelto ni aceptado). Cambios en GCP: **ninguno**.

| Severidad | Recurso | Hallazgo | Cambio desde A-12 | Estado |
|---|---|---|---|---|
| HIGH | 24 cuentas de servicio en 6 proyectos | **43 llaves USER_MANAGED** (16 en `base-maestra-gn`: Compute, `api-382`, `autoinsights`, `drive-gpt`, `drive-py`, `mcp-bigquery-reader`, `openclaw-chat`, `sftp-load`; fechas 2024-03 a 2026-06); la runtime de Catalog Manager: **0** | A-12 reportó **0** en `base-maestra-gn`: las llaves ya existían, fue un error de inventario de A-12 (ver abajo) | OPEN |
| HIGH | Owner/Editor | 14 asignaciones Owner y 7 Editor a personas, 13 Owner/Editor a cuentas de servicio (Compute, App Engine, `cloudservices`, `gs-abd`) en los 7 proyectos; en `base-maestra-gn`: 1 Owner (`aa***`), Editor a `dr***`, App Engine y `cloudservices` | igual en `gn`; los otros 6 proyectos son **alcance nuevo** (A-12 solo cubrió `gn`) | OPEN |
| HIGH | Token Creator / `serviceAccountUser` de proyecto | `gn`: Token Creator a `firebase-adminsdk-fbsvc`, `openclaw-chat` y al agente de Pub/Sub; `serviceAccountUser` a `grupo-sierra-ai`, `sftp-load` y `dr***`; patrón repetido en otros proyectos | igual (puede impersonar la runtime de Catalog Manager) | OPEN |
| HIGH | Cuenta Compute por defecto (`gn`) | `run.admin`, `cloudfunctions.admin`, `pubsub.admin`, `dataflow.admin`, `secretAccessor` sin condición, `bigquery.dataEditor`, `storage.objectAdmin`; sigue siendo la identidad de los servicios de otros sistemas | igual — riesgo compartido (A-26) | OPEN |
| MEDIUM | 6 de 8 servicios de Cloud Run | `allUsers` con `run.invoker` (`auto-version`, `backend-inventario-gemini`, `cloudtalk-allcalls`, `inventario-api`, `kommo-webhook`, `my-flask-app`); todos ajenos a Catalog Manager | igual | OPEN (dueños) |
| MEDIUM | `catalog_manager` | la runtime es WRITER: puede modificar/borrar `auditoria` | igual (A-32) | OPEN |
| MEDIUM | `raw_catalogos` de 7 proyectos | la runtime es WRITER en 8 datasets (los de 11 organizaciones + `catalog_manager`) | igual (A-33) | OPEN |
| MEDIUM | Dominios externos | `autoinsights.mx` (`bigquery.user`), `gasme.mx` (2 Editor en `gasme-bi`), `gruposado.com` (`storage.objectAdmin`) | `autoinsights.mx` igual; los demás **nuevos** (más proyectos) | OPEN |
| MEDIUM | `bigquery.admin`/`storage.admin`/`run.admin` | múltiples personas y cuentas en los 7 proyectos | igual en `gn`; ampliado | OPEN |
| LOW | 9 referencias a la cuenta `autoinsights` **eliminada** (`deleted:serviceAccount`) en 6 proyectos | limpieza por Owner | nuevo | OPEN |
| INFO | Organización, IAM de buckets | **NO VERIFICABLE con bdccenter** | igual | BLOCKED |
| INFO | Catalog Manager | Cloud Run: NO existe; bucket de imágenes (A-34): NO existe; bucket/sink de auditoría (A-32): NO existen; WIF/cuenta de despliegue (A-22): NO existen; custom roles: ninguno; `firebaseauth.viewer` a la runtime: **no concedido** (necesario para cerrar A-31) | igual | BLOCKED |

### Cuenta de runtime `catalog-manager-api`

| | |
|---|---|
| Roles de proyecto | `bigquery.jobUser`; `secretmanager.secretAccessor` **condicionado** a `resource.name.startsWith("projects/573195873234/secrets/ftp-")` (`solo-secretos-ftp-catalog-manager`) |
| Datasets | WRITER en `catalog_manager` y en `raw_catalogos` de los 7 proyectos; **sin** acceso a `catalog_manager_backups` ni a los datasets DEV (`catalog_manager_dev`, `raw_catalogos_dev`) |
| Llaves | 0 USER_MANAGED |
| Quién puede actuar como ella / emitir su token | `bdccenter` (`actAs`), y por roles de proyecto: Token Creator (`firebase-adminsdk-fbsvc`, `openclaw-chat`, agente de Pub/Sub) y `serviceAccountUser` (`grupo-sierra-ai`, `sftp-load`, `dr***`) |
| Logging / Storage / Firebase | sin roles de Logging, Storage ni `firebaseauth.viewer` |

### Secret Manager y A-04 (reconciliación)

Acceso **efectivo** de la runtime (rol + recurso + condición): `ftp-user` **sí**, `ftp-password` **sí**, `credenciales-json` **no**. **A-04 sigue vigente: no hay regresión.** La cuenta Compute por defecto sí puede leer `credenciales-json` (`secretAccessor` sin condición, como en A-12).

**Fe de erratas de A-33** (`docs/identidades-por-organizacion.md` y la fila de A-33 del plan): dicen que `secretAccessor` está concedido «a nivel proyecto» y que la runtime podría leer los 3 secretos. Es **incorrecto**: ese binding existe pero está condicionado a `ftp-*`; mi consulta de entonces filtró por miembro
sin mostrar la condición. El exceso real de lectura de secretos es el de la cuenta Compute por defecto, no el de la runtime. Corregido después en docs/identidades-por-organizacion.md y en la fila de A-33 (con fe de erratas).

### Discrepancia con A-12: llaves USER_MANAGED

`docs/iam-auditoria.md` afirma 0 llaves administradas por el usuario en las 18 cuentas de `base-maestra-gn`. Hoy hay 16 en 8 de esas cuentas (la más reciente, 2026-06-24), todas anteriores a A-12. Se verificó con `gcloud iam service-accounts keys list` (columna `KEY_TYPE=USER_MANAGED`). Conclusión: **error de inventario de A-12**, no una llave nueva.
Acción: el Owner debe decidir qué llaves siguen en uso y migrar a identidades sin llaves; esta revisión no crea, borra ni deshabilita ninguna. Corregido después en docs/iam-auditoria.md y en la fila de A-12 (con fe de erratas).

## Remediación (propuesta; no ejecutada)

Las reducciones se priorizan con el Owner (A-12 / A-26): (1) llaves USER_MANAGED y Token Creator/`serviceAccountUser` de proyecto → nivel de cuenta concreta; (2) Owner/Editor de cuentas de servicio y de personas; (3) acceso de la cuenta Compute a secretos; (4) retirar los principales eliminados y los dominios externos que ya no se necesiten;
(5) cuando exista A-33, reducir el WRITER amplio de la runtime. Nada de esto se hizo.

## Limitaciones

- Sin visibilidad de la organización, de Workspace ni del IAM de buckets; el uso real (`JOBS_BY_PROJECT`) tampoco es legible.
- La revisión es una fotografía de IAM de proyecto y datasets: no prueba el acceso heredado ni el efectivo por condiciones no evaluables (una condición que no se puede evaluar se trata como «indeterminado», no como segura).
- El script lista todos los principales con roles amplios: el volumen inicial es alto porque la base de partida refleja el estado compartido del proyecto; en las siguientes revisiones lo útil es la **comparación**.
- Pendientes: sign-off del Owner/Seguridad de esta primera revisión; remediaciones; erratas de A-12 y A-33.
