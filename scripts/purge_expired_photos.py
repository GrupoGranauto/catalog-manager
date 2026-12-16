"""Atajo local de `python -m app.maintenance.purge_photos` (la imagen de la API solo incluye `app/`: en el servidor se usa el modulo).

    python scripts/purge_expired_photos.py            # dry-run: solo cuenta
    python scripts/purge_expired_photos.py --apply    # borra del FTPS y limpia la referencia
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.maintenance.purge_photos import main, run  # noqa: E402,F401

if __name__ == "__main__":
    run()
