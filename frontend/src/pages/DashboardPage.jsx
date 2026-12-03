import React, { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { healthService, jobService, repositoryService } from '../services/forgeApi';
import { EmptyState, ErrorAlert, LoadingState, StatusBadge } from '../components/common/StateViews';

export default function DashboardPage() {
  const { isOperator } = useAuth();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [jobsData, setJobsData] = useState({ total: 0, jobs: [] });
  const [repos, setRepos] = useState([]);
  const [health, setHealth] = useState(null);

  const load = useCallback(async (signal) => {
    setLoading(true);
    setError(null);
    try {
      const [jobsRes, repoRes, healthRes] = await Promise.all([
        jobService.list({ limit: 50, offset: 0, signal }),
        repositoryService.listApproved(signal),
        isOperator
          ? healthService.infrastructure(signal).catch(() => healthService.ready(signal))
          : healthService.ready(signal),
      ]);
      setJobsData(jobsRes || { total: 0, jobs: [] });
      setRepos(repoRes?.repositories || repoRes || []);
      setHealth(healthRes);
    } catch (err) {
      if (err?.name !== 'AbortError') setError(err);
    } finally {
      setLoading(false);
    }
  }, [isOperator]);

  useEffect(() => {
    const ctrl = new AbortController();
    load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  if (loading) return <LoadingState message="Loading RepoTask Forge overview..." />;

  const jobs = jobsData.jobs || [];
  const runningCount = jobs.filter((j) => ['running', 'queued'].includes(j.status)).length;
  const completedCount = jobs.filter((j) => j.status === 'completed').length;
  const failedCount = jobs.filter((j) => j.status === 'failed').length;

  return (
    <div>
      <ErrorAlert error={error} onRetry={() => load()} />

      <div className="grid-4" style={{ marginBottom: 18 }}>
        <div className="metric-card">
          <div className="metric-label">Total Generation Jobs</div>
          <div className="metric-value">{jobsData.total ?? jobs.length}</div>
          <div className="metric-sub">Persisted in backend</div>
        </div>
        <div className="metric-card">
          <div className="metric-label">Active / Running</div>
          <div className="metric-value">{runningCount}</div>
          <div className="metric-sub">Queued or executing</div>
        </div>
        <div className="metric-card">
          <div className="metric-label">Completed</div>
          <div className="metric-value">{completedCount}</div>
          <div className="metric-sub">{failedCount} failed</div>
        </div>
        <div className="metric-card">
          <div className="metric-label">Approved Repositories</div>
          <div className="metric-value">{repos.length}</div>
          <div className="metric-sub">Competition allowlist</div>
        </div>
      </div>

      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <h2 className="card-title">Recent Generation Jobs</h2>
            <div style={{ display: 'flex', gap: 8 }}>
              <Link to="/jobs" className="btn btn-sm">
                View All
              </Link>
              {isOperator && (
                <Link to="/jobs/new" className="btn btn-primary btn-sm">
                  New Job
                </Link>
              )}
            </div>
          </div>

          {jobs.length === 0 ? (
            <EmptyState
              title="No generation jobs yet"
              description="Create a job from an approved repository snapshot to launch the 18-stage pipeline."
            />
          ) : (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Job ID</th>
                    <th>Status</th>
                    <th>Tokens (In / Out)</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {jobs.slice(0, 8).map((job) => (
                    <tr key={job.id}>
                      <td className="mono">{String(job.id).slice(0, 12)}</td>
                      <td>
                        <StatusBadge status={job.status} />
                      </td>
                      <td className="mono">
                        {job.llm_tokens_in ?? 0} / {job.llm_tokens_out ?? 0}
                      </td>
                      <td>
                        <Link to={`/jobs/${job.id}/command-center`} className="btn btn-sm">
                          Command Center
                        </Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <div className="card">
          <div className="card-header">
            <h2 className="card-title">Infrastructure Health</h2>
            <StatusBadge status={health?.overall_status || (health?.ok ? 'healthy' : 'degraded')} />
          </div>
          {health?.components ? (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Component</th>
                    <th>Status</th>
                    <th>Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(health.components).map(([name, info]) => (
                    <tr key={name}>
                      <td className="mono">{name}</td>
                      <td>
                        <StatusBadge status={info.status} />
                      </td>
                      <td style={{ fontSize: 12, color: 'var(--text-secondary)' }}>{info.detail}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div style={{ fontSize: 13, color: 'var(--text-secondary)' }}>
              Database readiness: <strong>{health?.database || (health?.ok ? 'ok' : 'unavailable')}</strong>
              {!isOperator && (
                <p style={{ marginTop: 8, color: 'var(--text-muted)', fontSize: 12 }}>
                  Full infrastructure component checks require operator or admin role.
                </p>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
