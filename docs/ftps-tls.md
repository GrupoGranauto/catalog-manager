# Transporte FTPS verificado (A-35)

Fila del plan: *"Certificado FTP para `ftp.bi-grupogranauto.mx` y FTP plano desactivado en el servidor"* — riesgo: degradación a texto plano; esfuerzo bajo; responsable: **Host**. Son dos controles distintos:

| Control | Quién | Estado |
|---|---|---|
| **El cliente** (Catalog Manager) solo usa FTPS, valida certificado y nombre y nunca degrada | Dev | **Aplicado y probado** |
| **El servidor** exige TLS / tiene el FTP plano deshabilitado, y tiene certificado válido para `ftp.bi-grupogranauto.mx` | Host | **No cumplido / no verificable por la app** |

Estado: **PARCIAL** (el cliente está endurecido; el cierre real depende del hosting y de A-05).

## Protocolo real

FTPS **explícito** en el puerto 21: conexión TCP → `AUTH TLS` → canal de control cifrado → `USER`/`PASS` → `PBSZ`/`PROT P` (canal de datos cifrado) → operaciones. Servidor: `svgs422.serverneubox.com.mx` (el valor de `FTP_HOST`).
Es el mismo flujo que implementa `ftplib.FTP_TLS`; las credenciales no se envían antes de que el canal de control esté cifrado.

## Inventario de código

| Código | Protocolo | Control TLS | Validación de certificado | Canal de datos |
|---|---|---|---|---|
| `ftp_service.connect()` | FTPS explícito (`FTP_TLS`) | `auth()` antes de `login()` | `tls_context()`: CERT_REQUIRED, `check_hostname`, TLS ≥ 1.2 (explícito) | `prot_p()` después del login |
| `ftp_service.connect()` con `FTP_SECURITY=plain` | `FTP` | ninguno | — | claro | 
| `scripts/ftp_account_qa.py` (A-05, sin commit) | `FTP_TLS` | `auth()` + `login()` | `ssl.create_default_context()` | usa `ftp_service.connect()` para el resto |
| `scripts/check_ftps_tls.py` (A-35) | `FTP_TLS` | `auth()`; **sin login** | mismo contrato que `tls_context()` | no transfiere nada |
| `ftp_trash.py`, rutas de imágenes | reutilizan `ftp_service.connect()` | — | — | — |

Búsqueda en `backend/app` y `scripts`: no hay `CERT_NONE`, `_create_unverified_context`, `check_hostname = False`, `prot_c()` ni `ftp://` (una prueba lo vigila); ningún módulo salvo `ftp_service` instancia `ftplib.FTP`.

## Cambios en el cliente (A-35)

- `tls_context()` fija **de forma explícita** (no por los valores por defecto de la versión de Python): `verify_mode = CERT_REQUIRED`, `check_hostname = True`, `minimum_version = TLS 1.2` (bloquea TLS 1.0/1.1). Compatibilidad comprobada con el hosting real: el servidor negocia TLS 1.3.
- `FTP_SECURITY=plain` **dejó de ser una «salida de emergencia»**: solo se admite contra un FTP local/falso (`localhost`, `127.0.0.1`, `*.invalid`, `*.test`) **fuera de producción**; con un servidor real o en producción lanza un error **antes** de abrir cualquier conexión.
  Además, con `ENVIRONMENT=production`, `FTP_SECURITY` distinto de `tls` impide que la aplicación arranque (`environments.validate_settings`), en vez de fallar en la primera foto.
- Si falla cualquier paso (certificado vencido o no confiable, nombre que no coincide, handshake, `AUTH TLS`, login, `PROT P`) la conexión se **cierra y se aborta**: no hay reintento sin TLS, no se transfiere ni renombra ni borra nada. A-10 sigue ocultando al cliente host, certificado y trazas; A-24 sigue emitiendo `FTP_FAILURE`.
- `/health` no abre conexiones FTPS; `/images/ftp-test` no se recrea (A-19). Las comprobaciones se hacen fuera de la API.
- No se implementa certificate pinning (complica la rotación) ni infraestructura de OCSP/CRL: la revocación depende del soporte estándar de TLS, sin garantía adicional.

