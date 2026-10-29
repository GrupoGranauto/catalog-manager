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
- Despliegue: producción corre en **Railway** (frontend y backend; BigQuery, Firebase y el FTPS siguen fuera). Procedimiento de cada release (push, aprobación, `SUCCESS`, smoke, rollback): `docs/runbook-despliegue.md`; arquitectura y variables: `docs/despliegue-railway-completo.md`. Cloud Run es **legado** y nunca se usó.
