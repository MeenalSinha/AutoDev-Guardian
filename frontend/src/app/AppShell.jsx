import React, { useState } from 'react';
import { NavLink, Outlet, useNavigate } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { StatusBadge } from '../components/common/StateViews';

export class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="page-content">
          <div className="alert alert-danger" role="alert">
            <span>Unexpected UI error: {this.state.error?.message || 'Render failure'}</span>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => this.setState({ hasError: false, error: null })}
            >
              Recover
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

export default function AppShell() {
  const { user, logout, isOperator } = useAuth();
  const navigate = useNavigate();
  const [sidebarOpen, setSidebarOpen] = useState(false);

  const handleLogout = () => {
    logout();
    navigate('/login', { replace: true });
  };

  return (
    <div className="app-layout">
      <div
        className={`sidebar-backdrop${sidebarOpen ? ' open' : ''}`}
        onClick={() => setSidebarOpen(false)}
      />
      <aside className={`sidebar${sidebarOpen ? ' open' : ''}`} aria-label="Primary navigation">
        <div className="sidebar-header">
          <div className="sidebar-brand">RepoTask Forge</div>
          <div className="sidebar-sub">18-Stage Benchmark Factory</div>
        </div>
        <nav className="sidebar-nav" onClick={() => setSidebarOpen(false)}>
          <div className="nav-section-label">Overview</div>
          <NavLink to="/dashboard" className={({ isActive }) => `nav-link${isActive ? ' active' : ''}`}>
            Dashboard
          </NavLink>
          <NavLink to="/repositories" className={({ isActive }) => `nav-link${isActive ? ' active' : ''}`}>
            Repositories
          </NavLink>

          <div className="nav-section-label">Generation</div>
          <NavLink to="/jobs" className={({ isActive }) => `nav-link${isActive ? ' active' : ''}`}>
            Generation Jobs
          </NavLink>
          {isOperator && (
            <NavLink to="/jobs/new" className={({ isActive }) => `nav-link${isActive ? ' active' : ''}`}>
              New Generation Job
            </NavLink>
          )}
        </nav>
      </aside>

      <div className="main-area">
        <header className="topbar">
          <div className="topbar-left">
            <button
              type="button"
              className="btn btn-sm mobile-menu-btn"
              aria-label="Toggle navigation"
              onClick={() => setSidebarOpen((v) => !v)}
            >
              Menu
            </button>
            <div>
              <div className="topbar-title">RepoTask Forge</div>
              <div className="topbar-subtitle">Harbor 0.25.x Self-Validating Task Pipeline</div>
            </div>
          </div>
          <div className="topbar-right">
            <span className="mono">{user?.username}</span>
            <StatusBadge status="info" label={String(user?.role || 'viewer').toUpperCase()} />
            <button type="button" className="btn btn-sm" onClick={handleLogout}>
              Sign Out
            </button>
          </div>
        </header>

        <main className="page-content">
          <ErrorBoundary>
            <Outlet />
          </ErrorBoundary>
        </main>
      </div>
    </div>
  );
}
