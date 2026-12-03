import React, { useCallback, useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { jobService } from '../services/forgeApi';
import { EmptyState, ErrorAlert, JobSubnav, LoadingState, StatusBadge } from '../components/common/StateViews';

export default function SpecificationViewerPage() {
  const { jobId } = useParams();
  const [specs, setSpecs] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [instruction, setInstruction] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const load = useCallback(async (signal) => {
    setLoading(true);
    setError(null);
    try {
      const res = await jobService.listSpecifications(jobId, signal);
      const list = res?.specifications || res || [];
      setSpecs(list);
      if (list.length > 0) setSelectedId(list[0].id);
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

  useEffect(() => {
    if (!selectedId) return;
    const ctrl = new AbortController();
    jobService
      .getSpecificationInstruction(jobId, selectedId, ctrl.signal)
      .then((res) => setInstruction(res?.instruction_md || res?.content || JSON.stringify(res, null, 2)))
      .catch((err) => {
        if (err?.name !== 'AbortError') setInstruction(`Failed to load instruction: ${err.message}`);
      });
    return () => ctrl.abort();
  }, [jobId, selectedId]);

  if (loading) return <LoadingState message="Loading feature specifications..." />;

  const activeSpec = specs.find((s) => s.id === selectedId) || null;

  return (
    <div>
      <JobSubnav jobId={jobId} />
      <ErrorAlert error={error} onRetry={() => load()} />

      {specs.length === 0 ? (
        <EmptyState title="No specifications generated yet" description="Stage 8 (feature_spec_generation) has not persisted specifications." />
      ) : (
        <div className="grid-2">
          <div className="card table-wrap">
            <h1 className="card-title" style={{ marginBottom: 10 }}>Specifications ({specs.length})</h1>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Version</th>
                  <th>Clarity</th>
                  <th>Lint</th>
                  <th>Locked</th>
                </tr>
              </thead>
              <tbody>
                {specs.map((s) => (
                  <tr
                    key={s.id}
                    style={{ cursor: 'pointer', background: s.id === selectedId ? 'var(--accent-light)' : undefined }}
                    onClick={() => setSelectedId(s.id)}
                  >
                    <td className="mono">v{s.spec_version}</td>
                    <td className="mono">{s.clarity_score ?? 'N/A'}</td>
                    <td><StatusBadge status={s.lint_passed ? 'passed' : 'failed'} /></td>
                    <td><StatusBadge status={s.is_locked ? 'accepted' : 'pending'} label={s.is_locked ? 'LOCKED' : 'OPEN'} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="card">
            <div className="card-header">
              <h2 className="card-title">instruction.md</h2>
              {activeSpec?.instruction_sha256 && (
                <span className="mono" style={{ fontSize: 11 }}>{activeSpec.instruction_sha256.slice(0, 16)}...</span>
              )}
            </div>
            <pre className="code-block">{instruction || 'Select a specification.'}</pre>
          </div>
        </div>
      )}
    </div>
  );
}
