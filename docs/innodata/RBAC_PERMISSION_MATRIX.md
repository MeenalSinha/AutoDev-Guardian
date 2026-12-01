# RBAC Permission Matrix — RepoTask Forge

Validated roles persisted on `users.role` (`CheckConstraint`: `'admin'`, `'operator'`, `'viewer'`):

| Operation | Admin | Operator | Viewer | Enforcement |
|---|---|---|---|---|
| View public health (`/health`, `/health/ready`) | Yes | Yes | Yes | Public |
| View own profile (`/api/auth/me`) | Yes | Yes | Yes | `require_active_user` |
| View allowlisted repositories (`/api/repositories`) | Yes | Yes | Yes | `require_active_user` |
| Create own projects (`POST /api/projects`) | Yes | Yes | **No (403)** | `require_operator` |
| View own projects (`GET /api/projects`, `/api/projects/{id}`) | All (audited override) | Own only | Own only | `require_active_user` + `authorize_project` |
| Modify/delete own projects (`PATCH`/`DELETE /api/projects/{id}`) | All (audited override) | Own only | **No (403)** | `require_operator` + `authorize_project` |
| Start generation jobs (`POST /api/projects/{id}/jobs`) | Yes (audited if cross-user) | Own projects | **No (403)** | `require_operator` + `authorize_project` |
| Inspect jobs & nested tasks (`GET /api/jobs/{id}`, `/tasks/{tid}`) | All (audited override) | Own only | Own only | `require_active_user` + `authorize_job` / `authorize_harbor_task` |
| Upload/delete project artifacts (`POST`/`DELETE /artifacts`) | All (audited override) | Own only | **No (403)** | `require_operator` + `authorize_project` / `authorize_artifact` |
| Download verified artifacts (`GET /api/artifacts/{id}`) | All (audited override) | Own only | Own only | `require_active_user` + `authorize_artifact` |
| Start/cancel pipelines & trigger research | All (audited override) | Own only | **No (403)** | `require_operator` + `authorize_pipeline` |
| View/export pipelines, logs, SSE stream, stats, metrics | All (audited override) | Own only | Own only | `require_active_user` + `authorize_pipeline` |
| List users, change roles, inspect audit logs (`/api/admin/*`) | **Yes** | **No (403)** | **No (403)** | `require_admin` |
| Access another user's private resources | Audited `admin.override_access` | **No (404)** | **No (404)** | `_check_ownership` |
