import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent, cleanup } from '@testing-library/react';
import App from './App';
import { tokenStore } from './utils/api';

describe('App authentication flow', () => {
  beforeEach(() => {
    cleanup();
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('renders Login without hardcoded demo credentials when unauthenticated', async () => {
    render(<App />);
    await waitFor(() => {
      expect(screen.getByText(/RepoTask Forge/i)).toBeTruthy();
      expect(screen.getAllByRole('button', { name: 'Sign In' }).length).toBeGreaterThanOrEqual(1);
    });
    expect(document.body.textContent).not.toContain('AdminPass123!');
  });

  it('restores authenticated session on boot and clears token on Sign Out', async () => {
    tokenStore.set('valid-session-jwt');
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
      const urlStr = String(url);
      if (urlStr.endsWith('/auth/me')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            id: 'user-1',
            username: 'forge_operator',
            email: 'op@forge.local',
            role: 'operator',
            is_active: true,
          }),
        };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          pipelines: { total: 0, completed: 0, running: 0, failed: 0 },
          research: { sessions: 0, avg_improvement_pct: 0, best_improvement_pct: 0 },
          system: { cpu_pct: 0, memory_pct: 0, memory_used_mb: 0 },
          rag: { total_documents: 0 },
          agents: [],
          sessions: [],
        }),
      };
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText('forge_operator')).toBeTruthy();
      expect(screen.getByText('Authenticated')).toBeTruthy();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Sign Out' }));

    await waitFor(() => {
      expect(tokenStore.get()).toBeNull();
      expect(screen.getAllByRole('button', { name: 'Sign In' }).length).toBeGreaterThanOrEqual(1);
    });
  });
});
