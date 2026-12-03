import React, { useCallback, useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { jobService } from '../services/forgeApi';
import { EmptyState, ErrorAlert, JobSubnav, LoadingState, StatusBadge } from '../components/common/StateViews';

export default function DiversityReportPage() {
  const { jobId } = useParams();
  const [report, setReport] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const load = useCallback(async (signal) => {
    setLoading(true);
    setError(null);
    try {
      const res = await jobService.getDiversityReport(jobId, signal);
      setReport(res);
    } catch (err) {
      if (err?.name !== 'AbortError') {
        if (err?.status === 404) setReport(null);
        else setError(err);
      }
    } finally {
      setLoading(false);
    }
  }, [jobId]);

  useEffect(() => {
    const ctrl = new AbortController();
    load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  if (loading) return <LoadingState message="Loading diversity verification report..." />;

  return (
    <div>
      <JobSubnav jobId={jobId} />
      <ErrorAlert error={error} onRetry={() => load()} />

      {!report ? (
        <EmptyState title="Diversity report not available" description="Stage 16 (diversity_verification) has not persisted DIVERSITY_REPORT.json yet." />
      ) : (
        <div>
          <div className="card" style={{ marginBottom: 16 }}>
            <div className="card-header">
              <h1 className="card-title">Diversity Selection Summary</h1>
              <StatusBadge status={report.passed ? 'passed' : 'failed'} label={report.passed ? 'PASSED' : 'FAILED'} />
            </div>
            <div className="grid-3">
              <div className="metric-card">
                <div className="metric-label">Selected Tasks</div>
                <div className="metric-value">{(report.selected_task_ids || []).length}</div>
              </div>
              <div className="metric-card">
                <div className="metric-label">Max Pairwise Similarity</div>
                <div className="metric-value">{report.max_selected_similarity ?? 'N/A'}</div>
                <div className="metric-sub">Threshold: {report.threshold ?? 0.55}</div>
              </div>
              <div className="metric-card">
                <div className="metric-label">Distinct Subsystems</div>
                <div className="metric-value">{(report.distinct_subsystems || []).length}</div>
                <div className="metric-sub">{(report.distinct_subsystems || []).join(', ')}</div>
              </div>
            </div>
            {report.selection_rationale && (
              <p style={{ marginTop: 12, fontSize: 13, color: 'var(--text-secondary)' }}>
                {report.selection_rationale}
              </p>
            )}
          </div>

          {Array.isArray(report.pairwise_comparisons) && report.pairwise_comparisons.length > 0 && (
            <div className="card table-wrap">
              <h2 className="card-title" style={{ marginBottom: 10 }}>Pairwise Similarity Matrix</h2>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Task A</th>
                    <th>Task B</th>
                    <th>Combined Similarity</th>
                    <th>Behavioral Duplicate</th>
                  </tr>
                </thead>
                <tbody>
                  {report.pairwise_comparisons.map((p, idx) => (
                    <tr key={`${p.task_a}-${p.task_b}-${idx}`}>
                      <td className="mono">{p.task_a}</td>
                      <td className="mono">{p.task_b}</td>
                      <td className="mono">{Number(p.combined_similarity || 0).toFixed(3)}</td>
                      <td>
                        <StatusBadge
                          status={p.behavioral_duplicate ? 'failed' : 'passed'}
                          label={p.behavioral_duplicate ? 'DUPLICATE' : 'DISTINCT'}
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
