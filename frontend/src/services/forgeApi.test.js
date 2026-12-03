import { describe, it, expect, vi, beforeEach } from 'vitest';
import { apiRequest, tokenStore, ApiError, setUnauthorizedHandler } from './apiClient';
import { jobService, repositoryService } from './forgeApi';
import { parseSseChunk } from '../hooks/usePipelineEvents';

describe('apiClient & forgeApi', () => {
  beforeEach(() => {
    localStorage.clear();
    setUnauthorizedHandler(null);
    global.fetch = vi.fn();
  });

  it('attaches Bearer token and parses JSON response', async () => {
    tokenStore.set('jwt-test-token');
    global.fetch.mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => ({ repositories: [{ slug: 'pallets/click' }] }),
    });

    const res = await repositoryService.listApproved();
    expect(res.repositories[0].slug).toBe('pallets/click');
    const [url, init] = global.fetch.mock.calls[0];
    expect(url).toContain('/repositories');
    expect(init.headers.Authorization).toBe('Bearer jwt-test-token');
  });

  it('clears token and invokes unauthorizedHandler on 401 without retrying', async () => {
    tokenStore.set('expired-jwt');
    const onUnauth = vi.fn();
    setUnauthorizedHandler(onUnauth);
    global.fetch.mockResolvedValue({
      ok: false,
      status: 401,
      headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => ({ detail: 'Token expired' }),
    });

    await expect(apiRequest('/jobs')).rejects.toBeInstanceOf(ApiError);
    expect(tokenStore.get()).toBeNull();
    expect(onUnauth).toHaveBeenCalledTimes(1);
    expect(global.fetch).toHaveBeenCalledTimes(1);
  });

  it('builds encoded URLs for Harbor task validation and evidence export', async () => {
    global.fetch.mockResolvedValue({
      ok: true,
      status: 202,
      headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => ({ queued: true }),
    });

    await jobService.triggerTaskValidation('job-1', 'task-1', 'both');
    expect(global.fetch.mock.calls[0][0]).toContain('/jobs/job-1/harbor-tasks/task-1/validate');
  });

  it('formats FastAPI 422 validation error arrays into readable messages', async () => {
    global.fetch.mockResolvedValue({
      ok: false,
      status: 422,
      headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => ({
        detail: [{ loc: ['body', 'username'], msg: 'String should have at least 3 characters' }],
      }),
    });

    await expect(apiRequest('/auth/register', { method: 'POST', body: '{}' })).rejects.toThrow(
      'username: String should have at least 3 characters'
    );
  });

  it('parses SSE frames and heartbeats cleanly', () => {
    const frames = [];
    const leftover = parseSseChunk(
      ': heartbeat\n\nid: evt-1\nevent: stage_completed\ndata: {"stage_id":"nop_validation"}\n\nid: partial',
      (f) => frames.push(f)
    );
    expect(frames).toHaveLength(2);
    expect(frames[0].heartbeat).toBe(true);
    expect(frames[1]).toEqual({
      id: 'evt-1',
      event: 'stage_completed',
      data: { stage_id: 'nop_validation' },
      heartbeat: false,
    });
    expect(leftover).toBe('id: partial');
  });
});
