# SheetX

**SheetX** is an AI-powered spreadsheet workspace that lets you upload, edit, clean, visualize, and analyze tabular data using natural language — backed by **FastAPI**, **React**, **Google Gemini**, and **Supabase (PostgreSQL)**.

Anyone can jump right in with the open **Public Demo** workspace (no sign-up required, editable, protected from deletion), or create an account to store **private spreadsheets** behind JWT authentication and Row Level Security (RLS).

---

## Features

- **Interactive Spreadsheet Editor** — Edit cells inline, add/delete/rename rows and columns, resize columns, highlight multi-row selections, and export to CSV, Excel (`.xlsx`), or PDF.
- **Natural Language AI Copilot** — Chat with your sheets using Gemini function calling to update cells, insert/delete rows, rename columns, calculate formulas, and answer questions.
  - Supports **selection-scoped prompts** automatically: highlight rows and ask *"what's the average?"* or *"summarize this"* without typing *"based on the selection"*.
  - Built-in slash commands: `/edit`, `/add`, `/delete`, `/anomaly_detect`, `/rename`, `/clear`, `/cleanse`, `/visualize`, `/formula`.
- **Interactive Charts** — Generate Bar, Line, Area, and Pie charts directly inside chat and download them as PNGs.
- **Automated Anomaly Detection** — AI infers column validation rules from sample rows and scans the entire sheet programmatically, highlighting warnings and critical errors in the grid.
- **Safe Formula Engine** — AST-based formula evaluator supporting arithmetic and financial functions (`PMT`, `NPV`, `IRR`, `SUM`, `AVG`, `IF`, `min`, `max`, `abs`, `round`) without `eval()`.
- **Public Demo + Private JWT Accounts**
  - **Guest Mode:** Opens directly to shared demo sheets (`is_public = true`). Visitors can view, edit, and chat, but cannot delete demo sheets.
  - **Private Mode:** Sign up / sign in to store personal sheets isolated from other users (`is_public = false`, owned by `owner_id`).
- **Modular Heavy PDF Worker (`hf_worker/`)** — Docling + EasyOCR extraction lives in a separate service directory so the main backend stays lightweight and free-tier friendly. *(Currently disabled with `501` in the main API until connected to a remote worker.)*

---

## Architecture

```mermaid
flowchart LR
    U[Browser / React + Vite] -->|HTTPS + Bearer JWT + HttpOnly Cookie| B[FastAPI Backend]
    B -->|service_role key| DB[(Supabase PostgreSQL + RLS)]
    B -->|Function Calling| G[Google Gemini API]
    B -.->|Optional heavy PDF jobs| W[hf_worker: Docling + EasyOCR]
```

| Directory | Purpose | Stack |
| --- | --- | --- |
| [`frontend/`](frontend/) | Web UI, spreadsheet grid, AI chat, charts, auth modal | React 19, Vite 6, Nginx |
| [`backend/`](backend/) | REST API, manual JWT auth, Gemini chat, Excel upload, formulas, anomalies | FastAPI, Python 3.11, pandas, PyJWT, supabase-py |
| [`hf_worker/`](hf_worker/) | Optional standalone worker for heavy PDF/OCR table extraction | Docling, EasyOCR, FastAPI |

---

## Security Highlights

- **Self-Hosted JWT Authentication** — No third-party email rate limits.
  - Passwords hashed with memory-hard `scrypt` (per-user random salt) and verified via constant-time `hmac.compare_digest` (with dummy verification for unknown emails to prevent timing enumeration).
  - Short-lived `HS256` access tokens (30 min) kept strictly **in JavaScript memory** (never `localStorage`), validated for pinned algorithm, issuer, audience, expiry, and `type="access"`.
  - Opaque 256-bit refresh tokens stored **only as SHA-256 hashes** in `public.refresh_tokens`, delivered in an `HttpOnly` cookie scoped strictly to `/api/auth`, rotated on every refresh, and revoked immediately on logout.
