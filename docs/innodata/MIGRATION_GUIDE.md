# Database Migration Guide — RepoTask Forge

## 1. Alembic Setup

- **Config:** [alembic.ini](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/alembic.ini)
- **Environment:** [env.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/alembic/env.py) (resolves database URL from `get_settings().get_database_url()`, or `-x db_url=...` / `sqlalchemy.url` for explicit overrides)
- **Initial Migration:** [0001_initial_repotask_schema.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/alembic/versions/0001_initial_repotask_schema.py)

### Common Commands (run from `backend/`)
```bash
# Upgrade target database to latest revision
alembic upgrade head

# Inspect current revision
alembic current

# Downgrade cleanly to empty base (destructive — dev/test only)
alembic downgrade base
```

---

## 2. Migrating Legacy AutoDev-Guardian SQLite Data

Existing AutoDev-Guardian deployments stored `users`, `pipelines`, `pipeline_logs`, and `research_sessions` in SQLite (`autodev_guardian.db`) without Alembic history, without `users.role`, and with 8-character pipeline IDs.

**Strategy (Non-Destructive):**
1. Never delete or mutate the source `autodev_guardian.db` file.
2. Run `alembic upgrade head` against the target PostgreSQL database (`DATABASE_URL=postgresql+psycopg://...`).
3. Run `migrate_legacy_sqlite_data(source_sqlite_url, target_session)` from [legacy_migration.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/core/legacy_migration.py):
   - Preserves existing `users` (validates/maps non-UUID IDs deterministically via UUIDv5 if needed, assigns `admin` to legacy username `admin` and `operator` to other existing users).
   - Copies `pipelines`, `pipeline_logs`, and `research_sessions` idempotently (skipping records whose primary key already exists).
   - Preserves `owner_id` relationships across migrated users and pipelines.

### Why Automatic Startup Migration Is Not Used
Automatic `create_all()` or implicit data deletion during startup risks silent schema drift or accidental data loss. Production deployments must run `alembic upgrade head` explicitly as part of release deployment, and run legacy data migration only on operator decision.
