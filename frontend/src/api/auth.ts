import { request } from './client';
import type { LoginResponse, SessionInfo } from '../types/api';

export const authApi = {
  session(signal?: AbortSignal): Promise<SessionInfo> {
    return request<SessionInfo>('/auth/session', { auth: 'optional', signal });
  },
  login(password: string): Promise<LoginResponse> {
    return request<LoginResponse>('/auth/login', {
      method: 'POST',
      body: { password },
      auth: 'optional',
    });
  },
  logout(): Promise<void> {
    return request<void>('/auth/logout', { method: 'POST', auth: 'optional' });
  },
};
