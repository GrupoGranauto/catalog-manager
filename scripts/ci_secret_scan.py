"""A-22: escaneo de secretos de los archivos versionados (solo biblioteca estandar; sin servicios externos).

Falla (codigo 1) si un archivo versionado:
  - es un archivo que nunca debe subirse (.env reales, llaves privadas, JSON de cuenta de servicio, ADC...);
  - contiene una llave privada, una llave de API, un token de acceso/refresco, un JWT, un token de GitHub/AWS/Slack
    o una contrasena / secreto asignado a un valor literal.

Los valores obviamente ficticios (example, invalid, test, fake, placeholder, dummy, changeme, xxx, ...) y las
referencias a variables (${{ ... }}, $VAR, os.environ) no se consideran secretos. No hay una lista de excepciones por
archivo: si algo es un falso positivo real, se corrige el patron aqui con su justificacion, nunca se omite el archivo
(salvo este escaner y su prueba, que contienen los patrones a proposito).

    python scripts/ci_secret_scan.py            # revisa `git ls-files` (lo que se versiona)
    python scripts/ci_secret_scan.py --all      # revisa tambien los archivos sin versionar (excepto .git, .venv, node_modules)
"""

import fnmatch
import os
import re
import subprocess
import sys

# Archivos que contienen los patrones a proposito.
SELF_EXCLUDED = {"scripts/ci_secret_scan.py", "backend/tests/test_ci_security.py"}

FORBIDDEN_NAMES = [
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "id_rsa", "id_rsa.*", "id_ed25519", "id_ed25519.*",
    "application_default_credentials.json", "*service-account*.json", "*service_account*.json", "*-sa-key*.json",
    "credenciales*.json", "*.tfstate", "*.tfstate.*",
]
ALLOWED_NAMES = {".env.example"}

SKIP_DIRS = {".git", ".venv", "node_modules", ".next", "__pycache__"}
BINARY_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2", ".pdf", ".zip", ".xlsx", ".lock")

FAKE_MARKERS = re.compile(
    r"example|invalid|placeholder|dummy|fake|changeme|change-me|sample|redacted|your[-_ ]|<[^>]+>|xxx|\*\*\*|"
    r"^test|test$|^ci-|\.\.\.|todo|^secret$|^password$|valor|usuario|contrasena|pendiente",
    re.IGNORECASE,
)
REFERENCE = re.compile(r"\$\{\{|\$\{?[A-Za-z_]|os\.environ|getenv|process\.env|settings\.|secrets\.|%\(|\{\{")

PATTERNS = [
    ("llave privada", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED |PGP )?PRIVATE KEY(?: BLOCK)?-----")),
    ("JSON de cuenta de servicio", re.compile(r'"type"\s*:\s*"service_account"')),
    ("llave de API de Google", re.compile(r"AIza[0-9A-Za-z_\-]{35}")),
    ("token de acceso de Google", re.compile(r"ya29\.[0-9A-Za-z_\-]{20,}")),
    ("token de refresco de Google", re.compile(r"\b1//[0-9A-Za-z_\-]{30,}")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
    ("token de GitHub", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{30,}")),
    ("credencial de AWS", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("token de Slack", re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}")),
    ("Bearer con token", re.compile(r"Bearer\s+(?!test|fake|garbage|token|placeholder|example|\$|\{|<|abc|aaa|xxx)[A-Za-z0-9_\-\.=]{30,}")),
]

# Asignaciones con valor LITERAL (nunca expresiones de codigo como `token = request.get()`):
#  - nombre = "valor"  /  nombre: 'valor'          (cadena entre comillas, 8+ caracteres sin espacios)
#  - NOMBRE_SECRETO=valor                         (estilo .env / shell: mayusculas, sin espacios alrededor del "=")
SECRET_NAME = r"[A-Za-z0-9_\-]*(?:password|passwd|pwd|secret|token|api[_\-]?key|private[_\-]?key|credential)[A-Za-z0-9_\-]*"
ASSIGNMENT = re.compile(
    rf"""(?ix)
    (?:\b(?P<qname>{SECRET_NAME})\s*[:=]\s*(?P<quote>["'])(?P<qvalue>[^"'\s]{{8,}})(?P=quote)
      |^\s*(?:export\s+)?(?P<ename>[A-Z][A-Z0-9_]*(?:PASSWORD|SECRET|TOKEN|API_KEY|PRIVATE_KEY|CREDENTIAL)[A-Z0-9_]*)=(?P<evalue>[^\s"'#]{{8,}}))
    """
)


def tracked_files(include_untracked: bool, root="."):
    """Archivos versionados (`git ls-files`); sin repositorio git (p. ej. un export) recorre el directorio."""

    if not os.path.isdir(os.path.join(root, ".git")):
        found = []

        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            found.extend(os.path.relpath(os.path.join(folder, f), root) for f in files)

        return found

    args = ["git", "-C", root, "ls-files", "-z"] + (["--others", "--exclude-standard", "--cached"] if include_untracked else [])
    out = subprocess.run(args, capture_output=True, check=True).stdout.decode("utf-8", "replace")

    return [p for p in out.split("\0") if p]


def forbidden_name(path: str):
    name = os.path.basename(path)

    if name in ALLOWED_NAMES:
        return None

    for pattern in FORBIDDEN_NAMES:
        if fnmatch.fnmatch(name, pattern):
            return f"archivo que no debe versionarse ({pattern})"

    return None


def looks_fake(value: str) -> bool:
    return bool(FAKE_MARKERS.search(value)) or bool(REFERENCE.search(value))


def scan_text(path: str, text: str):
    findings = []

    for number, line in enumerate(text.splitlines(), 1):
        for label, pattern in PATTERNS:
            if pattern.search(line):
                findings.append((path, number, label))

        for match in ASSIGNMENT.finditer(line):
            name = match.group("qname") or match.group("ename")
            value = match.group("qvalue") or match.group("evalue")

            if looks_fake(value):
                continue

            # solo valores con aspecto de secreto: no nombres de variable / constantes, rutas ni URLs
            if re.fullmatch(r"[A-Za-z_][A-Za-z_.\-]*", value) or value.startswith(("/", "http", "-")):
                continue

            findings.append((path, number, f"asignacion de {name} con valor literal"))

    return findings


def scan(paths, root="."):
    findings = []

    for path in paths:
        norm = path.replace("\\", "/")

        if norm in SELF_EXCLUDED or any(part in SKIP_DIRS for part in norm.split("/")):
            continue

        reason = forbidden_name(norm)

        if reason:
            findings.append((norm, 0, reason))
            continue

        if norm.lower().endswith(BINARY_SUFFIXES):
            continue

        full = os.path.join(root, path)

        try:
            with open(full, "rb") as handle:
                data = handle.read()
        except OSError:
            continue

        if b"\0" in data[:4096]:
            continue

        findings.extend(scan_text(norm, data.decode("utf-8", "replace")))

    return findings


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    findings = scan(tracked_files("--all" in argv))      # desde la raiz del repositorio

    for path, number, label in findings:
        where = f"{path}:{number}" if number else path
        print(f"SECRETO? {where}: {label}")      # nunca se imprime el valor

    if findings:
        print(f"\n{len(findings)} hallazgo(s). Quita el secreto del repositorio (y rotalo si era real).")
        return 1

    print("Escaneo de secretos: sin hallazgos.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
