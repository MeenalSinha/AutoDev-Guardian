import React, { useCallback, useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { usePipelineEvents } from '../hooks/usePipelineEvents';
import { jobService } from '../services/forgeApi';
import { ErrorAlert, JobSubnav, LoadingState, StatusBadge } from '../components/common/StateViews';

export default function CommandCenterPage() {
  const { jobId } = useParams();
  const { isOperator } = useAuth();
  const [job, setJob] = useState(null);
  const [stages, setStages] = useState([]);
  const [logs, setLogs] = useState([]);
  const [selectedStageName, setSelectedStageName] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [actionBusy, setActionBusy] = useState(false);

  const loadData = useCallback(async (signal) => {
    setError(null);
    try {
      const [jobRes, stagesRes, logsRes] = await Promise.all([
        jobService.get(jobId, signal),
        jobService.getStages(jobId, signal),
        jobService.getLogs(jobId, { limit: 150, signal }).catch(() => ({ logs: [] })),
      ]);
      setJob(jobRes);
      const stList = stagesRes?.stages || stagesRes || [];
      setStages(stList);
      setLogs(logsRes?.logs || logsRes || []);
      setSelectedStageName((prev) => prev || (stList[0]?.stage_name ?? null));
    } catch (err) {
      if (err?.name !== 'AbortError') setError(err);
    } finally {
      setLoading(false);
    }
  }, [jobId]);

  useEffect(() => {
    setLoading(true);
    const ctrl = new AbortController();
    loadData(ctrl.signal);
    return () => ctrl.abort();
  }, [loadData]);

  const isActiveJob = job && ['queued', 'running', 'recovery_required'].includes(job.status);
  const sse = usePipelineEvents(jobId, {
    enabled: Boolean(job),
    onEvent: () => {
      loadData();
    },
  });

  useEffect(() => {
    if (!isActiveJob || sse.status === 'live') return;
    const id = setInterval(() => loadData(), 8000);
    return () => clearInterval(id);
  }, [isActiveJob, sse.status, loadData]);

  const handleCancel = async () => {
    setActionBusy(true);
    setError(null);
    try {
      await jobService.cancel(jobId);
      await loadData();
    } catch (err) {
      setError(err);
    } finally {
      setActionBusy(false);
    }
  };

  const handleRetryStage = async (stageName) => {
    setActionBusy(true);
    setError(null);
    try {
      await jobService.retryStage(jobId, stageName);
      await loadData();
    } catch (err) {
      setError(err);
    } finally {
      setActionBusy(false);
    }
  };

  if (loading) return <LoadingState message="Loading 18-stage Command Center..." />;

  const completedCount = stages.filter((s) => s.status === 'completed').length;
  const failedCount = stages.filter((s) => s.status === 'failed').length;
  const pendingCount = stages.filter((s) => ['pending', 'ready'].includes(s.status)).length;
  const selectedStage = stages.find((s) => s.stage_name === selectedStageName) || stages[0] || null;

  return (
    <div>
      <JobSubnav jobId={jobId} />
      <ErrorAlert error={error} onRetry={() => loadData()} />

      <div className="card" style={{ marginBottom: 16 }}>
        <div className="card-header">
          <div>
            <h1 style={{ fontSize: 17, fontWeight: 700 }}>
              18-Stage Command Center — <span className="mono">{jobId}</span>
            </h1>
            <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 2 }}>
              SSE Stream: <StatusBadge status={sse.status} />{' '}
              {sse.lastEventAt && <span>· Last event: {new Date(sse.lastEventAt).toLocaleTimeString()}</span>}
            </div>
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <StatusBadge status={job?.status} />
            {isOperator && isActiveJob && (
              <button type="button" className="btn btn-danger btn-sm" disabled={actionBusy} onClick={handleCancel}>
                Cancel Job
              </button>
            )}
          </div>
        </div>

        <div className="grid-4">
          <div className="metric-card">
            <div className="metric-label">Progress</div>
            <div className="metric-value">
              {completedCount} / {stages.length || 18}
            </div>
          </div>
          <div className="metric-card">
            <div className="metric-label">Completed Stages</div>
            <div className="metric-value">{completedCount}</div>
          </div>
          <div className="metric-card">
            <div className="metric-label">Failed Stages</div>
            <div className="metric-value">{failedCount}</div>
          </div>
          <div className="metric-card">
            <div className="metric-label">Pending / Ready</div>
            <div className="metric-value">{pendingCount}</div>
          </div>
        </div>
      </div>

      <div className="stage-grid" style={{ marginBottom: 16 }}>
        {stages.map((st) => (
          <button
            type="button"
            key={st.stage_name}
            className={`stage-card${selectedStage?.stage_name === st.stage_name ? ' selected' : ''}`}
            onClick={() => setSelectedStageName(st.stage_name)}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
              <span className="mono" style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                Stage {st.stage_order}
              </span>
              <StatusBadge status={st.status} />
            </div>
            <div style={{ fontWeight: 600, fontSize: 13 }}>{st.stage_name}</div>
            <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 4 }}>
              Attempts: {st.attempt_count ?? 0}
            </div>
          </button>
        ))}
      </div>

      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <h2 className="card-title">
              Stage Inspector: <span className="mono">{selectedStage?.stage_name || 'None'}</span>
            </h2>
            {isOperator && selectedStage?.status === 'failed' && (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={actionBusy}
                onClick={() => handleRetryStage(selectedStage.stage_name)}
              >
                Retry Stage
              </button>
            )}
          </div>
          {selectedStage ? (
            <div style={{ fontSize: 12 }}>
              <div>Status: <StatusBadge status={selectedStage.status} /></div>
              <div style={{ marginTop: 6 }}>Started: <span className="mono">{selectedStage.started_at || 'N/A'}</span></div>
              <div>Finished: <span className="mono">{selectedStage.finished_at || 'N/A'}</span></div>
              <div>Output Artifact: <span className="mono">{selectedStage.output_artifact_id || 'None'}</span></div>
              {selectedStage.error_message && (
                <div className="alert alert-danger" style={{ marginTop: 10 }}>
                  {selectedStage.error_message}
                </div>
              )}
              {selectedStage.metrics_json && (
                <pre className="code-block" style={{ marginTop: 10 }}>
                  {JSON.stringify(selectedStage.metrics_json, null, 2)}
                </pre>
              )}
            </div>
          ) : (
            <div style={{ color: 'var(--text-muted)', fontSize: 13 }}>Select a stage to inspect details.</div>
          )}
        </div>

        <div className="card">
          <div className="card-header">
            <h2 className="card-title">Live Events & Sanitized Logs</h2>
            <span className="mono" style={{ fontSize: 11 }}>{sse.events.length} SSE frames</span>
          </div>
          <pre className="code-block">
            {logs.length > 0
              ? logs.map((l) => `[${l.level || 'INFO'}] ${l.message}`).join('\n')
              : sse.events.length > 0
                ? sse.events.map((ev) => `${ev.id || '-'} ${ev.event}: ${JSON.stringify(ev.data)}`).join('\n')
                : 'No logs or SSE events recorded yet.'}
          </pre>
        </div>
      </div>
    </div>
  );
}
