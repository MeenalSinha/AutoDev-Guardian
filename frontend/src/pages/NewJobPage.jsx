import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { projectService, repositoryService } from '../services/forgeApi';
import { ErrorAlert, LoadingState } from '../components/common/StateViews';

export default function NewJobPage() {
  const navigate = useNavigate();
  const [repos, setRepos] = useState([]);
  const [selectedSlug, setSelectedSlug] = useState('pallets/click');
  const [projectName, setProjectName] = useState('Click Benchmark Run');
  const [targetTaskCount, setTargetTaskCount] = useState(5);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    const ctrl = new AbortController();
    repositoryService
      .listApproved(ctrl.signal)
      .then((res) => {
        const list = res?.repositories || res || [];
        setRepos(list);
        if (list.length > 0 && !list.some((r) => r.slug === selectedSlug)) {
          setSelectedSlug(list[0].slug);
        }
      })
      .catch((err) => {
        if (err?.name !== 'AbortError') setError(err);
      })
      .finally(() => setLoading(false));
    return () => ctrl.abort();
  }, [selectedSlug]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const project = await projectService.create({
        name: projectName.trim() || `RepoTask ${selectedSlug}`,
        repository_slug: selectedSlug,
        target_task_count: Number(targetTaskCount) || 5,
      });
      const job = await projectService.createJob(project.id, {});
      navigate(`/jobs/${job.id}/command-center`);
    } catch (err) {
      setError(err);
    } finally {
      setSubmitting(false);
    }
  };

  if (loading) return <LoadingState message="Loading approved repository configuration..." />;

  return (
    <div style={{ maxWidth: 640 }}>
      <h1 style={{ fontSize: 18, fontWeight: 700, marginBottom: 6 }}>Create Generation Job</h1>
      <p style={{ fontSize: 13, color: 'var(--text-secondary)', marginBottom: 16 }}>
        Creates a project bound to one approved repository and launches the 18-stage pipeline.
      </p>

      <ErrorAlert error={error} />

      <form className="card" onSubmit={handleSubmit}>
        <div className="form-group">
          <label className="form-label" htmlFor="new-job-project-name">
            Project Name
          </label>
          <input
            id="new-job-project-name"
            className="form-input"
            value={projectName}
            onChange={(e) => setProjectName(e.target.value)}
            required
          />
        </div>

        <div className="form-group">
          <label className="form-label" htmlFor="new-job-repo">
            Approved Repository
          </label>
          <select
            id="new-job-repo"
            className="form-select"
            value={selectedSlug}
            onChange={(e) => setSelectedSlug(e.target.value)}
          >
            {repos.map((r) => (
              <option key={r.slug} value={r.slug}>
                {r.slug} ({r.language})
              </option>
            ))}
          </select>
        </div>

        <div className="form-group">
          <label className="form-label" htmlFor="new-job-task-count">
            Target Task Count
          </label>
          <input
            id="new-job-task-count"
            type="number"
            min={1}
            max={10}
            className="form-input"
            value={targetTaskCount}
            onChange={(e) => setTargetTaskCount(e.target.value)}
          />
          <span className="form-hint">Competition default is 5 distinct validated Harbor tasks.</span>
        </div>

        <button type="submit" className="btn btn-primary" disabled={submitting}>
          {submitting ? 'Launching Pipeline...' : 'Launch 18-Stage Job'}
        </button>
      </form>
    </div>
  );
}
