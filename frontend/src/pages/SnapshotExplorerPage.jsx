import React, { useCallback, useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { repositoryService } from '../services/forgeApi';
import { EmptyState, ErrorAlert, LoadingState, StatusBadge } from '../components/common/StateViews';

export default function SnapshotExplorerPage() {
  const { owner, repo } = useParams();
  const { isOperator } = useAuth();
  const [snapshots, setSnapshots] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [gitRef, setGitRef] = useState('');
  const [acquiring, setAcquiring] = useState(false);

  const load = useCallback(async (signal) => {
    setLoading(true);
    setError(null);
    try {
      const res = await repositoryService.listSnapshots(owner, repo, { signal });
      setSnapshots(res?.snapshots || []);
    } catch (err) {
      if (err?.name !== 'AbortError') setError(err);
    } finally {
      setLoading(false);
    }
  }, [owner, repo]);

  useEffect(() => {
    const ctrl = new AbortController();
    load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  const handleAcquire = async (e) => {
    e.preventDefault();
    setAcquiring(true);
    setError(null);
    try {
      await repositoryService.acquire(owner, repo, gitRef.trim() ? { git_ref: gitRef.trim() } : {});
      setGitRef('');
      await load();
    } catch (err) {
      setError(err);
    } finally {
      setAcquiring(false);
    }
  };

  if (loading) return <LoadingState message={`Loading snapshots for ${owner}/${repo}...`} />;

  return (
    <div>
      <div className="card-header" style={{ marginBottom: 14 }}>
        <div>
          <h1 style={{ fontSize: 18, fontWeight: 700 }} className="mono">
            {owner}/{repo} — Snapshots
          </h1>
          <p style={{ fontSize: 13, color: 'var(--text-secondary)' }}>
            Immutable verified baseline commits and release tags.
          </p>
        </div>
        <Link to="/repositories" className="btn btn-sm">
          Back to Repositories
        </Link>
      </div>

      <ErrorAlert error={error} onRetry={() => load()} />

      {isOperator && (
        <form onSubmit={handleAcquire} className="card" style={{ marginBottom: 16, display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'end' }}>
          <div style={{ flex: '1 1 240px' }}>
            <label className="form-label" htmlFor="acquire-git-ref">
              Release Tag or Ref (optional)
            </label>
            <input
              id="acquire-git-ref"
              className="form-input"
              value={gitRef}
              onChange={(e) => setGitRef(e.target.value)}
              placeholder="e.g. 8.5.1"
            />
          </div>
          <button type="submit" className="btn btn-primary" disabled={acquiring}>
            {acquiring ? 'Acquiring...' : 'Acquire & Verify'}
          </button>
        </form>
      )}

      {snapshots.length === 0 ? (
        <EmptyState
          title="No verified snapshots yet"
          description="Acquire a verified release snapshot before starting a generation job."
        />
      ) : (
        <div className="card table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Git Ref</th>
                <th>Commit SHA (40-char)</th>
                <th>Package Version</th>
                <th>License</th>
                <th>Clean</th>
                <th>Created</th>
              </tr>
            </thead>
            <tbody>
              {snapshots.map((s) => (
                <tr key={s.id}>
                  <td className="mono">{s.git_ref}</td>
                  <td className="mono">{s.commit_sha}</td>
                  <td className="mono">{s.package_version || 'N/A'}</td>
                  <td className="mono">{s.license_spdx || 'N/A'}</td>
                  <td>
                    <StatusBadge status={s.is_clean ? 'passed' : 'failed'} label={s.is_clean ? 'CLEAN' : 'DIRTY'} />
                  </td>
                  <td style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                    {s.created_at ? new Date(s.created_at).toLocaleString() : 'N/A'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
