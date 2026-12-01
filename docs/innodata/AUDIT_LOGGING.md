# Audit Logging Design — RepoTask Forge

Implemented in [audit.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/core/audit.py) and persisted in the `audit_logs` table (`AuditLog` model).

---

## 1. Recorded Security & Operational Events

- `auth.login.success` / `auth.login.failed`
- `auth.register.success` / `auth.register.rejected`
- `admin.bootstrap`
- `admin.role_changed`
- `admin.override_access`
- `rbac.denied` / `access.denied`
- `project.created`, `project.updated`, `project.deleted`
- `job.created`
- `artifact.created`, `artifact.accessed`, `artifact.deleted`
- `pipeline.started`, `pipeline.cancelled`, `pipeline.exported`, `research.triggered`

---

## 2. Durability, Immutability & Secret Redaction

- **Independent Transaction for Denials (`AuditService.record_isolated`):** Security denials (`rbac.denied`, `access.denied`, `auth.login.failed`, `auth.register.rejected`) commit in an independent DB session so `HTTPException` rollbacks on the main request transaction never erase forensic audit entries.
- **Automatic Redaction:** `AuditService.record()` passes `details` through `redact_mapping()` before saving, guaranteeing passwords, JWTs, API keys, cookies, Authorization headers, and DB credentials are scrubbed.
- **Correlation:** Captures `request_id` from `request_id_var`, `actor_user_id`, `ip_address`, `resource_type`, `resource_id`, `outcome`, and UTC `created_at`.
- **Append-Only Surface:** No update or delete endpoints exist for `audit_logs`; only authenticated admins can read recent audit entries via `GET /api/admin/audit-logs`.