- **Database Lockdown** — Row Level Security (RLS) is enabled with **no public `anon` policies** on `users`, `refresh_tokens`, `sheets_metadata`, and `sheet_rows`, and row-shifting RPCs are revoked from `anon`/`authenticated` so all access must pass through FastAPI authorization.
- **API Hardening**
  - Authorization & UUID checks (`assert_sheet_access`) on every sheet and chat endpoint before touching rows or Gemini.
  - Public demo sheets cannot be deleted via the API (`403`).
  - Upload deduplication prevents silent cross-user overwrites; 10 MB Excel upload cap, 5 MB decoded image cap, and filename sanitization.
  - Explicit CORS allowlist with `allow_credentials=True` and security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`).
  - Sliding-window rate limiting (stricter for anonymous IPs), safe generic client error messages, and AST complexity/exponent caps in the formula engine.

---

## Local Setup

### 1. Database Setup (Supabase)
Create a Supabase project, then open **SQL Editor** and run:
- [`backend/manual_auth_migration.sql`](backend/manual_auth_migration.sql) (on an existing database), or
- [`backend/schema.sql`](backend/schema.sql) followed by [`backend/manual_auth_migration.sql`](backend/manual_auth_migration.sql) (on a fresh database).

### 2. Backend Setup
```bash
cd backend
python -m venv venv
# Windows PowerShell: .\venv\Scripts\activate
# macOS / Linux:      source venv/bin/activate
pip install -r requirements.txt
```

Copy [`backend/.env.example`](backend/.env.example) to `backend/.env` and fill in your values:
```bash
# Generate a strong JWT_SECRET
python -c "import secrets; print(secrets.token_hex(32))"
```

Run the backend:
```bash
uvicorn main:app --reload --host localhost --port 8000
```

### 3. Frontend Setup
```bash
cd frontend
npm install
cp .env.example .env
npm run dev
```

Open **`http://localhost:5173`** (use `localhost` so the `HttpOnly` refresh cookie matches `localhost:8000`).

---

## Environment Variables

### Backend (`backend/.env`)
| Variable | Required | Description |
| --- | --- | --- |
| `SUPABASE_URL` | Yes | Your Supabase project URL |
| `SUPABASE_SERVICE_ROLE_KEY` | Yes | Server-side Supabase secret key (never expose to frontend) |
| `SUPABASE_KEY` | Optional | Supabase anon key (fallback warning if service role key is missing) |
| `JWT_SECRET` | Yes | Random secret (min 32 chars) used to sign access JWTs |
| `GEMINI_API_KEY` | Yes | Google Gemini API key (comma-separated keys also supported by `key_manager.py`) |
| `GEMINI_MODEL` | Yes | Exact Gemini model name (e.g. `gemini-2.5-flash`) |
| `ENV` | Prod | Set to `production` to enforce HTTPS-only cookies |
| `ALLOWED_ORIGINS` | Prod | Comma-separated frontend origins (e.g. `https://sheetx.vercel.app`) |
| `COOKIE_SAMESITE` | Prod | Use `none` (with `COOKIE_SECURE=true`) when frontend & backend are on different domains |
| `HF_WORKER_URL` | Optional | URL of separate `hf_worker` service for heavy PDF extraction |
| `HF_TOKEN` | Optional | Token for authenticating requests to `hf_worker` |

### Frontend (`frontend/.env`)
| Variable | Required | Description |
| --- | --- | --- |
| `VITE_API_BASE_URL` | Yes (Prod) | Backend API base URL ending in `/api` (e.g. `https://your-api.onrender.com/api`) |

---

## Docker (Separate Frontend & Backend Images)

`backend` and `frontend` build as two independent, lightweight Docker images (heavy OCR/Docling dependencies stay isolated in `hf_worker/`).

### Build Backend Image
```bash
docker build -t sheetx-backend ./backend
docker run -p 8000:8000 --env-file ./backend/.env sheetx-backend
```

### Build Frontend Image
```bash
docker build -t sheetx-frontend \
  --build-arg VITE_API_BASE_URL=http://localhost:8000/api \
  ./frontend
docker run -p 8080:80 sheetx-frontend
```

> **Note:** On production deployments, pass your live backend URL as `--build-arg VITE_API_BASE_URL=https://your-backend-domain/api` when building the frontend image, and never bake `.env` / `.ENV` files into Docker images (already excluded via `.dockerignore`).

---

## Optional: Separate PDF Extraction Worker (`hf_worker/`)

Docling + EasyOCR require PyTorch and **~2–4 GB RAM**, so they are intentionally kept out of `backend/requirements.txt`.  
To enable high-accuracy PDF conversion, deploy [`hf_worker/`](hf_worker/) independently to a platform with more RAM (such as **Hugging Face Spaces Free CPU** — 16 GB RAM, port `7860`), then set `HF_WORKER_URL` and `HF_TOKEN` on your backend and wire the route in [`backend/api/routes.py`](backend/api/routes.py).

---

## License

Add your preferred license (e.g. MIT) before redistributing.
