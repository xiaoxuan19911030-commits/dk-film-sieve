import { request } from './client';
import type { HealthInfo, Stats } from '../types/api';

export const statsApi = {
  health(signal?: AbortSignal): Promise<HealthInfo> {
    return request<HealthInfo>('/health', { auth: 'optional', signal });
  },
  stats(signal?: AbortSignal): Promise<Stats> {
    return request<Stats>('/stats', { signal });
  },
};
