# TradersSolution API

Python backend for TradersSolution: FastAPI + SQLAlchemy 2.0 + MySQL 8, with Redis/Celery for background work.
Standalone repo, deployed separately from `traderssolution-frontend`. No Docker; everything runs directly on the machine.

**Status (Phase 1):** auth (register, login, refresh rotation, logout), user profile and preferences, health checks,
Alembic migrations, Celery skeleton. Market data, screener, charts and the rest come in later phases.

## Requirements

- Python 3.11+
- MySQL 8.0+ (InnoDB, utf8mb4)
- Redis (optional right now; needed for Celery and shared rate limiting)
- Git

## Setup

Windows (PowerShell):

```
python -m venv venv
venv\Scripts\activate
pip install -r requirements/dev.txt
copy .env.example .env
```

Linux/macOS:

```
python3 -m venv venv
source venv/bin/activate
pip install -r requirements/dev.txt
cp .env.example .env
```

Edit `.env` with your MySQL credentials and a real secret key:

```
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

| Variable | Purpose |
|---|---|
| `MYSQL_HOST/PORT/USER/PASSWORD/DATABASE` | Primary database. The database must already exist. |
| `MYSQL_TEST_DATABASE` | Separate database used by the tests (created automatically). Must differ from `MYSQL_DATABASE`. |
| `SECRET_KEY` | JWT signing key, 32+ characters. Never commit it. |
| `REDIS_URL` | Default `redis://localhost:6379/0` |
| `CORS_ORIGINS` | Comma-separated allowed frontend origins. Default `http://localhost:5173` |
| `APP_ENV` | `development` or `production` (production disables `/docs` and sets Secure cookies) |

Create the database once (as a MySQL admin):

```sql
CREATE DATABASE traderssolution CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
```

Prefer a dedicated MySQL user limited to this database over an admin account.

## Database migrations

```
alembic upgrade head          # apply
alembic current               # show version
alembic revision --autogenerate -m "describe change"   # new migration (always review it)
alembic downgrade -1          # roll back one step
```

## Run

```
python main.py
```

Same as `uvicorn app.main:app --reload`. Override with `HOST` and `PORT` env vars (defaults `127.0.0.1:8000`); auto-reload is off when `APP_ENV=production`.

- API: http://localhost:8000
- Interactive docs: http://localhost:8000/docs (disabled in production)
- Liveness: `GET /health` · Readiness: `GET /health/ready` (MySQL required, Redis reported)

Background worker (needs Redis):

```
celery -A app.workers.celery_app worker --loglevel=info
```

On Windows add `--pool=solo` to the worker command.

## Redis on Windows

Redis has no official Windows build. Use Memurai (Redis-compatible Windows service) or Redis inside WSL2.
On Linux: `sudo apt install redis-server`. Without Redis the API still runs; rate limiting uses per-process counters.

## API (v1)

| Method | Path | Notes |
|---|---|---|
| POST | `/api/v1/auth/register` | Creates the account and signs in |
| POST | `/api/v1/auth/login` | Rate limited: 10/min per IP |
| POST | `/api/v1/auth/refresh` | Uses the httpOnly cookie; rotates the token |
| POST | `/api/v1/auth/logout` | Revokes the session |
| GET/PATCH | `/api/v1/users/me` | Profile |
| GET/PUT | `/api/v1/users/me/preferences` | JSON preferences, 16 KB max |

Auth model: the access token (JWT, 15 min) is returned in the response body and kept in memory by the client.
The refresh token (14 days) lives in an httpOnly cookie scoped to `/api/v1/auth`, is stored only as a SHA-256 hash,
and is rotated on every use. Presenting an already-used refresh token revokes the whole session family.

## Tests

```
pytest
```

Tests run against a real MySQL database (`MYSQL_TEST_DATABASE`), never SQLite, so constraints and behaviour match production.
The suite is slow against a remote database because of Argon2 hashing and network latency.

## Layout

```
main.py              Launcher: `python main.py` runs uvicorn
app/
  main.py            App factory, CORS, routers
  core/              config, database, security (hashing, JWT), rate limiting, logging
  api/               deps.py (auth dependencies) and v1/ route handlers (thin)
  schemas/           Pydantic request/response models
  services/          Business logic and transaction boundaries
  repositories/      All database access
  models/            SQLAlchemy models
  workers/           Celery app
migrations/          Alembic
tests/
requirements/        base.txt (runtime), dev.txt (tests and lint)
```

Route handlers call services, services call repositories, and only repositories touch the session.
