# Ride Sharing Service (Django + Postgres)

Full-stack ride-sharing web app built with **Django** and **PostgreSQL**, supporting three roles:

- **Owner**: create/edit/cancel rides
- **Sharer**: join sharable rides
- **Driver**: search/claim/complete rides

The backend also supports **email notifications** (console by default; SMTP or Gmail API optional).

## Tech Stack

- Backend: Django + Python
- Database: PostgreSQL
- Reverse proxy: nginx (Docker)

## Quickstart (Docker)

Prereqs: Docker + Docker Compose.

1) Create an environment file:

```bash
cp .env.example .env
```

2) Start everything:

```bash
docker compose up --build
```

3) Open the app:

- http://localhost:8000

Notes:

- First boot runs migrations via the `web-init` service.
- If email settings are not provided, emails are printed to server logs (console backend).

## API Docs

- See [api.md](api.md) for endpoint documentation and request/response formats.

## Repo Layout

- [web-app/](web-app): Django project
- [nginx/](nginx): nginx config for local Docker setup
- [dist/](dist): static frontend assets served by nginx

## Security / Secrets

- This repo is set up to **ignore** `.env` via `.gitignore`.
- If you ever committed secrets (e.g., Gmail OAuth refresh tokens), **rotate/revoke them** before pushing to GitHub.

## Development Notes

- Known issues / improvement ideas captured in [danger_log.txt](danger_log.txt).
