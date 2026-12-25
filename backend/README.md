# SheetX Backend

FastAPI backend for **SheetX** — handles manual JWT authentication, sheet CRUD, Excel uploads, formula evaluation, anomaly detection, and Gemini AI chat with function calling.

## Quick Start

```bash
pip install -r requirements.txt
cp .env.example .env   # Fill in Supabase, JWT_SECRET, and Gemini keys
uvicorn main:app --reload --host localhost --port 8000
```

## Database Setup

Run [`manual_auth_migration.sql`](manual_auth_migration.sql) in the Supabase SQL Editor (for fresh databases, run [`schema.sql`](schema.sql) first).

## Docker

```bash
docker build -t sheetx-backend .
docker run -p 8000:8000 --env-file .env sheetx-backend
```

See the root [README.md](../README.md) for full architecture, security details, and environment variable reference.
