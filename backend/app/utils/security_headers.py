"""A-14: cabeceras de seguridad en las respuestas de la API (JSON).

Middleware ASGI puro, el MAS EXTERNO de la aplicacion (se agrega el ultimo en main.py): asi las
cabeceras salen tambien en los 401/403/404/413/500, en el preflight CORS y en las respuestas que
generan otros middlewares. Una cabecera que la respuesta ya traiga no se duplica.

* `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`.
* `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'`: la API solo devuelve JSON
  (o descargas), nunca HTML ni recursos; si alguna respuesta se renderizara como documento, no
  podria cargar ni ejecutar nada. Se omite en /docs, /redoc y /openapi.json (solo existen fuera de
  produccion y necesitan scripts de Swagger).
* `Strict-Transport-Security` solo en produccion, sin includeSubDomains ni preload (dominio
  definitivo aun desconocido). Valor inicial corto: subirlo cuando el despliegue HTTPS este validado.

La CSP de los documentos HTML (con nonce) la pone el frontend: ver docs/headers-seguridad.md.
"""

HSTS_MAX_AGE_SECONDS = 604800

API_CSP = "default-src 'none'; frame-ancestors 'none'"

# Rutas de la documentacion interactiva de FastAPI (desactivada en produccion).
DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")

BASE_HEADERS = (
    ("x-content-type-options", "nosniff"),
    ("referrer-policy", "no-referrer"),
    ("x-frame-options", "DENY"),
)


def security_headers_for(path: str, production: bool) -> list[tuple[bytes, bytes]]:
    headers = list(BASE_HEADERS)

    if not path.startswith(DOCS_PATHS):
        headers.append(("content-security-policy", API_CSP))

    if production:
        headers.append(("strict-transport-security", f"max-age={HSTS_MAX_AGE_SECONDS}"))

    return [(name.encode(), value.encode()) for name, value in headers]


class SecurityHeadersMiddleware:
    def __init__(self, app, production: bool = False):
        self.app = app
        self.production = production

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        extra = security_headers_for(scope.get("path", ""), self.production)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                present = {name.lower() for name, _ in message.get("headers", [])}
                headers = list(message.get("headers", []))
                headers.extend((n, v) for n, v in extra if n not in present)
                message = {**message, "headers": headers}

            await send(message)

        await self.app(scope, receive, send_with_headers)
