import React, { useCallback, useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { jobService } from '../services/forgeApi';
import { EmptyState, ErrorAlert, JobSubnav, LoadingState, StatusBadge } from '../components/common/StateViews';

export default function QualityReportPage() {
  const { jobId } = useParams();
  const [reports, setReports] = useState([]);
  const [selectedMutation, setSelectedMutation] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const load = useCallback(async (signal) => {
    setLoading(true);
    setError(null);
    try {
      const res = await jobService.listQualityReports(jobId, signal);
      setReports(res?.quality_reports || []);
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

  const inspectMutation = async (taskId) => {
    try {
      const res = await jobService.getMutationReport(jobId, taskId);
      setSelectedMutation(res);
    } catch (err) {
      setError(err);
    }
  };

  if (loading) return <LoadingState message="Loading mutation and quality assessments..." />;

  return (
    <div>
      <JobSubnav jobId={jobId} />
      <ErrorAlert error={error} onRetry={() => load()} />

      {reports.length === 0 ? (
        <EmptyState title="No quality reports available" description="Stage 15 (task_quality_assessment) has not persisted QualityReports yet." />
      ) : (
        <div className="card table-wrap">
          <h1 className="card-title" style={{ marginBottom: 10 }}>Mutation Testing & 7-Dimension Quality Reports</h1>
          <table className="data-table">
            <thead>
              <tr>
                <th>Task ID</th>
                <th>Kill Rate</th>
                <th>Killed / Valid / Total</th>
                <th>Overall Score</th>
                <th>Verdict</th>
                <th>Selection</th>
                <th>Detail</th>
              </tr>
            </thead>
            <tbody>
              {reports.map((r) => (
                <tr key={r.id}>
                  <td className="mono">{String(r.harbor_task_id).slice(0, 12)}</td>
                  <td className="mono">
                    {r.mutation_kill_rate != null ? `${(r.mutation_kill_rate * 100).toFixed(1)}%` : 'N/A (0 valid)'}
                  </td>
                  <td className="mono">
                    {r.mutation_killed} / {r.mutation_valid} / {r.mutation_total}
                  </td>
                  <td className="mono">{Number(r.overall_score).toFixed(3)}</td>
                  <td><StatusBadge status={r.verdict} /></td>
                  <td><StatusBadge status={r.selection_status} /></td>
                  <td>
                    <button type="button" className="btn btn-sm" onClick={() => inspectMutation(r.harbor_task_id)}>
                      Mutation JSON
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {selectedMutation && (
        <div className="card" style={{ marginTop: 16 }}>
          <div className="card-header">
            <h2 className="card-title mono">Mutation Detail — {selectedMutation.task_slug}</h2>
            <button type="button" className="btn btn-sm" onClick={() => setSelectedMutation(null)}>
              Close
            </button>
          </div>
          <pre className="code-block">{JSON.stringify(selectedMutation, null, 2)}</pre>
        </div>
      )}
    </div>
  );
}
