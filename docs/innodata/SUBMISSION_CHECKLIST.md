# Competition Submission Checklist

| Component | Status | Notes |
|---|---|---|
| 1. Runnable Source Code | **READY** | Committed on `repotask-forge-phases-18-19`; `.env.example`, `docker-compose.yml`, `frontend/Dockerfile`, `nginx.conf` verified |
| 2. Five Sample Harbor Tasks (`pallets/click`) | **BLOCKED** | Requires live `com.docker.service` + configured `.env` LLM provider keys to execute full 18-stage run |
| 3. Validation Evidence (NOP/ORACLE/Mutation/Diversity) | **BLOCKED** | Live Docker/Harbor execution blocked (`com.docker.service` Stopped); unit/non-Docker suites pass |
| 4. Technical Explanation & Model/Tool Disclosure | **READY** | `TECHNICAL_EXPLANATION.md`, `MODEL_AND_TOOL_DISCLOSURE.md` |
| 5. Walkthrough Demo Video (`DEMO/RepoTask_Forge_Walkthrough.mp4`) | **BLOCKED** | `DEMO/DEMO_SCRIPT.md` prepared; video recording requires live Docker Compose stack |
