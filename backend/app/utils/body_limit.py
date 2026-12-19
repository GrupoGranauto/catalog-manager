"""Limite del tamano del CUERPO de ciertas peticiones, aplicado durante la recepcion.

Starlette/FastAPI reciben y analizan todo el multipart antes de llamar a la ruta,
asi que un limite dentro del handler llega tarde: el archivo ya se recibio entero.
Este middleware ASGI corta antes:

1. Si la cabecera Content-Length ya supera el limite -> 413 inmediato, sin leer nada.
2. Si no hay Content-Length, o miente (declara menos de lo que llega), se cuentan los
   bytes REALES conforme llegan y, al pasar el limite, se deja de leer el cuerpo y se
   responde 413. Content-Length es solo una optimizacion; nunca la unica defensa.

Se coloca por dentro de CORS para que la respuesta 413 lleve las cabeceras CORS y el
navegador pueda leerla.
"""

import json
import re

MSG_TOO_LARGE = "La imagen supera el límite de 5 MB"


class BodySizeLimitMiddleware:
    """rules: lista de (metodo, regex de ruta, limite en bytes). exclude: (metodo, regex de ruta) que esta instancia deja pasar sin limite (los cubre otra con su propio limite)."""

    def __init__(
        self,
        app,
        rules: list[tuple[str, str, int]],
        detail: str = MSG_TOO_LARGE,
        exclude: list[tuple[str, str]] = (),
    ):
        self.app = app
        self.rules = [(method.upper(), re.compile(path), limit) for method, path, limit in rules]
        self.exclude = [(method.upper(), re.compile(path)) for method, path in exclude]
        self.detail = detail

    def _limit_for(self, scope) -> int | None:
        for method, pattern in self.exclude:
            if scope["method"] == method and pattern.fullmatch(scope["path"]):
                return None

        for method, pattern, limit in self.rules:
            if scope["method"] == method and pattern.fullmatch(scope["path"]):
                return limit

        return None

    async def _reject(self, send) -> None:
        body = json.dumps({"detail": self.detail}, ensure_ascii=False).encode("utf-8")

        await send({
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),
            ],
        })
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        limit = self._limit_for(scope) if scope["type"] == "http" else None

        if limit is None:
            await self.app(scope, receive, send)
            return

        # 1) Rechazo temprano por Content-Length (sin leer el cuerpo).
        for name, value in scope["headers"]:
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = None

                if declared is not None and declared > limit:
                    await self._reject(send)
                    return

        # 2) Conteo de los bytes reales mientras llegan.
        state = {"received": 0, "exceeded": False}

        async def limited_receive():
            if state["exceeded"]:
                return {"type": "http.disconnect"}

            message = await receive()

            if message["type"] == "http.request":
                state["received"] += len(message.get("body", b""))

                if state["received"] > limit:
                    # Se deja de leer: lo que quede por llegar no se consume.
                    state["exceeded"] = True
                    return {"type": "http.disconnect"}

            return message

        async def guarded_send(message):
            if state["exceeded"]:
                return  # lo que la app conteste a un cuerpo cortado se descarta

            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except Exception:
            # Si el corte hizo fallar a la app (p. ej. cliente "desconectado"), es el 413.
            if not state["exceeded"]:
                raise

        if state["exceeded"]:
            await self._reject(send)