## Verificación real del hosting (solo lectura, sin login ni credenciales)

Con `scripts/check_ftps_tls.py` (2026-10-22):

| Host | Resultado |
|---|---|
| `svgs422.serverneubox.com.mx` (el de la aplicación) | `AUTH TLS` anunciado; certificado válido para el nombre y de confianza; **TLS 1.3**; emisor Let's Encrypt; vence **2026-12-11** (49 días) |
| `ftp.bi-grupogranauto.mx` (el alias de la fila) | **FALLA: el nombre no coincide con el certificado** |

Consecuencias: `FTP_HOST` debe seguir siendo `svgs422.serverneubox.com.mx`; usar el alias sería rechazado por la validación (no se desactiva). Emitir un certificado válido para el alias (o dejar de usarlo) es una tarea del hosting. La fecha de vencimiento
(49 días) debe renovarse automáticamente; conviene repetir la comprobación periódicamente (es de solo lectura).

### ¿El servidor permite FTP sin TLS?

- `AUTH TLS` anunciado demuestra que FTPS está **disponible**, no que el FTP plano esté deshabilitado.
- Sondeo seguro previo a la autenticación (`--probe-plain-policy`): conexión sin cifrar, `USER <usuario falso>` y **nunca** `PASS`. El servidor respondió **331 (acepta iniciar la autenticación sin TLS)**. Es un indicio fuerte de que **no exige TLS para autenticarse** (no se probó con una contraseña, para no exponerla).
- Estado: **FTP plano deshabilitado = NO (indicio) / no verificable sin acceso administrativo al hosting.** «Exigir TLS para autenticación y datos» (Pure-FTPd) debe confirmarlo y activarlo el administrador del hosting.
- No se cambió ninguna configuración del hosting.

## Dependencia con A-05

La cuenta FTP actual es la del hosting y la usan otros sitios/sistemas (A-05). Exigir TLS en todo el servidor podría romper consumidores desconocidos. Lo ideal es **cuenta FTPS exclusiva enjaulada (A-05) + TLS obligatorio (A-35)**: con esa cuenta se puede exigir TLS
solo para ella o validar a los demás consumidores antes del cambio global. Mientras tanto la credencial amplia podría usarse por FTP plano desde otro cliente aunque Catalog Manager no lo haga.

## Runbook de fallos

| Síntoma (categoría) | Qué hacer |
|---|---|
| certificado vencido | verificar la renovación en el hosting; ejecutar `check_ftps_tls.py --host <FTP_HOST>`; escalar al Owner/proveedor |
| nombre que no coincide | revisar que `FTP_HOST` sea `svgs422.serverneubox.com.mx` y no un alias o IP; escalar al hosting si el certificado cambió |
| fallo de handshake / `AUTH TLS` | comprobar disponibilidad y versión TLS del servidor; escalar |
| fallo de `PROT P` | el canal de datos no es cifrable; **no** continuar; escalar |

**Nunca**: desactivar la validación, bajar la versión de TLS, usar `FTP_SECURITY=plain` ni conectar por IP para «salir del paso». La aplicación seguirá devolviendo un error genérico y la alerta `FTP_FAILURE` (A-24) indicará el problema.

## Pruebas

`backend/tests/test_ftps_transport.py`: propiedades del contexto TLS; handshakes reales contra un servidor TLS local con certificados de prueba (válido, vencido, nombre incorrecto, no confiable; un contexto sin verificación aceptaría el nombre incorrecto, el nuestro no);
orden `connect → AUTH TLS → login → PROT P`; sin login ni transferencia ante fallos de handshake, certificado o `PROT P` y conexión cerrada; `plain` rechazado en producción o con servidor real; arranque de producción rechazado con `FTP_SECURITY=plain`; ausencia de configuraciones inseguras en el repositorio;
y el script de comprobación (sin login ni contraseña). La suite no usa red real.

## Límites

- A-35 queda **PARCIAL**: el servidor sigue aceptando el inicio de autenticación sin TLS (indicio), el certificado del alias `ftp.bi-grupogranauto.mx` no es válido y el cambio depende del hosting y de A-05.
- Cambios en GCP: ninguno. Fuera de alcance: A-05 (sin commit), A-34, A-36.
