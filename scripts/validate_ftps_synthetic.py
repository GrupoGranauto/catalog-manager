"""F17 / P5: validacion AISLADA del FTPS real con archivos sinteticos. SIN `--apply` solo muestra el plan: no conecta ni lee credenciales.

    python scripts/validate_ftps_synthetic.py --folder /public_html/Fotos/<carpeta-qa>/
    python scripts/validate_ftps_synthetic.py --folder /public_html/Fotos/<carpeta-qa>/ --apply

Condiciones: la carpeta ya existe, esta VACIA (se admite solo `_papelera`) y su nombre empieza por «qa». Solo se crean y se borran archivos con el prefijo de esta corrida
(uno por uno, por su nombre); nunca se borra una carpeta. Limites de P5: 60 conexiones, 30 archivos y 20 MB. El primer caso que falla detiene la prueba y pasa a la limpieza.
La salida no contiene host, usuario ni mensajes del servidor. Las credenciales salen del entorno del backend; ejecutarlo requiere autorizacion del Owner.
"""

import argparse
import getpass
import os
import sys
import uuid

MAX_CONNECTIONS = 60
MAX_FILES = 30
MAX_BYTES = 20 * 1024 * 1024
FILE_BYTES = 64 * 1024
PHOTOS_ROOT = "/public_html/Fotos/"

CASES = ("subir", "comprobar", "renombrar", "destino_existente", "leer", "reemplazar", "papelera", "limpieza")


def check_folder_argument(folder: str) -> str:
    """Solo una carpeta de primer nivel bajo Fotos cuyo nombre empiece por «qa»: nunca la de una organizacion real."""

    name = folder[len(PHOTOS_ROOT):].strip("/") if folder.startswith(PHOTOS_ROOT) else ""

    if not name.lower().startswith("qa") or "/" in name or ".." in name:
        raise SystemExit("--folder debe ser /public_html/Fotos/qa.../ (una sola carpeta sintetica)")

    return f"{PHOTOS_ROOT}{name}/"


def synthetic_image() -> bytes:
    return b"\xff\xd8\xff" + os.urandom(FILE_BYTES - 5) + b"\xff\xd9"


class Budget:
    def __init__(self, service):
        self.connections = 0
        self.files = 0
        self.bytes = 0
        original = service.connect

        def connect():
            self.connections += 1

            if self.connections > MAX_CONNECTIONS:
                raise RuntimeError("tope de conexiones")

            return original()

        service.connect = connect

    def upload(self, content: bytes) -> bytes:
        self.files += 1
        self.bytes += len(content)

        if self.files > MAX_FILES or self.bytes > MAX_BYTES:
            raise RuntimeError("tope de archivos o bytes")

        return content


def expect(condition: bool) -> None:
    if not condition:
        raise AssertionError


def ask_credentials(settings) -> None:
    """Pide el FTPS al ejecutarse: no se guarda, no se imprime y no se lee de argumentos. Solo TLS.

    Excepcion deliberada y SOLO de este script a la regla de entorno (development no admite un FTP real): se aplica despues de cargar
    la configuracion, sobre una carpeta `qa...` ya validada."""

    host = input("Servidor FTPS: ").strip()
    user = input("Usuario: ").strip()
    password = getpass.getpass("Contrasena (no se muestra): ")

    if not (host and user and password):
        raise SystemExit("Faltan datos: no se conecta")

    settings.ftp_host, settings.ftp_port, settings.ftp_user, settings.ftp_password, settings.ftp_security = host, 21, user, password, "tls"


def run(folder_path: str, ask: bool = False) -> int:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

    from app.services import ftp_trash
    from app.services.ftp_service import ftp_service

    if ask:
        from app.config import settings

        ask_credentials(settings)

    budget = Budget(ftp_service)
    folder = ftp_service.resolve_folder(folder_path)
    trash = ftp_trash.trash_folder(folder)

    try:
        present = ftp_service.list_directory(folder)
    except Exception as error:          # solo el tipo: el detalle puede llevar el servidor o el usuario
        print(f"FALLA al conectar o listar la carpeta ({type(error).__name__}); no se ejecuta ningun caso")
        return 1

    if [item for item in present if item != ftp_trash.TRASH_DIR]:
        print("La carpeta no esta vacia: no se ejecuta ningun caso")
        return 2

    run_id = uuid.uuid4().hex[:8]
    first, renamed, other = (f"qa-{run_id}-{suffix}.jpg" for suffix in ("a", "b", "c"))
    trashed = ftp_trash.trash_name(str(uuid.uuid4()), renamed)
    original, replacement = synthetic_image(), synthetic_image()
    results: dict[str, str] = {}

    def subir():
        ftp_service.upload_image(folder, first, budget.upload(original))

    def comprobar():
        expect(ftp_service.file_exists(folder, first))

    def renombrar():
        expect(ftp_service.rename_file(folder, first, renamed) is not False)
        expect(ftp_service.file_exists(folder, renamed) and not ftp_service.file_exists(folder, first))

    def destino_existente():
        ftp_service.upload_image(folder, other, budget.upload(replacement))

        try:
            ftp_service.rename_file(folder, other, renamed)
        except FileExistsError:
            expect(ftp_service.read_image(folder, renamed, FILE_BYTES) == original)
            return

        raise AssertionError

    def leer():
        expect(ftp_service.read_image(folder, renamed, FILE_BYTES) == original)

    def reemplazar():
        ftp_service.replace_image(folder, renamed, budget.upload(replacement))
        expect(ftp_service.read_image(folder, renamed, FILE_BYTES) == replacement)

    def papelera():
        expect(ftp_trash.trash_image(folder, renamed, trashed) == ftp_trash.MOVED)
        expect(ftp_trash.trash_image(folder, renamed, trashed) == ftp_trash.ALREADY_TRASHED)

    try:
        for case in (subir, comprobar, renombrar, destino_existente, leer, reemplazar, papelera):
            try:
                case()
            except Exception as error:
                results[case.__name__] = f"FALLA ({type(error).__name__})"
                break

            results[case.__name__] = "OK"
    finally:
        try:
            for name in (first, renamed, other):
                ftp_service.delete_image(folder, name)


            if ftp_trash.TRASH_DIR in ftp_service.list_directory(folder):          # sin papelera no hay nada que retirar de ella
                ftp_service.delete_image(trash, trashed)

            left = [item for item in ftp_service.list_directory(folder) if item != ftp_trash.TRASH_DIR]
            results["limpieza"] = "OK" if not left else f"FALLA ({len(left)} residuos)"
        except Exception as error:
            results["limpieza"] = f"FALLA ({type(error).__name__}); revisar archivos qa-{run_id}-*"

    for case in CASES:
        print(f"{case:18} {results.get(case, 'no ejecutado')}")

    print(f"corrida={run_id} conexiones={budget.connections} archivos={budget.files} bytes={budget.bytes}")

    return 0 if all(results.get(case) == "OK" for case in CASES) else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--folder", required=True)
    parser.add_argument("--apply", action="store_true", help="conecta y ejecuta (requiere autorizacion)")
    parser.add_argument("--ask-credentials", action="store_true", help="pide servidor, usuario y contrasena (solo TLS) en lugar de los configurados")
    args = parser.parse_args(argv)
    folder = check_folder_argument(args.folder)

    if not args.apply:
        print(f"PLAN (sin conexion): {', '.join(CASES)} en {folder}")
        print(f"limites: {MAX_CONNECTIONS} conexiones, {MAX_FILES} archivos, {MAX_BYTES} bytes")
        return 0

    return run(folder, args.ask_credentials)


if __name__ == "__main__":
    sys.exit(main())
