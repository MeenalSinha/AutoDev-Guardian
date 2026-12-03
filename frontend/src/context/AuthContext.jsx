import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { authService } from '../services/forgeApi';
import { setUnauthorizedHandler, tokenStore } from '../services/apiClient';

const AuthContext = createContext(null);

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [authChecked, setAuthChecked] = useState(false);

  const logout = useCallback(() => {
    tokenStore.clear();
    setUser(null);
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(logout);
    return () => setUnauthorizedHandler(null);
  }, [logout]);

  useEffect(() => {
    const token = tokenStore.get();
    if (!token) {
      setAuthChecked(true);
      return;
    }
    const ctrl = new AbortController();
    authService
      .me(ctrl.signal)
      .then((u) => {
        setUser(u);
        setAuthChecked(true);
      })
      .catch((err) => {
        if (err?.name !== 'AbortError') {
          tokenStore.clear();
          setUser(null);
          setAuthChecked(true);
        }
      });
    return () => ctrl.abort();
  }, []);

  const login = useCallback(async (username, password) => {
    const tokenData = await authService.login(username, password);
    tokenStore.set(tokenData.access_token);
    const me = await authService.me();
    setUser(me);
    return me;
  }, []);

  const register = useCallback(async ({ username, email, password }) => {
    await authService.register({ username, email, password });
    const tokenData = await authService.login(username, password);
    tokenStore.set(tokenData.access_token);
    const me = await authService.me();
    setUser(me);
    return me;
  }, []);

  const value = {
    user,
    authChecked,
    isAuthenticated: Boolean(user),
    isOperator: Boolean(user && (user.role === 'operator' || user.role === 'admin')),
    isAdmin: Boolean(user && user.role === 'admin'),
    login,
    register,
    logout,
  };

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider');
  return ctx;
}
