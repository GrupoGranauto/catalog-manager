"""Elimina las fotografias anteriores cuya ventana de restauracion (72 h) ya vencio. Pensado como tarea programada dentro del contenedor de la API.

    python -m app.maintenance.purge_photos            # dry-run: solo cuenta
    python -m app.maintenance.purge_photos --apply    # borra del FTPS y limpia la referencia

Usa la configuracion del propio servicio (FTPS y BigQuery); solo toca archivos de la carpeta privada referidos como «anterior» y vencidos. No imprime rutas,
usuarios ni credenciales.
"""

import sys


def main(argv: list[str] | None = None, service=None, out=print) -> dict:
    apply = "--apply" in (sys.argv if argv is None else argv)

    if service is None:
        from app.services.user_profile import user_profile_service

        service = user_profile_service

    result = service.purge_expired(apply)
    out(f"Fotografias anteriores vencidas: {result['vencidas']}; eliminadas: {result['eliminadas']}{'' if apply else ' (dry-run)'}")

    return result


def run() -> None:
    result = main()

    if "--apply" in sys.argv and result["eliminadas"] < result["vencidas"]:
        sys.exit(1)


if __name__ == "__main__":
    run()
