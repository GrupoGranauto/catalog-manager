"""A-35: comprobacion de SOLO LECTURA del transporte FTPS del hosting. NO hace login, NO usa ni lee credenciales, NO lista ni transfiere nada.

    python scripts/check_ftps_tls.py --host <FTP_HOST>                           # AUTH TLS + certificado + nombre + version de TLS
    python scripts/check_ftps_tls.py --host <FTP_HOST> --probe-plain-policy      # ademas: como responde el servidor a USER sin TLS

Que comprueba:
  1. FEAT antes de TLS: si el servidor anuncia AUTH TLS (FTPS explicito disponible).
  2. AUTH TLS con el MISMO contexto que usa la aplicacion (cadena de confianza del sistema, nombre y vigencia verificados, TLS >= 1.2):
     si el certificado no es valido para --host, esta vencido o no es de confianza, FALLA (no hay opcion para saltarse la verificacion).
  3. Metadatos no sensibles: version de TLS, vigencia, organizacion emisora.
  4. (opcional) la politica sin TLS: abre una conexion SIN cifrar, envia `USER <usuario falso>` y NUNCA envia contrasena; una respuesta que exija TLS
     indica que el servidor lo impone; un 331 indica que el servidor ACEPTA iniciar la autenticacion sin TLS. Esto no cambia nada en el servidor y no prueba
     nada con una credencial real.

Limites: que el servidor anuncie AUTH TLS demuestra que FTPS esta disponible, NO que el FTP plano este deshabilitado; solo el administrador del hosting puede
confirmar la configuracion («exigir TLS para autenticacion y datos»). No es un escaner de puertos: solo --host y --port.
"""

import argparse
import datetime
import ssl
import sys
from ftplib import FTP, FTP_TLS, error_perm, error_temp

TIMEOUT = 15


def tls_context():
    """Mismo contrato que app.services.ftp_service.tls_context (una prueba comprueba que coinciden)."""

    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True

    return context


def classify_failure(error):
    """Categoria segura del fallo (sin mensajes del servidor ni datos del certificado)."""

    if isinstance(error, ssl.SSLCertVerificationError):
        reason = (getattr(error, "verify_message", "") or str(error)).lower()
        if "expired" in reason:
            return "CERTIFICADO_VENCIDO"
        if "hostname" in reason or "ip address mismatch" in reason:
            return "NOMBRE_NO_COINCIDE"
        return "CERTIFICADO_NO_CONFIABLE"
    if isinstance(error, ssl.SSLError):
        return "HANDSHAKE_TLS"

    return "CONEXION"


def check_tls(host, port=21, context_factory=tls_context, ftp_class=FTP_TLS, now=None):
    """Devuelve un diccionario de resultados; lanza solo si la conexion falla. Nunca llama a login()."""

    result = {"auth_tls_advertised": None, "tls_version": None, "not_after": None, "days_left": None, "issuer_org": None}
    ftp = ftp_class(context=context_factory())

    try:
        ftp.connect(host, port, timeout=TIMEOUT)

        try:
            features = ftp.sendcmd("FEAT").upper()
            result["auth_tls_advertised"] = "AUTH TLS" in features or "AUTH SSL" in features
        except (error_perm, error_temp):
            result["auth_tls_advertised"] = None            # FEAT no disponible antes de TLS

        ftp.auth()                                           # handshake con verificacion de certificado y nombre

        result["tls_version"] = ftp.sock.version()
        certificate = ftp.sock.getpeercert() or {}
        not_after = certificate.get("notAfter")

        if not_after:
            expires = datetime.datetime.fromtimestamp(ssl.cert_time_to_seconds(not_after), datetime.timezone.utc)
            current = now or datetime.datetime.now(datetime.timezone.utc)
            result["not_after"] = expires.date().isoformat()
            result["days_left"] = (expires - current).days

        for group in certificate.get("issuer", ()):
            for key, value in group:
                if key == "organizationName":
                    result["issuer_org"] = value
    finally:
        try:
            ftp.close()
        except Exception:
            pass

    return result


def probe_plain_policy(host, port=21, ftp_class=FTP):
    """Respuesta del servidor a `USER <falso>` SIN TLS. Nunca se envia PASS ni una credencial real."""

    ftp = ftp_class()

    try:
        ftp.connect(host, port, timeout=TIMEOUT)

        try:
            reply = ftp.sendcmd("USER catalog-manager-tls-probe")
        except (error_perm, error_temp) as error:
            reply = str(error)

        code = reply[:3]
        text = reply.lower()

        if code == "331":
            return "ACEPTA_USER_SIN_TLS"
        if "tls" in text or "ssl" in text or "secure" in text or "encrypt" in text or code in ("421", "530", "534", "550"):
            return "EXIGE_TLS_O_RECHAZA"

        return "RESPUESTA_NO_CLASIFICADA"
    finally:
        try:
            ftp.close()
        except Exception:
            pass


def main(argv=None, check=check_tls, probe=probe_plain_policy, out=print):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", required=True, help="nombre DNS del servidor FTP (no una IP)")
    parser.add_argument("--port", type=int, default=21)
    parser.add_argument("--probe-plain-policy", action="store_true", help="enviar USER <falso> sin TLS para ver si el servidor lo impone")
    args = parser.parse_args(argv)

    if not args.host or args.host.replace(".", "").replace(":", "").isdigit():
        out("--host debe ser un nombre DNS (la verificacion de nombre no aplica a una IP).")
        return 2

    try:
        result = check(args.host, args.port)
    except Exception as error:
        out(f"TLS: FALLO ({classify_failure(error)}). No se hizo login ni se envio nada mas.")
        return 1

    out(f"AUTH TLS anunciado antes de TLS: {result['auth_tls_advertised']}")
    out("Certificado valido para el nombre y de confianza: True (la verificacion es obligatoria)")
    out(f"TLS negociado: {result['tls_version']} | vence: {result['not_after']} ({result['days_left']} dias) | emisor: {result['issuer_org']}")

    if args.probe_plain_policy:
        out(f"Politica sin TLS (USER falso, sin PASS): {probe(args.host, args.port)}")
        out("Nota: esto no prueba que el FTP plano este deshabilitado; solo el administrador del hosting puede confirmarlo.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
