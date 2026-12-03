import React, { useCallback, useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { jobService } from '../services/forgeApi';
import { EmptyState, ErrorAlert, JobSubnav, LoadingState, StatusBadge } from '../components/common/StateViews';

export default function CandidatesPage() {
  const { jobId } = useParams();
  const [candidates, setCandidates] = useState([]);
  const [filterStatus, setFilterStatus] = useState('ALL');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const load = useCallback(async (signal) => {
    setLoading(true);
    setError(null);
    try {
      const res = await jobService.listCandidates(jobId, signal);
      setCandidates(res?.candidates || res || []);
    } catch (err) {
      if (err?.name !== 'AbortError') setError(err);
    } finally {
      setLoading(false);
    }
  }, [jobId]);

  useEffect(() => {
    const ctrl = new AbortController();
    load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  if (loading) return <LoadingState message="Loading feature candidates and novelty evidence..." />;

  const filtered = candidates.filter((c) => {
    if (filterStatus === 'ALL') return true;
    if (filterStatus === 'SELECTED') return Boolean(c.selected_for_spec);
    return String(c.novelty_status || '').toUpperCase() === filterStatus;
  });

  return (
    <div>
      <JobSubnav jobId={jobId} />
      <ErrorAlert error={error} onRetry={() => load()} />

      <div className="card-header" style={{ marginBottom: 14 }}>
        <h1 style={{ fontSize: 17, fontWeight: 700 }}>Feature Candidates ({filtered.length})</h1>
        <select
          aria-label="Filter candidates"
          className="form-select"
          style={{ width: 210 }}
          value={filterStatus}
          onChange={(e) => setFilterStatus(e.target.value)}
        >
          <option value="ALL">All Candidates</option>
          <option value="VERIFIED_NOVEL">VERIFIED_NOVEL</option>
          <option value="REJECTED">REJECTED</option>
          <option value="INSUFFICIENT_EVIDENCE">INSUFFICIENT_EVIDENCE</option>
          <option value="NEEDS_REVIEW">NEEDS_REVIEW</option>
          <option value="SELECTED">Selected for Spec</option>
        </select>
      </div>

      {filtered.length === 0 ? (
        <EmptyState title="No candidates match this filter" description="Feature discovery has not produced matching records yet." />
      ) : (
        <div className="grid-2">
          {filtered.map((c) => (
            <div className="card" key={c.id}>
              <div className="card-header">
                <div>
                  <div className="card-title">{c.title}</div>
                  <div className="mono" style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    {c.target_subsystem} · {c.task_type}
                  </div>
                </div>
                <div style={{ display: 'flex', gap: 6 }}>
                  <StatusBadge status={c.novelty_status} />
                  {c.selected_for_spec && <StatusBadge status="selected" label="SELECTED" />}
                </div>
              </div>
              <p style={{ fontSize: 13, color: 'var(--text-secondary)', marginBottom: 8 }}>
                {c.proposed_behavior || c.problem_statement}
              </p>
              <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                Score: <span className="mono">{c.composite_score ?? c.novelty_score ?? 'N/A'}</span>
                {c.rejection_reason && (
                  <div className="alert alert-warning" style={{ marginTop: 8 }}>
                    {c.rejection_reason}
                  </div>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
