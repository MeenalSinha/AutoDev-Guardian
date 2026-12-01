import { describe, it, expect, vi, beforeEach } from 'vitest';
import { api, tokenStore } from './api';

describe('api utility & tokenStore', () => {
  beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('stores and clears tokens in localStorage', () => {
    expect(tokenStore.get()).toBeNull();
    tokenStore.set('jwt-abc-123');
    expect(tokenStore.get()).toBe('jwt-abc-123');
    tokenStore.clear();
    expect(tokenStore.get()).toBeNull();
  });

  it('injects Authorization Bearer header when token exists', async () => {
    tokenStore.set('my-token-xyz');
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ id: 'u1', username: 'alice', role: 'operator' }),
    });

    const user = await api.me();
    expect(user.username).toBe('alice');
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const [, options] = fetchSpy.mock.calls[0];
    expect(options.headers.Authorization).toBe('Bearer my-token-xyz');
  });

  it('clears token and triggers reload on HTTP 401', async () => {
    tokenStore.set('expired-token');
    const reloadSpy = vi.fn();
    Object.defineProperty(window, 'location', {
      value: { reload: reloadSpy },
      writable: true,
    });

    vi.spyOn(globalThis, 'fetch').mockResolvedValue({
      ok: false,
      status: 401,
      json: async () => ({ detail: 'Not authenticated' }),
    });

    await api.me();
    expect(tokenStore.get()).toBeNull();
    expect(reloadSpy).toHaveBeenCalledTimes(1);
  });

  it('throws readable error detail on non-401 error response', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue({
      ok: false,
      status: 403,
      json: async () => ({ detail: 'Insufficient permissions' }),
    });

    await expect(api.listPipelines()).rejects.toThrow('Insufficient permissions');
  });
});
