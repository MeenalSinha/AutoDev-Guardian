import { apiRequest, downloadAuthorizedBlob, getApiBase } from './apiClient';

export const authService = {
  async login(username, password) {
    const body = new URLSearchParams({ username, password });
    return apiRequest('/auth/token', {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body,
      retries: 0,
      skipAuthRedirect: true,
    });
  },
  register: (payload) =>
    apiRequest('/auth/register', {
      method: 'POST',
      body: JSON.stringify(payload),
      retries: 0,
      skipAuthRedirect: true,
    }),
  me: (signal) => apiRequest('/auth/me', { signal, skipAuthRedirect: true }),
};

export const repositoryService = {
  listApproved: (signal) => apiRequest('/repositories', { signal }),
  acquire: (owner, repo, payload = {}) =>
    apiRequest(`/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}/acquire`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  listSnapshots: (owner, repo, { limit = 20, offset = 0, signal } = {}) =>
    apiRequest(
      `/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}/snapshots?limit=${limit}&offset=${offset}`,
      { signal }
    ),
};

export const projectService = {
  list: (signal) => apiRequest('/projects', { signal }),
  create: (payload) => apiRequest('/projects', { method: 'POST', body: JSON.stringify(payload) }),
  createJob: (projectId, payload = {}) =>
    apiRequest(`/projects/${encodeURIComponent(projectId)}/jobs`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
};

export const jobService = {
  list: ({ status, limit = 20, offset = 0, signal } = {}) => {
    const qs = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (status) qs.set('status', status);
    return apiRequest(`/jobs?${qs.toString()}`, { signal });
  },
  get: (jobId, signal) => apiRequest(`/jobs/${encodeURIComponent(jobId)}`, { signal }),
  getStages: (jobId, signal) => apiRequest(`/jobs/${encodeURIComponent(jobId)}/stages`, { signal }),
  getLogs: (jobId, { since = 0, limit = 150, signal } = {}) =>
    apiRequest(`/jobs/${encodeURIComponent(jobId)}/logs?since=${since}&limit=${limit}`, { signal }),
  cancel: (jobId) => apiRequest(`/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' }),
  retryStage: (jobId, stageName) =>
    apiRequest(
      `/jobs/${encodeURIComponent(jobId)}/stages/${encodeURIComponent(stageName)}/retry`,
      { method: 'POST' }
    ),
  listCandidates: (jobId, signal) =>
    apiRequest(`/jobs/${encodeURIComponent(jobId)}/candidates`, { signal }),
  listSpecifications: (jobId, signal) =>
    apiRequest(`/jobs/${encodeURIComponent(jobId)}/specifications`, { signal }),
  getSpecificationInstruction: (jobId, specId, signal) =>
    apiRequest(
      `/jobs/${encodeURIComponent(jobId)}/specifications/${encodeURIComponent(specId)}/instruction`,
      { signal }
    ),
  listPatches: (jobId, signal) => apiRequest(`/jobs/${encodeURIComponent(jobId)}/patches`, { signal }),
  getPatchDetail: (jobId, patchId, signal) =>
    apiRequest(`/jobs/${encodeURIComponent(jobId)}/patches/${encodeURIComponent(patchId)}`, { signal }),
  listTestSuites: (jobId, signal) =>
    apiRequest(`/jobs/${encodeURIComponent(jobId)}/test-suites`, { signal }),
  getTestSuiteDetail: (jobId, suiteId, signal) =>
    apiRequest(`/jobs/${encodeURIComponent(jobId)}/test-suites/${encodeURIComponent(suiteId)}`, { signal }),
  listHarborTasks: (jobId, signal) =>
    apiRequest(`/jobs/${encodeURIComponent(jobId)}/harbor-tasks`, { signal }),
  getValidationSummary: (jobId, signal) =>
    apiRequest(`/jobs/${encodeURIComponent(jobId)}/validation-summary`, { signal }),
  listTaskValidations: (jobId, taskId, signal) =>
    apiRequest(
      `/jobs/${encodeURIComponent(jobId)}/harbor-tasks/${encodeURIComponent(taskId)}/validations`,
      { signal }
    ),
  triggerTaskValidation: (jobId, taskId, mode = 'both') =>
    apiRequest(
      `/jobs/${encodeURIComponent(jobId)}/harbor-tasks/${encodeURIComponent(taskId)}/validate`,
      { method: 'POST', body: JSON.stringify({ mode }) }
    ),
  getMutationReport: (jobId, taskId, signal) =>
    apiRequest(
      `/jobs/${encodeURIComponent(jobId)}/harbor-tasks/${encodeURIComponent(taskId)}/mutation-report`,
      { signal }
    ),
  downloadTaskPackage: (jobId, taskId) =>
    downloadAuthorizedBlob(
      `/jobs/${encodeURIComponent(jobId)}/harbor-tasks/${encodeURIComponent(taskId)}/package/download`
    ),
  listQualityReports: (jobId, signal) =>
    apiRequest(`/jobs/${encodeURIComponent(jobId)}/quality-reports`, { signal }),
  getDiversityReport: (jobId, signal) =>
    apiRequest(`/jobs/${encodeURIComponent(jobId)}/diversity-report`, { signal }),
  listEvidenceBundles: (jobId, signal) =>
    apiRequest(`/jobs/${encodeURIComponent(jobId)}/evidence`, { signal }),
  exportEvidenceBundle: (jobId, payload = { export_profile: 'reviewer', allow_incomplete_diagnostic: false }) =>
    apiRequest(`/jobs/${encodeURIComponent(jobId)}/evidence/export`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  downloadEvidenceBundle: (jobId, bundleId) =>
    downloadAuthorizedBlob(
      `/jobs/${encodeURIComponent(jobId)}/evidence/${encodeURIComponent(bundleId)}/download`
    ),
};

export const healthService = {
  ready: async (signal) => {
    const root = getApiBase().replace(/\/api$/, '');
    const res = await fetch(`${root}/health/ready`, { signal });
    const data = await res.json().catch(() => ({}));
    return { ok: res.ok, ...data };
  },
  infrastructure: (signal) => apiRequest('/health/infrastructure', { signal }),
};
