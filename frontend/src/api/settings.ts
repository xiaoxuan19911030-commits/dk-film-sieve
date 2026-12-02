import { request } from './client';
import type {
  AppSettings,
  CacheClearResult,
  CacheInfo,
  ScreenshotDirResult,
  SettingsPatch,
} from '../types/api';

export const settingsApi = {
  get(signal?: AbortSignal): Promise<AppSettings> {
    return request<AppSettings>('/settings', { signal });
  },
  patch(patch: SettingsPatch): Promise<AppSettings> {
    return request<AppSettings>('/settings', { method: 'PATCH', body: patch });
  },
};

export const cacheApi = {
  info(signal?: AbortSignal): Promise<CacheInfo> {
    return request<CacheInfo>('/cache', { signal });
  },
  clearAll(): Promise<CacheClearResult> {
    return request<CacheClearResult>('/cache/clear', { method: 'POST', body: { all: true } });
  },
  cleanup(): Promise<CacheClearResult> {
    return request<CacheClearResult>('/cache/cleanup', { method: 'POST' });
  },
  setScreenshotDir(path: string, migrate: boolean): Promise<ScreenshotDirResult> {
    return request<ScreenshotDirResult>('/cache/screenshot-dir', {
      method: 'POST',
      body: { path, migrate },
    });
  },
};
