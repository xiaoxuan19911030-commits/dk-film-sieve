import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { ApiError, errorMessage, setUnauthorizedHandler } from '../api/client';
import { authApi } from '../api/auth';
import { useToast } from './ToastContext';

export type AuthStatus = 'checking' | 'authenticated' | 'anonymous';

export interface AuthContextValue {
  status: AuthStatus;
  version: string | null;
  authRequired: boolean;
  desktopMode: boolean;
  connectionError: string | null;
  login: (password: string) => Promise<void>;
  logout: () => Promise<void>;
  recheck: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const toast = useToast();
  const [status, setStatus] = useState<AuthStatus>('checking');
  const [version, setVersion] = useState<string | null>(null);
  const [authRequired, setAuthRequired] = useState(true);
  const [desktopMode, setDesktopMode] = useState(false);
  const [connectionError, setConnectionError] = useState<string | null>(null);
  const statusRef = useRef<AuthStatus>('checking');
  const checkTokenRef = useRef(0);
  const lastExpiredToastRef = useRef(0);

  const applyStatus = useCallback((next: AuthStatus) => {
    statusRef.current = next;
    setStatus(next);
  }, []);

  const checkSession = useCallback(async () => {
    const token = ++checkTokenRef.current;
    applyStatus('checking');
    try {
      const session = await authApi.session();
      if (token !== checkTokenRef.current) return;
      setAuthRequired(session.auth_required ?? true);
      setDesktopMode(Boolean(session.desktop_mode));
      if (session.authenticated) {
        setVersion(session.version ?? null);
        setConnectionError(null);
        applyStatus('authenticated');
      } else {
        applyStatus('anonymous');
      }
    } catch (error) {
      if (token !== checkTokenRef.current) return;
      if (error instanceof ApiError && error.status === 401) {
        setConnectionError(null);
        applyStatus('anonymous');
      } else {
        setConnectionError(errorMessage(error, '无法连接后端服务'));
        applyStatus('anonymous');
      }
    }
  }, [applyStatus]);

  useEffect(() => {
    void checkSession();
    return () => {
      checkTokenRef.current += 1;
    };
  }, [checkSession]);

  // 任意受保护接口 401 → 自动回到登录页（仅提示一次，避免并发请求刷屏）。
  useEffect(() => {
    const handleUnauthorized = () => {
      const wasAuthenticated = statusRef.current === 'authenticated';
      applyStatus('anonymous');
      if (wasAuthenticated && Date.now() - lastExpiredToastRef.current > 2000) {
        lastExpiredToastRef.current = Date.now();
        toast.error('登录状态已失效，请重新登录');
      }
    };
    setUnauthorizedHandler(handleUnauthorized);
    return () => setUnauthorizedHandler(null);
  }, [applyStatus, toast]);

  const login = useCallback(
    async (password: string) => {
      const response = await authApi.login(password);
      setVersion(response.version);
      setConnectionError(null);
      applyStatus('authenticated');
    },
    [applyStatus],
  );

  const logout = useCallback(async () => {
    try {
      await authApi.logout();
    } catch {
      // 退出接口失败也必须在本地回到登录页。
    }
    applyStatus('anonymous');
  }, [applyStatus]);

  const recheck = useCallback(() => {
    void checkSession();
  }, [checkSession]);

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      version,
      authRequired,
      desktopMode,
      connectionError,
      login,
      logout,
      recheck,
    }),
    [status, version, authRequired, desktopMode, connectionError, login, logout, recheck],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error('useAuth 必须在 AuthProvider 中使用');
  }
  return context;
}
