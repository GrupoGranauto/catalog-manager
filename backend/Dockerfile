FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ENVIRONMENT=production \
    PORT=8080

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

# Sin privilegios de root dentro del contenedor.
RUN useradd --create-home appuser
USER appuser

# Cloud Run inyecta PORT. Los secretos (FTP_*) y CORS_ORIGINS llegan como
# variables de entorno del servicio; no se copian .env a la imagen.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
