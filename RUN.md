# Run Rules

## Basics
- Always run from the project root.
- Use the `app` package entrypoint.
- Configure LLM env values from the root `.env`. See `docs/env-provider-migration.md` for provider switch and rollback steps.

## Official Commands
```bash
uvicorn app.main:app --reload
```

```bash
python -m app.main
```

## Windows Git Bash
```bash
uvicorn app.main:app --reload --port 8000
```

## Deploy
- Production (`api.deepme.site`) and test (`api-test.deepme.site`) run on Oracle VMs. GitHub Actions deploys them (`deploy-prod.yml` on `main`, `deploy-test.yml` on `develop`), and the VM deploy script runs `alembic upgrade head` before restarting the app. See `deploy/oracle-prod/README.md` and `deploy/oracle-test/README.md`.

### Existing Production Database
- The current production database already contains the base tables and is missing only `emotioncard`.
- To onboard that database into Alembic safely, take a DB backup first.
- Stamp the database to the base revision, then upgrade to head:

```bash
alembic stamp 0001_base_schema
alembic upgrade head
```

### New Databases
- For a fresh database, do not stamp anything manually.
- Run only:

```bash
alembic upgrade head
```

### psql Notes
- `psql` does not accept SQLAlchemy URLs with the `postgresql+psycopg2://` prefix.
- Convert the scheme before connecting:
```bash
psql "${DATABASE_URL/postgresql+psycopg2/postgresql}"
```
