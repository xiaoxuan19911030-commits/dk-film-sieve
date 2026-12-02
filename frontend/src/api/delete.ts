import { request, toQuery } from './client';
import type { DeleteItemsPage, DeleteJob } from '../types/api';

export interface DeleteJobList {
  items: DeleteJob[];
}

export const deleteApi = {
  create(movieIds: number[]): Promise<{ job: DeleteJob }> {
    return request<{ job: DeleteJob }>('/delete/jobs', {
      method: 'POST',
      body: { movie_ids: movieIds },
      // 契约要求：删除请求必须带确认头，防误触。
      headers: { 'X-Confirm-Delete': 'true' },
    });
  },
  job(id: number, signal?: AbortSignal): Promise<DeleteJob> {
    return request<DeleteJob>(`/delete/jobs/${id}`, { signal });
  },
  items(
    id: number,
    params: { status?: string; page?: number; page_size?: number },
    signal?: AbortSignal,
  ): Promise<DeleteItemsPage> {
    return request<DeleteItemsPage>(`/delete/jobs/${id}/items${toQuery(params)}`, { signal });
  },
  list(limit = 10, signal?: AbortSignal): Promise<DeleteJobList> {
    return request<DeleteJobList>(`/delete/jobs${toQuery({ limit })}`, { signal });
  },
  retryFailed(id: number): Promise<{ job_id: number }> {
    return request<{ job_id: number }>(`/delete/jobs/${id}/retry-failed`, { method: 'POST' });
  },
};
