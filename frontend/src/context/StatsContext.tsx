import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { errorMessage, isAbortError } from '../api/client';
import { statsApi } from '../api/stats';
import type { Stats } from '../types/api';
import { useAuth } from './AuthContext';

export interface StatsContextValue {
  stats: Stats | null;
  loading: boolean;
  error: string | null;
  refresh: () => void;
}

const StatsContext = createContext<StatsContextValue | null>(null);
const POLL_INTERVAL_MS = 8000;

export function StatsProvider({ children }: { children: ReactNode }) {
  const { status } = useAuth();
  const [stats, setStats] = useState<Stats | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const statsRef = useRef<Stats | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const load = useCallback(async () => {
    if (status !== 'authenticated') return;
    const requestId = ++requestIdRef.current;
    if (!statsRef.current) setLoading(true);
    try {
      const next = await statsApi.stats();
      if (!mountedRef.current || requestId !== requestIdRef.current) return;
      statsRef.current = next;
      setStats(next);
      setError(null);
      setLoading(false);
    } catch (err) {
      if (!mountedRef.current || requestId !== requestIdRef.current || isAbortError(err)) return;
      setError(errorMessage(err, '读取统计信息失败'));
      setLoading(false);
    }
  }, [status]);

  const refresh = useCallback(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (status !== 'authenticated') {
      statsRef.current = null;
      setStats(null);
      return;
    }
    void load();
    const timer = window.setInterval(() => void load(), POLL_INTERVAL_MS);
    const handleVisibility = () => {
      if (document.visibilityState === 'visible') void load();
    };
    document.addEventListener('visibilitychange', handleVisibility);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', handleVisibility);
    };
  }, [status, load]);

  const value: StatsContextValue = { stats, loading, error, refresh };
  return <StatsContext.Provider value={value}>{children}</StatsContext.Provider>;
}

export function useStats(): StatsContextValue {
  const context = useContext(StatsContext);
  if (!context) {
    throw new Error('useStats 必须在 StatsProvider 中使用');
  }
  return context;
}
