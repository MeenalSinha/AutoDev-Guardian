import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { AuthProvider } from './context/AuthContext';
import { AppRoutes } from './app/App';
import { tokenStore } from './services/apiClient';

function mockFetchRoutes(routes) {
  global.fetch = vi.fn(async (url) => {
    const u = String(url);
    for (const [pattern, handler] of routes) {
      if (u.includes(pattern)) {
        const out = typeof handler === 'function' ? handler(u) : handler;
        return {
          ok: (out.status || 200) < 400,
          status: out.status || 200,
          headers: new Headers({ 'content-type': 'application/json' }),
          json: async () => out.body,
          text: async () => JSON.stringify(out.body),
        };
      }
    }
    return {
      ok: false,
      status: 404,
      headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => ({ detail: `Unmocked URL: ${u}` }),
    };
  });
}

function renderAt(initialPath) {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </MemoryRouter>
  );
}

describe('RepoTask Forge App', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('redirects unauthenticated users to LoginPage with zero hardcoded credentials', async () => {
    mockFetchRoutes([]);
    renderAt('/dashboard');
    await waitFor(() => expect(screen.getByRole('heading', { name: /RepoTask Forge/i })).toBeTruthy());
    expect(screen.getByLabelText(/Username/i)).toBeTruthy();
    expect(screen.getByLabelText(/^Password$/i)).toBeTruthy();
    expect(document.body.textContent).not.toContain('AdminPass123!');
  });

  it('renders Dashboard with real API data when authenticated', async () => {
    tokenStore.set('valid-jwt');
    mockFetchRoutes([
      ['/auth/me', { body: { id: 'u1', username: 'op_user', role: 'operator', is_active: true } }],
      ['/jobs?limit=50', { body: { total: 1, jobs: [{ id: 'job-abc123', status: 'completed', llm_tokens_in: 120, llm_tokens_out: 80 }] } }],
      ['/repositories', { body: { repositories: [{ slug: 'pallets/click', language: 'python', package_identity: 'click', test_framework: 'pytest', expected_license_spdx: 'BSD-3-Clause' }] } }],
      ['/health/infrastructure', { body: { overall_status: 'healthy', components: { database: { status: 'HEALTHY', detail: 'Database reachable.' } } } }],
    ]);

    renderAt('/dashboard');
    await waitFor(() => expect(screen.getByText(/Recent Generation Jobs/i)).toBeTruthy());
    expect(screen.getByText(/op_user/)).toBeTruthy();
    expect(screen.getByText(/Database reachable\./i)).toBeTruthy();
  });

  it('renders 18-stage Command Center and Harbor Validation Matrix', async () => {
    tokenStore.set('valid-jwt');
    mockFetchRoutes([
      ['/auth/me', { body: { id: 'u1', username: 'op_user', role: 'operator', is_active: true } }],
      ['/jobs/job-1/stages', { body: { stages: [{ stage_order: 13, stage_name: 'nop_validation', status: 'completed', attempt_count: 1 }] } }],
      ['/jobs/job-1/logs', { body: { logs: [{ level: 'INFO', message: 'NOP reward=0.0' }] } }],
      ['/jobs/job-1/events', { status: 500, body: { detail: 'SSE disabled in unit test' } }],
      ['/jobs/job-1/harbor-tasks', { body: { harbor_tasks: [{ id: 't1', task_slug: 'task-001', task_version: 1, lint_passed: true }] } }],
      ['/jobs/job-1/validation-summary', { body: { tasks: [{ harbor_task_id: 't1', nop: { status: 'passed', reward: 0.0, cleanup_status: 'ALREADY_REMOVED' }, oracle: { status: 'passed', reward: 1.0, cleanup_status: 'ALREADY_REMOVED' } }] } }],
      ['/jobs/job-1', { body: { id: 'job-1', status: 'completed' } }],
    ]);

    renderAt('/jobs/job-1/command-center');
    await waitFor(() => expect(screen.getAllByText(/nop_validation/i).length).toBeGreaterThan(0));

    fireEvent.click(screen.getByRole('link', { name: /Harbor Validation/i }));
    await waitFor(() => expect(screen.getByText(/Harbor NOP & ORACLE Validation Matrix/i)).toBeTruthy());
    expect(screen.getByText(/reward=0/i)).toBeTruthy();
    expect(screen.getByText(/reward=1/i)).toBeTruthy();
  });
});
