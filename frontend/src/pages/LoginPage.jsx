import React, { useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';

export default function LoginPage() {
  const { login, register } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const redirectTo = location.state?.from?.pathname || '/dashboard';

  const [tab, setTab] = useState('login');
  const [form, setForm] = useState({ username: '', email: '', password: '' });
  const [showPassword, setShowPassword] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const updateField = (key) => (e) => {
    setForm((prev) => ({ ...prev, [key]: e.target.value }));
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');
    if (!form.username.trim() || !form.password) {
      setError('Username and password are required.');
      return;
    }
    if (tab === 'register' && !form.email.trim()) {
      setError('Email is required for registration.');
      return;
    }

    setLoading(true);
    try {
      if (tab === 'login') {
        await login(form.username.trim(), form.password);
      } else {
        await register({
          username: form.username.trim(),
          email: form.email.trim(),
          password: form.password,
        });
      }
      navigate(redirectTo, { replace: true });
    } catch (err) {
      setError(err?.message || 'Authentication failed.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div
      style={{
        minHeight: '100vh',
        background: 'var(--bg)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 16,
      }}
    >
      <div style={{ width: '100%', maxWidth: 400 }}>
        <div style={{ textAlign: 'center', marginBottom: 24 }}>
          <h1 style={{ fontSize: 22, fontWeight: 700, color: 'var(--text-primary)' }}>
            RepoTask Forge
          </h1>
          <p style={{ fontSize: 13, color: 'var(--text-muted)', marginTop: 4 }}>
            Self-Validating Coding Benchmark Factory
          </p>
        </div>

        <div className="card" style={{ padding: 24 }}>
          <div className="tabs" style={{ marginBottom: 18 }} role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'login'}
              className={`tab${tab === 'login' ? ' active' : ''}`}
              onClick={() => {
                setTab('login');
                setError('');
              }}
            >
              Sign In
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'register'}
              className={`tab${tab === 'register' ? ' active' : ''}`}
              onClick={() => {
                setTab('register');
                setError('');
              }}
            >
              Register
            </button>
          </div>

          <form onSubmit={handleSubmit}>
            <div className="form-group">
              <label className="form-label" htmlFor="auth-username">
                Username
              </label>
              <input
                id="auth-username"
                className="form-input"
                value={form.username}
                onChange={updateField('username')}
                placeholder="your_username"
                autoComplete="username"
                required
              />
            </div>

            {tab === 'register' && (
              <div className="form-group">
                <label className="form-label" htmlFor="auth-email">
                  Email
                </label>
                <input
                  id="auth-email"
                  type="email"
                  className="form-input"
                  value={form.email}
                  onChange={updateField('email')}
                  placeholder="you@example.com"
                  autoComplete="email"
                  required
                />
              </div>
            )}

            <div className="form-group">
              <label className="form-label" htmlFor="auth-password">
                Password
              </label>
              <div style={{ display: 'flex', gap: 6 }}>
                <input
                  id="auth-password"
                  type={showPassword ? 'text' : 'password'}
                  className="form-input"
                  value={form.password}
                  onChange={updateField('password')}
                  placeholder="Enter password"
                  autoComplete={tab === 'login' ? 'current-password' : 'new-password'}
                  required
                />
                <button
                  type="button"
                  className="btn btn-sm"
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  onClick={() => setShowPassword((v) => !v)}
                >
                  {showPassword ? 'Hide' : 'Show'}
                </button>
              </div>
              {tab === 'register' && (
                <span className="form-hint">Username: 3–32 alphanumeric/underscore chars. Password: min 8 chars.</span>
              )}
            </div>

            {error && (
              <div className="alert alert-danger" role="alert" style={{ marginBottom: 14 }}>
                <span>{error}</span>
              </div>
            )}

            <button type="submit" className="btn btn-primary" style={{ width: '100%' }} disabled={loading}>
              {loading
                ? tab === 'login'
                  ? 'Signing in...'
                  : 'Creating account...'
                : tab === 'login'
                  ? 'Sign In'
                  : 'Create Account'}
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}
