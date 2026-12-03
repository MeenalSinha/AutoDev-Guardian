# Phase 18 Architecture — RepoTask Forge Frontend

- **Entry & Routing:** `frontend/src/index.js` -> `frontend/src/app/App.jsx` (`BrowserRouter`, `AuthProvider`, `React.lazy()` + `Suspense` route-level code splitting).
- **Shell & Layout:** `frontend/src/app/AppShell.jsx` (collapsible responsive sidebar, role badge, sign-out, `ErrorBoundary`).
- **Pages Implemented:**
  - `LoginPage.jsx` (`/login`)
  - `DashboardPage.jsx` (`/dashboard`)
  - `RepositoriesPage.jsx` (`/repositories`)
  - `SnapshotExplorerPage.jsx` (`/repositories/:owner/:repo/snapshots`)
  - `JobsPage.jsx` (`/jobs`), `NewJobPage.jsx` (`/jobs/new`)
  - `CommandCenterPage.jsx` (`/jobs/:jobId/command-center`)
  - `CandidatesPage.jsx` (`/jobs/:jobId/candidates`)
  - `SpecificationViewerPage.jsx` (`/jobs/:jobId/specifications`)
  - `PatchTestViewerPage.jsx` (`/jobs/:jobId/artifacts`)
  - `HarborValidationPage.jsx` (`/jobs/:jobId/validations`)
  - `QualityReportPage.jsx` (`/jobs/:jobId/quality`)
  - `DiversityReportPage.jsx` (`/jobs/:jobId/diversity`)
  - `EvidenceBundlesPage.jsx` (`/jobs/:jobId/evidence`)
  - `NotFoundPage.jsx` (`*`)
- **Legacy Files Removed:** `App.js`, `index.css`, `components/Sidebar.js`, `hooks/usePolling.js`, `utils/api.js`, `utils/api.test.js`, and legacy SDLC `pages/*.js` (`Research.js`, `Deployment.js`, `GitLab.js`, `KnowledgeBase.js`, `Security.js`, `NewPipeline.js`, `Pipelines.js`, `Dashboard.js`, `CommandCenter.js`, `Login.js`).
