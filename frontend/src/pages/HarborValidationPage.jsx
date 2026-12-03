import React, { useCallback, useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { jobService } from '../services/forgeApi';
import { EmptyState, ErrorAlert, JobSubnav, LoadingState, StatusBadge } from '../components/common/StateViews';

function triggerBlobDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export default function HarborValidationPage() {
  const { jobId } = useParams();
  const { isOperator } = useAuth();
  const [tasks, setTasks] = useState([]);
  const [summary, setSummary] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [busyTaskId, setBusyTaskId] = useState(null);
  const [message, setMessage] = useState('');

  const load = useCallback(async (signal) => {
    setLoading(true);
    setError(null);
    try {
      const [tasksRes, sumRes] = await Promise.all([
        jobService.listHarborTasks(jobId, signal),
        jobService.getValidationSummary(jobId, signal).catch(() => null),
      ]);
      setTasks(tasksRes?.harbor_tasks || tasksRes || []);
      setSummary(sumRes);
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

  const handleValidate = async (taskId) => {
    setBusyTaskId(taskId);
    setError(null);
    setMessage('');
    try {
      const res = await jobService.triggerTaskValidation(jobId, taskId, 'both');
      setMessage(`Queued validation (${res.mode}) on ${res.queue}: ${res.celery_task_id}`);
    } catch (err) {
      setError(err);
    } finally {
      setBusyTaskId(null);
    }
  };

  const handleDownload = async (taskId) => {
    try {
      const { blob, filename } = await jobService.downloadTaskPackage(jobId, taskId);
      triggerBlobDownload(blob, filename);
    } catch (err) {
      setError(err);
    }
  };

  if (loading) return <LoadingState message="Loading Harbor NOP & ORACLE validation matrix..." />;

  const summaryRows = summary?.tasks || [];

  return (
    <div>
      <JobSubnav jobId={jobId} />
      <ErrorAlert error={error} onRetry={() => load()} />
      {message && (
        <div className="alert alert-info" role="status" style={{ marginBottom: 14 }}>
          <span>{message}</span>
        </div>
      )}

      {tasks.length === 0 ? (
        <EmptyState title="No Harbor tasks packaged yet" description="Stages 12–14 have not produced HarborTask records." />
      ) : (
        <div className="card table-wrap">
          <h1 className="card-title" style={{ marginBottom: 10 }}>Harbor NOP & ORACLE Validation Matrix</h1>
          <table className="data-table">
            <thead>
              <tr>
                <th>Task Slug</th>
                <th>Lint</th>
                <th>NOP</th>
                <th>ORACLE</th>
                <th>Cleanup</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {tasks.map((t) => {
                const sRow = summaryRows.find((r) => r.harbor_task_id === t.id || r.task_slug === t.task_slug);
                const nop = sRow?.nop || null;
                const ora = sRow?.oracle || null;
                return (
                  <tr key={t.id}>
                    <td className="mono">{t.task_slug} (v{t.task_version})</td>
                    <td><StatusBadge status={t.lint_passed ? 'passed' : 'failed'} label={t.lint_passed ? 'PASS' : 'FAIL'} /></td>
                    <td>
                      {nop ? (
                        <span>
                          <StatusBadge status={nop.status} />{' '}
                          <span className="mono">reward={nop.reward ?? 'null'}</span>
                        </span>
                      ) : (
                        <StatusBadge status="pending" />
                      )}
                    </td>
                    <td>
                      {ora ? (
                        <span>
                          <StatusBadge status={ora.status} />{' '}
                          <span className="mono">reward={ora.reward ?? 'null'}</span>
                        </span>
                      ) : (
                        <StatusBadge status="pending" />
                      )}
                    </td>
                    <td className="mono">{ora?.cleanup_status || nop?.cleanup_status || 'N/A'}</td>
                    <td style={{ display: 'flex', gap: 6 }}>
                      {isOperator && (
                        <button
                          type="button"
                          className="btn btn-sm btn-primary"
                          disabled={busyTaskId === t.id}
                          onClick={() => handleValidate(t.id)}
                        >
                          {busyTaskId === t.id ? 'Queuing...' : 'Re-validate'}
                        </button>
                      )}
                      <button type="button" className="btn btn-sm" onClick={() => handleDownload(t.id)}>
                        Download .tar.gz
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
