import { request } from './client';
import type { ScanStartResponse, ScanStatus } from '../types/api';

export const scanApi = {
  start(mode: 'incremental' | 'full'): Promise<ScanStartResponse> {
    return request<ScanStartResponse>('/scan', { method: 'POST', body: { mode } });
  },
  status(signal?: AbortSignal): Promise<ScanStatus> {
    return request<ScanStatus>('/scan/status', { signal });
  },
};
