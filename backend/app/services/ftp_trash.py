"""A-28: papelera de imagenes en el FTPS (mover, nunca borrar).

La imagen de un registro eliminado se MUEVE (rename dentro del mismo sistema de archivos) a
`/public_html/Fotos/<Organizacion>/_papelera/<cleanup_id><extension>`: recuperable, compatible con la jaula
`FTP_CHROOT=/public_html/Fotos` (A-05) y sin descargar ni volver a subir el archivo. No se borra nada de forma definitiva y
no hay purga automatica. Todo path sale de carpetas ya validadas (`OrgFolder`) y de nombres validados (`safe_filename`);
el nombre en la papelera es el UUID del cleanup (sin datos del cliente) mas la extension permitida.

Este modulo solo usa la API publica de `ftp_service` (`connect`, `remote_path`), por lo que no depende de como se resuelva la
jaula.
"""

import posixpath

from app.services.ftp_service import OrgFolder, UnsafeFtpFilename, safe_directory, safe_filename, ftp_service

TRASH_DIR = "_papelera"

MOVED = "MOVED"
ALREADY_TRASHED = "ALREADY_TRASHED"
MISSING = "MISSING"


def trash_folder(folder: OrgFolder) -> OrgFolder:
    """La papelera de la MISMA organizacion que `folder` (nunca otra): <raiz de la organizacion>/_papelera/."""

    path = safe_directory(f"{folder.root}{TRASH_DIR}/")

    return OrgFolder(root=folder.root, path=path)


def trash_name(cleanup_id: str, filename: str) -> str:
    """UUID del cleanup + extension permitida del archivo original (sin PII en el nombre)."""

    filename = safe_filename(filename)
    extension = posixpath.splitext(filename)[1].lower()

    if not extension:
        raise UnsafeFtpFilename("Nombre de archivo no permitido")

    return safe_filename(f"{str(cleanup_id).replace('-', '')}{extension}")


def _remote(service, path: str) -> str:
    remote_path = getattr(service, "remote_path", None)

    return remote_path(path) if remote_path else path


def trash_image(folder: OrgFolder, filename: str, destination: str, service=None) -> str:
    """Mueve `filename` de `folder` a la papelera con el nombre `destination`. Idempotente:
    - esta en su sitio  -> MOVED (rename; si ya existe ese destino en la papelera, error: nunca sobrescribe);
    - ya esta en la papelera con ese nombre y no esta en su sitio -> ALREADY_TRASHED;
    - no esta en ninguno -> MISSING (no se toca ningun otro archivo, tampoco uno con nombre parecido)."""

    service = service or ftp_service
    filename = safe_filename(filename)
    destination = safe_filename(destination)
    folder = service._folder(folder)
    trash = trash_folder(folder)

    ftp = service.connect()

    try:
        source_dir = _remote(service, folder.path)
        trash_dir = _remote(service, trash.path)

        ftp.cwd(source_dir)

        if filename in ftp.nlst():
            ftp.cwd(_remote(service, folder.root))

            if TRASH_DIR not in ftp.nlst():
                ftp.mkd(trash_dir.rstrip("/"))

            ftp.cwd(trash_dir)

            if destination in ftp.nlst():
                raise FileExistsError("El destino ya existe en la papelera")

            ftp.rename(f"{source_dir}{filename}", f"{trash_dir}{destination}")

            return MOVED

        ftp.cwd(_remote(service, folder.root))

        if TRASH_DIR in ftp.nlst():
            ftp.cwd(trash_dir)

            if destination in ftp.nlst():
                return ALREADY_TRASHED

        return MISSING

    finally:
        try:
            ftp.quit()
        except Exception:
            ftp.close()
