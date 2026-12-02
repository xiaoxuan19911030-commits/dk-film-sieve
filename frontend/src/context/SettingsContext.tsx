import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { errorMessage } from '../api/client';
import { settingsApi } from '../api/settings';
import type { AppSettings, SettingsPatch } from '../types/api';
import { useAuth } from './AuthContext';
import { useToast } from './ToastContext';

export const DEFAULT_DISPLAY_SIZE = 520;

export interface SettingsContextValue {
  settings: AppSettings | null;
  loading: boolean;
  error: string | null;
  saving: boolean;
  lastSavedAt: number | null;
  refresh: () => Promise<void>;
  /** 本地立即生效 + 防抖 PATCH 保存。 */
  update: (patch: SettingsPatch, options?: { debounceMs?: number; key?: string }) => void;
}

const SettingsContext = createContext<SettingsContextValue | null>(null);

export function SettingsProvider({ children }: { children: ReactNode }) {
  const { status } = useAuth();
  const toast = useToast();
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savingCount, setSavingCount] = useState(0);
  const [lastSavedAt, setLastSavedAt] = useState<number | null>(null);
  const settingsRef = useRef<AppSettings | null>(null);
  const pendingRef = useRef<SettingsPatch>({});
  const timersRef = useRef<Map<string, number>>(new Map());
  const writeChainRef = useRef<Promise<void>>(Promise.resolve());
  const mountedRef = useRef(true);
  const fetchTokenRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    const timers = timersRef.current;
    return () => {
      mountedRef.current = false;
      for (const timer of timers.values()) window.clearTimeout(timer);
      timers.clear();
    };
  }, []);

  const applySettings = useCallback((next: AppSettings) => {
    settingsRef.current = next;
    setSettings(next);
  }, []);

  const refresh = useCallback(async () => {
    if (status !== 'authenticated') return;
    const token = ++fetchTokenRef.current;
    setLoading(true);
    try {
      const server = await settingsApi.get();
      if (!mountedRef.current || token !== fetchTokenRef.current) return;
      const merged: AppSettings = { ...server, ...pendingRef.current };
      applySettings(merged);
      setError(null);
    } catch (err) {
      if (mountedRef.current && token === fetchTokenRef.current) {
        setError(errorMessage(err, '读取设置失败'));
      }
    } finally {
      if (mountedRef.current && token === fetchTokenRef.current) setLoading(false);
    }
  }, [applySettings, status]);

  useEffect(() => {
    if (status === 'authenticated') {
      void refresh();
    } else if (status === 'anonymous') {
      settingsRef.current = null;
      setSettings(null);
      setError(null);
    }
  }, [status, refresh]);

  // display_size 立即应用到 CSS 变量（不触发任何重建截图请求）。
  useEffect(() => {
    const size = settings?.display_size ?? DEFAULT_DISPLAY_SIZE;
    document.documentElement.style.setProperty('--screenshot-size', `${size}px`);
  }, [settings?.display_size]);

  const runPatch = useCallback(
    (partial: SettingsPatch) => {
      writeChainRef.current = writeChainRef.current.then(async () => {
        if (!mountedRef.current) return;
        setSavingCount((count) => count + 1);
        try {
          const server = await settingsApi.patch(partial);
          if (!mountedRef.current) return;
          const merged: AppSettings = { ...server, ...pendingRef.current };
          applySettings(merged);
          setLastSavedAt(Date.now());
          setError(null);
        } catch (err) {
          if (!mountedRef.current) return;
          toast.error(`设置保存失败：${errorMessage(err)}`);
          void refresh();
        } finally {
          if (mountedRef.current) setSavingCount((count) => Math.max(0, count - 1));
        }
      });
    },
    [applySettings, refresh, toast],
  );

  const flushFields = useCallback(
    (fields: string[]) => {
      const partial: Record<string, unknown> = {};
      for (const field of fields) {
        const pending = pendingRef.current as Record<string, unknown>;
        if (field in pending) {
          partial[field] = pending[field];
          delete pending[field];
        }
      }
      if (Object.keys(partial).length > 0) {
        runPatch(partial as SettingsPatch);
      }
    },
    [runPatch],
  );

  const update = useCallback(
    (patch: SettingsPatch, options: { debounceMs?: number; key?: string } = {}) => {
      const fields = Object.keys(patch) as (keyof SettingsPatch)[];
      if (fields.length === 0) return;
      const mergedLocal: AppSettings = { ...(settingsRef.current ?? ({} as AppSettings)), ...patch };
      settingsRef.current = mergedLocal;
      setSettings(mergedLocal);
      pendingRef.current = { ...pendingRef.current, ...patch };
      const debounceKey = options.key ?? fields.join(',');
      const existing = timersRef.current.get(debounceKey);
      if (existing !== undefined) window.clearTimeout(existing);
      const debounceMs = options.debounceMs ?? 450;
      const timer = window.setTimeout(() => {
        timersRef.current.delete(debounceKey);
        flushFields(fields as string[]);
      }, debounceMs);
      timersRef.current.set(debounceKey, timer);
    },
    [flushFields],
  );

  const value: SettingsContextValue = {
    settings,
    loading,
    error,
    saving: savingCount > 0,
    lastSavedAt,
    refresh,
    update,
  };

  return <SettingsContext.Provider value={value}>{children}</SettingsContext.Provider>;
}

export function useSettings(): SettingsContextValue {
  const context = useContext(SettingsContext);
  if (!context) {
    throw new Error('useSettings 必须在 SettingsProvider 中使用');
  }
  return context;
}
