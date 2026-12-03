import React, { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { repositoryService } from '../services/forgeApi';
import { EmptyState, ErrorAlert, LoadingState, StatusBadge } from '../components/common/StateViews';

export default function RepositoriesPage() {
  const { isOperator } = useAuth();
  const [repos, setRepos] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [acquiringSlug, setAcquiringSlug] = useState(null);
  const [actionMessage, setActionMessage] = useState('');

  const load = useCallback(async (signal) => {
    setLoading(true);
    setError(null);
    try {
      const data = await repositoryService.listApproved(signal);
      setRepos(data?.repositories || data || []);
    } catch (err) {
      if (err?.name !== 'AbortError') setError(err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const ctrl = new AbortController();
    load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  const handleAcquire = async (owner, name) => {
    const slug = `${owner}/${name}`;
    setAcquiringSlug(slug);
    setActionMessage('');
    setError(null);
    try {
      const res = await repositoryService.acquire(owner, name, {});
      setActionMessage(`Snapshot acquired for ${slug}: ${res.commit_sha}`);
    } catch (err) {
      setError(err);
    } finally {
      setAcquiringSlug(null);
    }
  };

  if (loading) return <LoadingState message="Loading approved repositories..." />;

  return (
    <div>
      <div className="card-header" style={{ marginBottom: 14 }}>
        <div>
          <h1 style={{ fontSize: 18, fontWeight: 700 }}>Approved Competition Repositories</h1>
          <p style={{ fontSize: 13, color: 'var(--text-secondary)' }}>
            Allowlisted target repositories enforced by backend identity verification.
          </p>
        </div>
      </div>

      <ErrorAlert error={error} onRetry={() => load()} />
      {actionMessage && (
        <div className="alert alert-success" role="status" style={{ marginBottom: 14 }}>
          <span>{actionMessage}</span>
        </div>
      )}

      {repos.length === 0 ? (
        <EmptyState title="No approved repositories returned" description="Check backend allowlist configuration." />
      ) : (
        <div className="grid-3">
          {repos.map((r) => {
            const slug = r.slug || `${r.owner}/${r.name}`;
            const [owner, name] = slug.split('/');
            return (
              <div className="card" key={slug}>
                <div className="card-header">
                  <div>
                    <div className="card-title mono">{slug}</div>
                    <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                      {r.language} · {r.package_identity || r.package_manager}
                    </div>
                  </div>
                  <StatusBadge
                    status={r.supported !== false ? 'accepted' : 'warning'}
                    label={r.supported !== false ? 'ALLOWLISTED' : 'LIMITED'}
                  />
                </div>
                <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginBottom: 12 }}>
                  <div>Test runner: <span className="mono">{r.test_framework || r.test_runner}</span></div>
                  <div>License: <span className="mono">{r.expected_license_spdx || r.license_spdx}</span></div>
                  {r.default_ref && <div>Default ref: <span className="mono">{r.default_ref}</span></div>}
                </div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <Link
                    to={`/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/snapshots`}
                    className="btn btn-sm"
                  >
                    Snapshots
                  </Link>
                  {isOperator && (
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      disabled={acquiringSlug === slug}
                      onClick={() => handleAcquire(owner, name)}
                    >
                      {acquiringSlug === slug ? 'Acquiring...' : 'Acquire Snapshot'}
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
