# RepoTask Forge Walkthrough Demo Script

> **Recording Status:** `BLOCKED` — `DEMO/RepoTask_Forge_Walkthrough.mp4` has **not** been recorded because `com.docker.service` is Stopped and `.env` LLM credentials are not configured on this host.

## Planned Scenes (Once Live Stack Is Running)
1. **Login & Dashboard (`/login`, `/dashboard`):** Authenticated operator session, real job counts, and `/health/infrastructure`.
2. **Repository & Snapshot Explorer (`/repositories`, `/repositories/pallets/click/snapshots`):** Verify `pallets/click` `8.5.1` (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`).
3. **New Job & 18-Stage Command Center (`/jobs/new`, `/jobs/:jobId/command-center`):** Launch 5-task run and observe live SSE events.
4. **Candidates, Specs, Patches & Tests:** Inspect novelty evidence, `instruction.md`, reference patch diff, and `fail_to_pass` / `pass_to_pass`.
5. **Harbor Validation, Quality & Diversity:** Inspect NOP `0.0`, ORACLE `1.0`, mutation kill rates, and 5-task diversity matrix.
6. **Evidence Export (`/jobs/:jobId/evidence`):** Export `reviewer` ZIP bundle and verify `SHA256SUMS.json`.
