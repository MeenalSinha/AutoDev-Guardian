# Authentication and Authorization Architecture — RepoTask Forge

Implemented across [auth.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/core/auth.py), [auth_routes.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/api/auth_routes.py), [dependencies.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/api/dependencies.py), [bootstrap.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/core/bootstrap.py), and [manage.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/manage.py).

---

## 1. Authentication Flow

- **Password Hashing:** Argon2id (`argon2-cffi`, `time_cost=2`, `memory_cost=65536`, `parallelism=1`).
- **Password Policy:** Minimum length configured via `PASSWORD_MIN_LENGTH` (`>= 8`), max `128`, rejecting blank or low-entropy repetitive strings (`validate_password_strength()`).
- **JWT Signing & Verification:** HS256 (`python-jose`), signing secret sourced strictly from `Settings.get_jwt_secret()` (production fails startup if missing or weak). Token claims include `sub` (UUID), `username`, `role`, `type="access"`, `jti`, `iat`, `exp`.
- **Live User Verification:** `get_current_user()` validates the JWT and reloads the `User` row from the database on each request, verifying `is_active` and current `role` so deactivation or role changes take effect immediately.
- **Uniform Failure Responses:** `POST /api/auth/token` returns a uniform `401` `"Incorrect username or password"` regardless of whether the username or password failed.

---

## 2. Public Endpoints (Documented Exceptions)

All operational `/api/*` endpoints require authentication (`Depends(require_active_user)` or higher). The only unauthenticated endpoints are:
1. `GET /health`: minimal liveness payload (`status`, `service`, `version`; no DB/config details).
2. `GET /health/ready`: minimal DB readiness (`status`, `database`; no DSNs or stack traces).
3. `POST /api/auth/token`: OAuth2 password login.
4. `POST /api/auth/register`: controlled by `REGISTRATION_POLICY` (`open` -> creates non-privileged `viewer` account; `disabled` -> `403`; `admin_only` -> `403` unless called by authenticated `admin`).

`RegisterRequest` sets `extra="forbid"`, so attempts to pass `"role": "admin"` fail validation with `422`.

---

## 3. Administrative Bootstrap

Automatic default admin seeding (`AdminPass123!`) has been completely removed. Initial administrator creation requires explicit invocation:

```bash
python manage.py bootstrap-admin --username <name> --email <email>
```

- Prompts securely via `getpass` (or reads an explicit `--password-env` variable).
- Validates password policy and hashes with Argon2id before persistence.
- Refuses duplicate admin creation if an admin account already exists (`BootstrapError`).
- Records `admin.bootstrap` in `audit_logs` without ever logging plaintext credentials.
