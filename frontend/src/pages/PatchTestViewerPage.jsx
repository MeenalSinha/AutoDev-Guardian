import React, { useCallback, useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { jobService } from '../services/forgeApi';
import { EmptyState, ErrorAlert, JobSubnav, LoadingState, StatusBadge } from '../components/common/StateViews';

export default function PatchTestViewerPage() {
  const { jobId } = useParams();
  const [patches, setPatches] = useState([]);
  const [suites, setSuites] = useState([]);
  const [selectedPatchDetail, setSelectedPatchDetail] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const load = useCallback(async (signal) => {
    setLoading(true);
    setError(null);
    try {
      const [pRes, sRes] = await Promise.all([
        jobService.listPatches(jobId, signal),
        jobService.listTestSuites(jobId, signal),
      ]);
      const pList = pRes?.patches || pRes || [];
      setPatches(pList);
      setSuites(sRes?.test_suites || sRes || []);
      if (pList[0]?.id) {
        const detail = await jobService.getPatchDetail(jobId, pList[0].id, signal).catch(() => null);
        setSelectedPatchDetail(detail);
      }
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

  const inspectPatch = async (patchId) => {
    try {
      const detail = await jobService.getPatchDetail(jobId, patchId);
      setSelectedPatchDetail(detail);
    } catch (err) {
      setError(err);
    }
  };

  if (loading) return <LoadingState message="Loading reference patches and test suites..." />;

  return (
    <div>
      <JobSubnav jobId={jobId} />
      <ErrorAlert error={error} onRetry={() => load()} />

      {patches.length === 0 && suites.length === 0 ? (
        <EmptyState title="No patches or test suites yet" description="Stages 9–11 have not persisted reference patches or test suites." />
      ) : (
        <div className="grid-2">
          <div className="card">
            <h2 className="card-title" style={{ marginBottom: 10 }}>Reference Patches ({patches.length})</h2>
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Patch</th>
                    <th>Status</th>
                    <th>SHA-256</th>
                    <th>Inspect</th>
                  </tr>
                </thead>
                <tbody>
                  {patches.map((p) => (
                    <tr key={p.id}>
                      <td className="mono">v{p.patch_version}</td>
                      <td><StatusBadge status={p.verification_status || (p.applies_cleanly ? 'passed' : 'failed')} /></td>
                      <td className="mono">{String(p.patch_sha256 || '').slice(0, 12)}</td>
                      <td>
                        <button type="button" className="btn btn-sm" onClick={() => inspectPatch(p.id)}>
                          Diff
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {selectedPatchDetail?.diff_text && (
              <pre className="code-block" style={{ marginTop: 12 }}>
                {selectedPatchDetail.diff_text}
              </pre>
            )}
          </div>

          <div className="card">
            <h2 className="card-title" style={{ marginBottom: 10 }}>Test Suites & Differential Status ({suites.length})</h2>
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Suite</th>
                    <th>F2P</th>
                    <th>P2P</th>
                    <th>Differential</th>
                  </tr>
                </thead>
                <tbody>
                  {suites.map((s) => (
                    <tr key={s.id}>
                      <td className="mono">v{s.suite_version}</td>
                      <td className="mono">{(s.fail_to_pass_json || []).length}</td>
                      <td className="mono">{(s.pass_to_pass_json || []).length}</td>
                      <td><StatusBadge status={s.differential_status || 'pending'} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
