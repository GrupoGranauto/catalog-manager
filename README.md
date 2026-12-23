# Catalog Manager (Auto Insights by Grupo Gran Auto)

Administrador multiempresa de catálogos. Cada organización guarda sus catálogos
en su propio proyecto de BigQuery; las imágenes se guardan por FTP; el acceso es
con Google (Firebase Auth) y roles por organización (ADMIN, EDITOR, VIEWER) más
SUPER_ADMIN global.

- `backend/`: API FastAPI (Python).
- `frontend/`: aplicación Next.js 16 + React 19 + Tailwind 4.
- `docs/`: arquitectura, convenciones y roadmap.

## Requisitos
- Python 3.12+ y Node.js 20+.
- Credenciales de Google Cloud con acceso a BigQuery (`gcloud auth application-default login`).
- Un proyecto de Firebase con el proveedor de Google habilitado.

## Backend
```bash
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env   # y completa los valores
uvicorn app.main:app --reload
```
API en http://127.0.0.1:8000 (documentación en `/docs`).

## Frontend
```bash
cd frontend
npm install
copy .env.example .env.local   # y completa los valores de Firebase
npm run dev
```
App en http://localhost:3000.

## Verificación antes de subir cambios
El CI (`.github/workflows/ci.yml`) ejecuta estas comprobaciones y otras adicionales.

### Backend

Ejecuta las pruebas con la configuración de pruebas.

**Windows (CMD)**

```cmd
cd backend
set "ENVIRONMENT=test"
python -m unittest discover -s tests
```

**Linux, macOS o Git Bash**

```bash
cd backend
ENVIRONMENT=test python -m unittest discover -s tests
```

### Frontend
```bash
cd frontend
npx tsc --noEmit
npm run lint
npm run build
```

## Notas
- Nunca subas `.env` ni `.env.local`: contienen credenciales.
- `SUPER_ADMIN_EMAILS` (backend) define quién es SUPER_ADMIN; no se asigna desde la base de datos.
- Plan de trabajo pendiente: `docs/roadmap.md`.
- Despliegue: la producción corre actualmente en **Coolify**. **Railway ya no se utiliza y el proyecto fue eliminado**; sus referencias se conservan únicamente como historial del despliegue anterior. Cloud Run es **LEGACY** y nunca se utilizó en producción.
- Estado actual de producción y metadata verificada de Coolify: [`docs/coolify-produccion.md`](docs/coolify-produccion.md). La API y la WEB se construyen en Coolify con Dockerfile (`/backend` y `/frontend`). Siguen **NOT VERIFIED** el health real, el flag de auto-deploy, un rollback probado y la identidad de runtime. Todo push a `main` se trata como riesgo de despliegue a producción.
