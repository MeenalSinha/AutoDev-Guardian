import React, { useCallback, useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { jobService } from '../services/forgeApi';
import { EmptyState, ErrorAlert, JobSubnav, LoadingState, StatusBadge } from '../components/common/StateViews';

function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export default function EvidenceBundlesPage() {
  const { jobId } = useParams();
  const { isOperator } = useAuth();
  const [bundles, setBundles] = useState([]);
  const [profile, setProfile] = useState('reviewer');
  const [allowIncomplete, setAllowIncomplete] = useState(false);
  const [loading, setLoading] = useState(true);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState(null);

  const load = useCallback(async (signal) => {
    setLoading(true);
    setError(null);
    try {
      const res = await jobService.listEvidenceBundles(jobId, signal);
      setBundles(res?.bundles || []);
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

  const handleExport = async (e) => {
    e.preventDefault();
    setExporting(true);
    setError(null);
    try {
      await jobService.exportEvidenceBundle(jobId, {
        export_profile: profile,
        allow_incomplete_diagnostic: allowIncomplete,
      });
      await load();
    } catch (err) {
      setError(err);
    } finally {
      setExporting(false);
    }
  };

  const handleDownload = async (bundleId) => {
    try {
      const { blob, filename } = await jobService.downloadEvidenceBundle(jobId, bundleId);
      saveBlob(blob, filename);
    } catch (err) {
      setError(err);
    }
  };

  if (loading) return <LoadingState message="Loading evidence bundles..." />;

  return (
    <div>
      <JobSubnav jobId={jobId} />
      <ErrorAlert error={error} onRetry={() => load()} />

      {isOperator && (
        <form onSubmit={handleExport} className="card" style={{ marginBottom: 16, display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'end' }}>
          <div>
            <label className="form-label" htmlFor="export-profile-select">Export Profile</label>
            <select
              id="export-profile-select"
              className="form-select"
              value={profile}
              onChange={(e) => setProfile(e.target.value)}
            >
              <option value="public">public</option>
              <option value="reviewer">reviewer</option>
              <option value="internal">internal</option>
            </select>
          </div>
          <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, paddingBottom: 8 }}>
            <input
              type="checkbox"
              checked={allowIncomplete}
              onChange={(e) => setAllowIncomplete(e.target.checked)}
            />
            Allow incomplete diagnostic bundle
          </label>
          <button type="submit" className="btn btn-primary" disabled={exporting}>
            {exporting ? 'Exporting ZIP...' : 'Export Evidence Bundle'}
          </button>
        </form>
      )}

      {bundles.length === 0 ? (
        <EmptyState title="No evidence bundles exported yet" description="Export a verified ZIP bundle once stages 1–18 complete." />
      ) : (
        <div className="card table-wrap">
          <h1 className="card-title" style={{ marginBottom: 10 }}>Immutable Evidence Bundles ({bundles.length})</h1>
          <table className="data-table">
            <thead>
              <tr>
                <th>Version</th>
                <th>Profile</th>
                <th>Status</th>
                <th>Size</th>
                <th>Archive SHA-256</th>
                <th>Secret Scan</th>
                <th>Download</th>
              </tr>
            </thead>
            <tbody>
              {bundles.map((b) => (
                <tr key={b.id}>
                  <td className="mono">v{b.version}</td>
                  <td className="mono">{b.export_profile}</td>
                  <td><StatusBadge status={b.status} /></td>
                  <td className="mono">{b.archive_size_bytes} B</td>
                  <td className="mono">{String(b.archive_sha256 || '').slice(0, 16)}...</td>
                  <td>
                    <StatusBadge
                      status={b.secret_scan_report?.passed ? 'passed' : 'failed'}
                      label={b.secret_scan_report?.passed ? 'CLEAN' : 'BLOCKED'}
                    />
                  </td>
                  <td>
                    <button type="button" className="btn btn-sm btn-primary" onClick={() => handleDownload(b.id)}>
                      Download ZIP
                    </button>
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
