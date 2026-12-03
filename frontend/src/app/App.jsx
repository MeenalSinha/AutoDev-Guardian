import React, { Suspense, lazy } from 'react';
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { AuthProvider, useAuth } from '../context/AuthContext';
import AppShell from './AppShell';
import { LoadingState } from '../components/common/StateViews';

const LoginPage = lazy(() => import('../pages/LoginPage'));
const DashboardPage = lazy(() => import('../pages/DashboardPage'));
const RepositoriesPage = lazy(() => import('../pages/RepositoriesPage'));
const SnapshotExplorerPage = lazy(() => import('../pages/SnapshotExplorerPage'));
const JobsPage = lazy(() => import('../pages/JobsPage'));
const NewJobPage = lazy(() => import('../pages/NewJobPage'));
const CommandCenterPage = lazy(() => import('../pages/CommandCenterPage'));
const CandidatesPage = lazy(() => import('../pages/CandidatesPage'));
const SpecificationViewerPage = lazy(() => import('../pages/SpecificationViewerPage'));
const PatchTestViewerPage = lazy(() => import('../pages/PatchTestViewerPage'));
const HarborValidationPage = lazy(() => import('../pages/HarborValidationPage'));
const QualityReportPage = lazy(() => import('../pages/QualityReportPage'));
const DiversityReportPage = lazy(() => import('../pages/DiversityReportPage'));
const EvidenceBundlesPage = lazy(() => import('../pages/EvidenceBundlesPage'));
const NotFoundPage = lazy(() => import('../pages/NotFoundPage'));

function ProtectedRoute({ children }) {
  const { isAuthenticated, authChecked } = useAuth();
  const location = useLocation();
  if (!authChecked) {
    return (
      <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <LoadingState message="Verifying session..." />
      </div>
    );
  }
  if (!isAuthenticated) {
    return <Navigate to="/login" state={{ from: location }} replace />;
  }
  return children;
}

function OperatorRoute({ children }) {
  const { isOperator } = useAuth();
  if (!isOperator) {
    return <Navigate to="/dashboard" replace />;
  }
  return children;
}

export function AppRoutes() {
  const { isAuthenticated, authChecked } = useAuth();
  return (
    <Suspense
      fallback={
        <div className="page-content">
          <LoadingState message="Loading view..." />
        </div>
      }
    >
      <Routes>
        <Route
          path="/login"
          element={
            authChecked && isAuthenticated ? <Navigate to="/dashboard" replace /> : <LoginPage />
          }
        />
        <Route
          path="/"
          element={
            <ProtectedRoute>
              <AppShell />
            </ProtectedRoute>
          }
        >
          <Route index element={<Navigate to="/dashboard" replace />} />
          <Route path="dashboard" element={<DashboardPage />} />
          <Route path="repositories" element={<RepositoriesPage />} />
          <Route path="repositories/:owner/:repo/snapshots" element={<SnapshotExplorerPage />} />
          <Route path="jobs" element={<JobsPage />} />
          <Route
            path="jobs/new"
            element={
              <OperatorRoute>
                <NewJobPage />
              </OperatorRoute>
            }
          />
          <Route path="jobs/:jobId" element={<Navigate to="command-center" replace />} />
          <Route path="jobs/:jobId/command-center" element={<CommandCenterPage />} />
          <Route path="jobs/:jobId/candidates" element={<CandidatesPage />} />
          <Route path="jobs/:jobId/specifications" element={<SpecificationViewerPage />} />
          <Route path="jobs/:jobId/artifacts" element={<PatchTestViewerPage />} />
          <Route path="jobs/:jobId/validations" element={<HarborValidationPage />} />
          <Route path="jobs/:jobId/quality" element={<QualityReportPage />} />
          <Route path="jobs/:jobId/diversity" element={<DiversityReportPage />} />
          <Route path="jobs/:jobId/evidence" element={<EvidenceBundlesPage />} />
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Routes>
    </Suspense>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </BrowserRouter>
  );
}
