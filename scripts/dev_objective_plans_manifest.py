"""CAT-OBJETIVOS: huella reproducible del candidato. Solo git local; no modifica el indice ni la copia de trabajo.

    python scripts/dev_objective_plans_manifest.py            # manifiesto y huella

Metodo: (1) indice temporal = HEAD (debe ser BASE) + `git add -A` con core.autocrlf=true, para que el contenido no dependa de los finales de linea locales;
(2) por cada ruta que difiere de BASE, ordenadas, una linea `<sha256 del contenido en el indice>  <A|M|D>  <ruta>`; (3) huella = SHA-256 de esas lineas unidas por "\n",
con "\n" final. Se excluye el expediente DEV, que es el que cita la huella.
"""

import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = "73c6e91"
EXCLUDED = tuple(f"docs/prototipos/cat-objetivos-expediente-dev{suffix}.md" for suffix in ("", "-ventana-1", "-ventana-2"))      # citan la huella
ROOT = Path(__file__).resolve().parents[1]


def git(*args, env=None) -> bytes:
    return subprocess.run(["git", "-c", "core.autocrlf=true", "-c", "core.quotepath=false", *args], cwd=ROOT, env=env, check=True, capture_output=True).stdout


def manifest() -> list[str]:
    if not git("rev-parse", "HEAD").decode().startswith(BASE):
        sys.exit(f"HEAD no es la base {BASE}.")

    with tempfile.TemporaryDirectory() as folder:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(folder) / "index")}
        git("read-tree", "HEAD", env=env)
        git("add", "-A", env=env)
        changed = git("diff", "--cached", "--name-status", "--no-renames", BASE, env=env).decode().splitlines()
        lines = []

        for status, path in sorted((line.split("\t", 1) for line in changed), key=lambda item: item[1]):
            if path in EXCLUDED:
                continue

            content = b"" if status == "D" else git("cat-file", "blob", f":{path}", env=env)
            lines.append(f"{hashlib.sha256(content).hexdigest()}  {status}  {path}")

        return lines


def fingerprint(lines: list[str]) -> str:
    return hashlib.sha256(("\n".join(lines) + "\n").encode("utf-8")).hexdigest()


if __name__ == "__main__":
    found = manifest()
    print("\n".join(found))
    print(f"\nbase {BASE} | rutas {len(found)} | huella sha256 {fingerprint(found)}")
