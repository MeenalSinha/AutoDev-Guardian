import React, { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { jobService } from '../services/forgeApi';
import { EmptyState, ErrorAlert, LoadingState, StatusBadge } from '../components/common/StateViews';

export default function JobsPage() {
  const { isOperator } = useAuth();
  const [jobs, setJobs] = useState([]);
  const [total, setTotal] = useState(0);
  const [statusFilter, setStatusFilter] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const load = useCallback(async (signal) => {
    setLoading(true);
    setError(null);
    try {
      const res = await jobService.list({
        status: statusFilter || undefined,
        limit: 50,
        offset: 0,
        signal,
      });
      setJobs(res?.jobs || []);
      setTotal(res?.total ?? 0);
    } catch (err) {
      if (err?.name !== 'AbortError') setError(err);
    } finally {
      setLoading(false);
    }
  }, [statusFilter]);

  useEffect(() => {
    const ctrl = new AbortController();
    load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  if (loading) return <LoadingState message="Loading generation jobs..." />;

  return (
    <div>
      <div className="card-header" style={{ marginBottom: 14 }}>
        <div>
          <h1 style={{ fontSize: 18, fontWeight: 700 }}>Generation Jobs ({total})</h1>
          <p style={{ fontSize: 13, color: 'var(--text-secondary)' }}>
            Track 18-stage benchmark generation, validation, quality and evidence exports.
          </p>
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <select
            aria-label="Filter jobs by status"
            className="form-select"
            style={{ width: 160 }}
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">All statuses</option>
            <option value="queued">Queued</option>
            <option value="running">Running</option>
            <option value="completed">Completed</option>
            <option value="failed">Failed</option>
            <option value="cancelled">Cancelled</option>
          </select>
          {isOperator && (
            <Link to="/jobs/new" className="btn btn-primary">
              New Job
            </Link>
          )}
        </div>
      </div>

      <ErrorAlert error={error} onRetry={() => load()} />

      {jobs.length === 0 ? (
        <EmptyState
          title="No matching generation jobs"
          description="Adjust the status filter or create a new generation job."
        />
      ) : (
        <div className="card table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Job ID</th>
                <th>Status</th>
                <th>Snapshot ID</th>
                <th>LLM Cost (USD)</th>
                <th>Created</th>
                <th>Views</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => (
                <tr key={job.id}>
                  <td className="mono">{job.id}</td>
                  <td>
                    <StatusBadge status={job.status} />
                  </td>
                  <td className="mono">{job.snapshot_id ? String(job.snapshot_id).slice(0, 12) : 'Pending'}</td>
                  <td className="mono">${Number(job.llm_cost_usd || 0).toFixed(4)}</td>
                  <td style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                    {job.created_at ? new Date(job.created_at).toLocaleString() : 'N/A'}
                  </td>
                  <td style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    <Link to={`/jobs/${job.id}/command-center`} className="btn btn-sm btn-primary">
                      Command Center
                    </Link>
                    <Link to={`/jobs/${job.id}/validations`} className="btn btn-sm">
                      Validations
                    </Link>
                    <Link to={`/jobs/${job.id}/evidence`} className="btn btn-sm">
                      Evidence
                    </Link>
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
