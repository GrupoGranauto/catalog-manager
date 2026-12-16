"""Comprueba las fotografias privadas en el FTPS con archivos sinteticos bajo `FotosPrivadas/_qa/`, y los borra al terminar.

    python -m app.maintenance.check_private_photos --fake                                    # en memoria, sin red
    python -m app.maintenance.check_private_photos --apply                                   # FTPS del servicio (contenedor de la API)
    python -m app.maintenance.check_private_photos --apply --host H --user U                 # operador: pide la contrasena en pantalla
    ... --public-url https://dominio                                                         # ademas: el archivo no se sirve por HTTPS
    python -m app.maintenance.check_private_photos --cleanup [--host H --user U]             # solo limpia restos de una ejecucion interrumpida

Sin `--fake`, `--apply` o `--cleanup` no hace nada. No lee fotografias reales ni imprime rutas, credenciales o contenido. La restauracion y el vencimiento a 72 h
viven en la metadata (se validan aparte, en DEV); aqui se comprueba el almacenamiento: subir, leer, reemplazar, borrar la anterior y borrar todo.
"""

import argparse
import getpass
import os
import sys
import urllib.error
import urllib.request
from ftplib import FTP_TLS, error_perm

QA_ORG, QA_USER = "_qa", "qa-check"
IMAGE_A = b"\x89PNG\r\n\x1a\n" + b"qa-a" * 16
IMAGE_B = b"\x89PNG\r\n\x1a\n" + b"qa-b" * 16


class MemoryFtp:
    """FTP en memoria para `--fake`: solo lo que usa PrivatePhotoStorage."""

    def __init__(self):
        self.files = {}

    def connect(self):
        return self

    def pwd(self):
        return "/home/qa"

    def mkd(self, path):
        return path

    def storbinary(self, command, stream):
        self.files[command.removeprefix("STOR ")] = stream.read()

    def retrbinary(self, command, collect):
        path = command.removeprefix("RETR ")

        if path not in self.files:
            raise error_perm("550 no existe")

        collect(self.files[path])

    def delete(self, path):
        if self.files.pop(path, None) is None:
            raise error_perm("550 no existe")

    def nlst(self, path):
        return [name for name in self.files if name.startswith(path + "/")]

    def quit(self):
        pass

    close = quit


class OperatorFtps:
    """FTPS explicito con certificado verificado, con la cuenta que indique el operador."""

    def __init__(self, host, user, password, port=21):
        self.host, self.user, self.password, self.port = host, user, password, port

    def connect(self):
        from app.services.ftp_service import tls_context

        ftp = FTP_TLS(context=tls_context())

        try:
            ftp.connect(host=self.host, port=self.port, timeout=20)
            ftp.auth()
            ftp.login(user=self.user, passwd=self.password)
            ftp.prot_p()
        except BaseException:
            ftp.close()
            raise

        return ftp


def served_status(url: str) -> int:
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "catalog-manager-qa"})

    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def run_check(storage, public_url: str | None = None, out=print, status=served_status) -> bool:
    from app.config import settings
    from app.services.private_photo_storage import new_reference

    previous, current = new_reference(QA_ORG, QA_USER), new_reference(QA_ORG, QA_USER)
    results = []

    def check(name, ok):
        results.append(bool(ok))
        out(f"{'PASS' if ok else 'FAIL'} {name}")

    try:
        storage.upload(previous, IMAGE_A)
        check("sube fuera de public_html y lee lo mismo", storage.read(previous) == IMAGE_A)
        storage.upload(current, IMAGE_B)
        check("reemplazo: actual y anterior conviven", storage.read(previous) == IMAGE_A and storage.read(current) == IMAGE_B)

        if public_url:
            url = f"{public_url.rstrip('/')}/{settings.ftp_private_photos_dir}/{current}"
            check("no se sirve por HTTPS", status(url) in (401, 403, 404))

        check("borra la anterior sin tocar la actual", storage.delete(previous) and storage.read(previous) is None and storage.read(current) == IMAGE_B)
    except Exception as error:
        check(f"sin errores de almacenamiento ({type(error).__name__})", False)
    finally:
        removed = []

        for reference in (previous, current):
            try:
                removed.append(storage.delete(reference) and storage.read(reference) is None)
            except Exception:
                removed.append(False)

        check("no quedan archivos de la prueba", all(removed))

    return all(results)


def cleanup(storage, out=print) -> int:
    def operation(ftp, root):
        folder = f"{root}/{QA_ORG}/Usuarios/{QA_USER}"

        try:
            names = ftp.nlst(folder)
        except error_perm:
            return 0

        for name in names:
            ftp.delete(name if "/" in name else f"{folder}/{name}")

        return len(names)

    removed = storage._session(operation)
    out(f"Restos de la prueba borrados: {removed}")

    return removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Comprueba las fotografias privadas en el FTPS con archivos sinteticos.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fake", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--cleanup", action="store_true")
    parser.add_argument("--host")
    parser.add_argument("--user")
    parser.add_argument("--public-url")
    options = parser.parse_args(sys.argv[1:] if argv is None else argv)

    if options.fake or options.host:
        # Fuera del servicio: configuracion local sin recursos reales para poder importar la aplicacion (el FTP real se indica aparte).
        for name, value in (("ENVIRONMENT", "development"), ("GOOGLE_CLOUD_PROJECT", "base-maestra-gn"), ("CATALOG_MANAGER_DATASET", "catalog_manager_dev"),
                            ("FTP_HOST", "ftp.test"), ("FTP_USER", "qa"), ("FTP_PASSWORD", "qa")):
            os.environ.setdefault(name, value)

    from app.services.private_photo_storage import PrivatePhotoStorage

    if options.fake:
        service = MemoryFtp()
    elif options.host:
        if not options.user:
            parser.error("--host requiere --user")

        service = OperatorFtps(options.host, options.user, getpass.getpass("Contrasena FTPS (no se muestra ni se guarda): "))
    else:
        service = None                                  # el FTPS configurado del propio servicio

    storage = PrivatePhotoStorage(service)

    if options.cleanup:
        cleanup(storage)
        return 0

    return 0 if run_check(storage, options.public_url) else 1


if __name__ == "__main__":
    sys.exit(main())
