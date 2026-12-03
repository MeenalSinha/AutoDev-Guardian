import React from 'react';
import { NavLink } from 'react-router-dom';

const STATUS_BADGE_MAP = {
  completed: 'badge-success',
  passed: 'badge-success',
  accepted: 'badge-success',
  selected: 'badge-success',
  verified_novel: 'badge-success',
  healthy: 'badge-success',
  final: 'badge-success',
  live: 'badge-success',
  ready: 'badge-info',
  running: 'badge-info',
  queued: 'badge-info',
  pending: 'badge-neutral',
  skipped: 'badge-neutral',
  warning: 'badge-warning',
  degraded: 'badge-warning',
  needs_review: 'badge-warning',
  recovery_required: 'badge-warning',
  reconnecting: 'badge-warning',
  incomplete_diagnostic: 'badge-warning',
  failed: 'badge-danger',
  rejected: 'badge-danger',
  blocked: 'badge-danger',
  crashed: 'badge-danger',
  cancelled: 'badge-neutral',
  unhealthy: 'badge-danger',
};

export function StatusBadge({ status, label }) {
  const key = String(status || 'unknown').toLowerCase();
  const cls = STATUS_BADGE_MAP[key] || 'badge-neutral';
  return <span className={`badge ${cls}`}>{label || String(status || 'unknown').toUpperCase()}</span>;
}

export function LoadingState({ message = 'Loading data...' }) {
  return (
    <div className="card" role="status" aria-live="polite">
      <div style={{ color: 'var(--text-secondary)', fontSize: 13 }}>{message}</div>
    </div>
  );
}

export function ErrorAlert({ error, onRetry }) {
  if (!error) return null;
  const msg = typeof error === 'string' ? error : error.message || 'Request failed';
  return (
    <div className="alert alert-danger" role="alert" style={{ marginBottom: 16 }}>
      <span>{msg}</span>
      {onRetry && (
        <button type="button" className="btn btn-sm" onClick={onRetry}>
          Retry
        </button>
      )}
    </div>
  );
}

export function EmptyState({ title, description, action }) {
  return (
    <div className="card" style={{ textAlign: 'center', padding: '28px 20px' }}>
      <div style={{ fontWeight: 600, fontSize: 14, marginBottom: 6 }}>{title}</div>
      {description && (
        <div style={{ color: 'var(--text-muted)', fontSize: 13, marginBottom: action ? 14 : 0 }}>
          {description}
        </div>
      )}
      {action}
    </div>
  );
}

export function JobSubnav({ jobId }) {
  const links = [
    { to: `/jobs/${jobId}/command-center`, label: 'Command Center (18 Stages)' },
    { to: `/jobs/${jobId}/candidates`, label: 'Candidates & Novelty' },
    { to: `/jobs/${jobId}/specifications`, label: 'Specifications' },
    { to: `/jobs/${jobId}/artifacts`, label: 'Patches & Tests' },
    { to: `/jobs/${jobId}/validations`, label: 'Harbor Validation' },
    { to: `/jobs/${jobId}/quality`, label: 'Mutation & Quality' },
    { to: `/jobs/${jobId}/diversity`, label: 'Diversity' },
    { to: `/jobs/${jobId}/evidence`, label: 'Evidence Export' },
  ];
  return (
    <nav className="subnav" aria-label="Job sections">
      {links.map((item) => (
        <NavLink key={item.to} to={item.to} className={({ isActive }) => (isActive ? 'active' : '')}>
          {item.label}
        </NavLink>
      ))}
    </nav>
  );
}
