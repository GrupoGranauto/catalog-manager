FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ENVIRONMENT=production \
    PORT=8080

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# A-07: las imagenes se recodifican con Pillow; la imagen no se construye si le falta
# el codec WEBP (los .webp dejarian de poder subirse).
RUN python -c "from PIL import features; assert features.check('webp'), 'Pillow sin soporte WEBP'"

COPY app ./app

# Sin privilegios de root dentro del contenedor.
RUN useradd --create-home appuser
USER appuser

# PERF-5: la imagen no trae curl ni wget, que es lo que usa el healthcheck HTTP de Coolify; Coolify detecta este y lo usa.
# 127.0.0.1 y no localhost: en algunas imagenes localhost resuelve primero a IPv6 y uvicorn escucha solo en IPv4.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT', '8080'), timeout=3)"]

# Cloud Run inyecta PORT. Los secretos (FTP_*) y CORS_ORIGINS llegan como
# variables de entorno del servicio; no se copian .env a la imagen.
# A-15: --no-proxy-headers evita que uvicorn reescriba la IP del cliente con X-Forwarded-For; el
# limitador de frecuencia la lee por su cuenta (RATE_LIMIT_TRUSTED_PROXY_HOPS) y no es falsificable.
# Un solo proceso por instancia (sin --workers): los contadores del limitador son por proceso.
# --no-server-header: no anunciar "Server: uvicorn".
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --no-proxy-headers --no-server-header"]
